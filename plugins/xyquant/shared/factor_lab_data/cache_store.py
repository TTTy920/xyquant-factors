"""Read-only cache discovery, SHA-256 verification, and version-consistent cache hits."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
import time
from typing import Any, Mapping, Sequence
import zipfile

from ._compat import get_factor_download, get_xyquant_data
from .contracts import (
    VERSION_ID_RE,
    DataContractError,
    iso_date,
    normalize_code,
    validate_factor_id,
    validate_sha256,
    validate_version_id,
)
from .planner import ExportPlan, ExportShard
from .transfer import MAX_FACTOR_BYTES, SCOPE_FILE

LEGACY_SCOPE_FILES = (
    SCOPE_FILE,
    ".xyquant-rankic-scope.json",
    ".xyquant-synthesis-scope.json",
    ".xyquant-diagnosis-scope.json",
)

MAX_SCOPE_BYTES = 262_144
MAX_STATE_BYTES = 4096
_READ_RETRY_ATTEMPTS = 5
_READ_RETRY_DELAY = 0.02
ACCOUNT_SCOPE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@/-]{0,127}")
_SECRET_SCOPE_TOKENS = ("ticket", "token", "bearer", "password", "passwd", "secret", "cookie", "http://", "https://")
VALID_SECURITY_SCOPES = frozenset({"ordinary_a", "authorized_a_cdr"})


def _is_valid_version(value: Any) -> bool:
    return isinstance(value, str) and bool(VERSION_ID_RE.fullmatch(value))


def validate_account_scope(value: Any, label: str = "account_scope") -> str:
    if not isinstance(value, str) or not ACCOUNT_SCOPE_RE.fullmatch(value):
        raise DataContractError(f"Invalid {label}")
    low = value.lower()
    if ".." in value or "\\" in value or any(tok in low for tok in _SECRET_SCOPE_TOKENS):
        raise DataContractError(f"Unsafe or credential-like {label} rejected")
    return value


def _is_valid_account_scope(value: Any) -> bool:
    if not isinstance(value, str) or not ACCOUNT_SCOPE_RE.fullmatch(value):
        return False
    low = value.lower()
    return ".." not in value and "\\" not in value and not any(tok in low for tok in _SECRET_SCOPE_TOKENS)


def _parse_optional_account_scope(raw: Mapping[str, Any]) -> str | None:
    vals: list[str] = []
    for key in ("account_scope", "auth_scope"):
        value = raw.get(key)
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        validated = validate_account_scope(value, key)
        if validated not in vals:
            vals.append(validated)
    if len(vals) > 1:
        raise DataContractError("Conflicting account_scope/auth_scope declarations in cache scope")
    return vals[0] if vals else None


def _parse_optional_security_scope(raw: Mapping[str, Any]) -> str | None:
    value = raw.get("security_scope")
    if value is None:
        return None
    if isinstance(value, Mapping):
        value = value.get("id")
    if isinstance(value, str) and not value.strip():
        return None
    if not isinstance(value, str) or value not in VALID_SECURITY_SCOPES:
        raise DataContractError(f"Invalid security_scope in cache scope: {value!r}")
    return value


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise DataContractError(f"Duplicate JSON key: {key!r}")
        out[key] = val
    return out


def _strict_json_loads(raw: bytes | str) -> Any:
    if isinstance(raw, (bytes, bytearray)):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DataContractError("Cache JSON is not valid UTF-8") from exc
    else:
        text = raw
    try:
        return json.loads(text, object_pairs_hook=_no_duplicate_keys)
    except DataContractError:
        raise
    except (ValueError, TypeError, RecursionError) as exc:
        raise DataContractError("Cache JSON is malformed or truncated") from exc


def _read_regular_json(path: Path, max_bytes: int, download: Any) -> dict[str, Any]:
    last_err: OSError | None = None
    for attempt in range(_READ_RETRY_ATTEMPTS):
        try:
            if not download.regular(path):
                raise DataContractError(f"Cache metadata file not found: {path.name}")
            with path.open("rb") as stream:
                raw = stream.read(max_bytes + 1)
            break
        except PermissionError as exc:
            last_err = exc
            if attempt + 1 == _READ_RETRY_ATTEMPTS:
                raise DataContractError(f"Cache metadata file is locked or unreadable: {path.name}") from exc
            time.sleep(_READ_RETRY_DELAY)
        except (download.DownloadError, OSError) as exc:
            raise DataContractError(f"Invalid cache metadata file: {path.name}") from exc
    else:  # pragma: no cover
        raise DataContractError(f"Cache metadata file unreadable: {path.name}") from last_err

    if not raw or len(raw) > max_bytes:
        raise DataContractError(f"Cache metadata size out of bounds: {path.name}")
    parsed = _strict_json_loads(raw)
    if not isinstance(parsed, dict):
        raise DataContractError(f"Cache metadata must be a JSON object: {path.name}")
    return parsed


def _parse_optional_version(raw: Mapping[str, Any]) -> str | None:
    value = raw.get("data_version")
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return validate_version_id(value, "data_version")


def _parse_codes_list(raw: Mapping[str, Any]) -> tuple[str, ...]:
    raw_codes = raw.get("codes", [])
    if raw_codes is None:
        raw_codes = []
    if not isinstance(raw_codes, list):
        raise DataContractError("Cache scope codes must be a list")
    return tuple(sorted({normalize_code(c) for c in raw_codes}))


def _parse_factors_list(raw_factors: Any) -> tuple[str, ...]:
    if not isinstance(raw_factors, list) or not raw_factors:
        raise DataContractError("Cache scope factors must be a non-empty list")
    factors = tuple(validate_factor_id(f) for f in raw_factors)
    if len(set(factors)) != len(factors):
        raise DataContractError("Duplicate factors in cache scope")
    return factors


def _validate_version_match(data_version: str | None, expected_version: str | None, job_id: str) -> None:
    if expected_version is None:
        return
    expected_v = validate_version_id(expected_version, "expected_version")
    if not _is_valid_version(data_version) or data_version != expected_v:
        raise DataContractError(
            f"Cached job {job_id} version {data_version!r} does not match expected {expected_v!r}"
        )


def _validate_account_scope_match(
    cache_account_scope: str | None,
    expected_account_scope: str | None,
    job_id: str,
) -> None:
    if expected_account_scope is None and cache_account_scope is None:
        return
    if expected_account_scope is not None:
        expected_acc = validate_account_scope(expected_account_scope, "expected_account_scope")
        if cache_account_scope is None:
            raise DataContractError(
                f"Cached job {job_id} has unknown account_scope; refusing cross-account reuse"
            )
        if cache_account_scope != expected_acc:
            raise DataContractError(
                f"Cached job {job_id} account_scope mismatch; refusing cross-account reuse"
            )
        return
    raise DataContractError(
        f"Cached job {job_id} is pinned to an explicit account_scope; refusing reuse with unknown caller account"
    )


@dataclass(frozen=True)
class CachedFactorExport:
    """Verified local cached MCP factor export (single-factor parquet or multi-factor zip)."""

    job_id: str
    path: Path
    filename: str
    bytes: int
    sha256: str
    factors: tuple[str, ...]
    start: str
    end: str
    codes: tuple[str, ...]
    data_version: str | None
    scope_kind: str
    scope_kinds: tuple[str, ...] = ()
    account_scope: str | None = None
    security_scope: str | None = None
    project_root: Path | None = None
    sha256_verified: bool = False

    @property
    def all_scope_kinds(self) -> tuple[str, ...]:
        return self.scope_kinds if self.scope_kinds else (self.scope_kind,)

    @property
    def is_full_cross_section(self) -> bool:
        return len(self.codes) == 0

    def covers_shard(
        self,
        shard: ExportShard,
        *,
        expected_version: str | None = None,
        expected_account_scope: str | None = None,
    ) -> bool:
        if expected_version is not None:
            if not _is_valid_version(expected_version):
                return False
            if not _is_valid_version(self.data_version) or self.data_version != expected_version:
                return False
        if expected_account_scope is not None or self.account_scope is not None:
            if not _is_valid_account_scope(expected_account_scope):
                return False
            if not _is_valid_account_scope(self.account_scope) or self.account_scope != expected_account_scope:
                return False
        if not shard.factors or not self.factors:
            return False
        if self.start > self.end or shard.start > shard.end:
            return False
        if not set(shard.factors).issubset(self.factors):
            return False
        if not (self.start <= shard.start and self.end >= shard.end):
            return False
        # Full-market cache (codes == ()) satisfies any subset; filtered cache requires exact superset.
        if self.codes:
            if not shard.upload_codes:
                return False
            if not set(shard.upload_codes).issubset(self.codes):
                return False
        return True


def _extract_factors_from_artifact(path: Path) -> tuple[str, ...]:
    if path.suffix.lower() != ".zip":
        return ()
    try:
        with zipfile.ZipFile(path) as zf:
            names: list[str] = []
            seen: set[str] = set()
            for info in zf.infolist():
                if info.is_dir():
                    continue
                if stat.S_ISLNK(info.external_attr >> 16):
                    raise DataContractError(f"Symlink member refused in cached ZIP: {info.filename}")
                if "/" in info.filename or "\\" in info.filename or ".." in info.filename:
                    raise DataContractError(f"Unsafe member path in cached ZIP: {info.filename}")
                if not info.filename.endswith(".parquet"):
                    continue
                if info.filename in seen:
                    raise DataContractError(f"Duplicate member in cached ZIP: {info.filename}")
                seen.add(info.filename)
                if not 0 < info.file_size <= MAX_FACTOR_BYTES:
                    raise DataContractError(f"ZIP member size out of bounds: {info.filename}")
                names.append(validate_factor_id(info.filename[: -len(".parquet")]))
            return tuple(sorted(set(names)))
    except DataContractError:
        raise
    except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
        raise DataContractError(f"Corrupted or truncated cached ZIP archive: {path.name}") from exc


def _verify_artifact_structure(path: Path, declared_factors: tuple[str, ...]) -> None:
    suffix = path.suffix.lower()
    if suffix == ".zip":
        actual_factors = _extract_factors_from_artifact(path)
        if not actual_factors or not set(declared_factors).issubset(actual_factors):
            raise DataContractError(
                f"Cached ZIP {path.name} does not contain all declared factors {declared_factors!r}"
            )
        return
    if suffix == ".parquet":
        if len(declared_factors) != 1:
            raise DataContractError(f"Single Parquet cache {path.name} must declare exactly one factor")
        import pyarrow.parquet as pq

        pf = None
        try:
            pf = pq.ParquetFile(path)
            if pf.metadata is None or len(pf.schema_arrow.names) < 3:
                raise DataContractError(f"Cached Parquet {path.name} has invalid schema")
        except DataContractError:
            raise
        except Exception as exc:
            raise DataContractError(f"Corrupted or truncated cached Parquet: {path.name}") from exc
        finally:
            if pf is not None:
                pf.close()
        return
    raise DataContractError(f"Unsupported cached artifact format: {path.suffix}")


def _parse_single_scope_marker(
    scope_name: str,
    raw: Mapping[str, Any],
    state: Mapping[str, Any],
    path: Path,
) -> tuple[tuple[str, ...], str, str, tuple[str, ...], str | None, str, str | None, str | None]:
    acc_scope = _parse_optional_account_scope(raw)
    sec_scope = _parse_optional_security_scope(raw)
    if scope_name == SCOPE_FILE:
        if "filename" in raw and raw["filename"] != state.get("filename"):
            raise DataContractError("Lab scope filename does not match cached state")
        if "bytes" in raw and (type(raw["bytes"]) is not int or raw["bytes"] != state.get("total")):
            raise DataContractError("Lab scope byte size does not match cached state")
        factors = _parse_factors_list(raw.get("factors"))
        start, end = iso_date(raw.get("start")), iso_date(raw.get("end"))
        if start > end:
            raise DataContractError("Lab scope has inverted start/end dates")
        codes = _parse_codes_list(raw)
        ver = _parse_optional_version(raw)
        return factors, start, end, codes, ver, "lab", acc_scope, sec_scope

    if scope_name == ".xyquant-rankic-scope.json":
        factors = (validate_factor_id(raw.get("factor_id")),)
        start, end = iso_date(raw.get("start")), iso_date(raw.get("end"))
        if start > end:
            raise DataContractError("RankIC scope has inverted start/end dates")
        codes = _parse_codes_list(raw)
        ver = _parse_optional_version(raw)
        return factors, start, end, codes, ver, "rankic", acc_scope, sec_scope

    if scope_name == ".xyquant-synthesis-scope.json":
        factors = _parse_factors_list(raw.get("factors"))
        day = iso_date(raw.get("date"))
        codes = _parse_codes_list(raw)
        ver = _parse_optional_version(raw)
        return factors, day, day, codes, ver, "synthesis", acc_scope, sec_scope

    if scope_name == ".xyquant-diagnosis-scope.json":
        day = iso_date(raw.get("date"))
        factors = _extract_factors_from_artifact(path)
        if not factors:
            raise DataContractError("Diagnosis cache archive contains no factor parquet members")
        scope_tag = raw.get("scope")
        if scope_tag == "authorized_no_code_filter":
            if raw.get("codes"):
                raise DataContractError("Diagnosis authorized_no_code_filter scope cannot declare non-empty codes")
            codes: tuple[str, ...] = ()
        else:
            codes = _parse_codes_list(raw)
        ver = _parse_optional_version(raw)
        return factors, day, day, codes, ver, "diagnosis", acc_scope, sec_scope

    raise DataContractError(f"Unsupported scope marker: {scope_name}")


def _parse_all_scope_files(
    folder: Path,
    state: Mapping[str, Any],
    path: Path,
    download: Any,
) -> tuple[tuple[str, ...], str, str, tuple[str, ...], str | None, str, tuple[str, ...], str | None, str | None] | None:
    parsed_list: list[tuple[tuple[str, ...], str, str, tuple[str, ...], str | None, str, str | None, str | None]] = []
    for scope_name in LEGACY_SCOPE_FILES:
        marker = folder / scope_name
        if not marker.exists() and not marker.is_symlink():
            continue
        raw = _read_regular_json(marker, MAX_SCOPE_BYTES, download)
        if raw.get("job_id") != state.get("job_id") or raw.get("sha256") != state.get("sha256"):
            continue
        parsed_list.append(_parse_single_scope_marker(scope_name, raw, state, path))

    if not parsed_list:
        return None

    factors, start, end, codes, ver, primary_kind, acc_scope, sec_scope = parsed_list[0]
    scope_kinds: list[str] = [primary_kind]
    for other_factors, o_start, o_end, o_codes, o_ver, o_kind, o_acc, o_sec in parsed_list[1:]:
        if set(other_factors) != set(factors):
            raise DataContractError(f"Conflicting factor lists across scope markers ({primary_kind} vs {o_kind})")
        if (o_start, o_end) != (start, end):
            raise DataContractError(f"Conflicting date ranges across scope markers ({primary_kind} vs {o_kind})")
        if o_codes != codes:
            raise DataContractError(f"Conflicting stock code scopes across scope markers ({primary_kind} vs {o_kind})")
        if o_ver is not None and ver is not None and o_ver != ver:
            raise DataContractError(f"Conflicting data_version across scope markers ({primary_kind} vs {o_kind})")
        if ver is None and o_ver is not None:
            ver = o_ver
        if o_acc is not None and acc_scope is not None and o_acc != acc_scope:
            raise DataContractError(f"Conflicting account_scope across scope markers ({primary_kind} vs {o_kind})")
        if acc_scope is None and o_acc is not None:
            acc_scope = o_acc
        if o_sec is not None and sec_scope is not None and o_sec != sec_scope:
            raise DataContractError(f"Conflicting security_scope across scope markers ({primary_kind} vs {o_kind})")
        if sec_scope is None and o_sec is not None:
            sec_scope = o_sec
        if o_kind not in scope_kinds:
            scope_kinds.append(o_kind)

    return factors, start, end, codes, ver, primary_kind, tuple(scope_kinds), acc_scope, sec_scope


def _parse_scope_file(
    folder: Path,
    state: Mapping[str, Any],
    path: Path,
    download: Any,
) -> tuple[tuple[str, ...], str, str, tuple[str, ...], str | None, str] | None:
    parsed = _parse_all_scope_files(folder, state, path, download)
    if parsed is None:
        return None
    factors, start, end, codes, ver, primary_kind, _, _, _ = parsed
    return factors, start, end, codes, ver, primary_kind


def _validated_state_fields(
    folder: Path,
    job_id: str,
    state: Mapping[str, Any],
    download: Any,
) -> tuple[Path, str, int, str]:
    if not isinstance(state, Mapping) or state.get("status") != "ready":
        raise DataContractError(f"Cached job {job_id} is not ready (status={state.get('status') if isinstance(state, Mapping) else None!r})")
    if state.get("job_id") != job_id:
        raise DataContractError(f"Cached job {job_id} state job_id mismatch")
    total = state.get("total")
    if type(total) is not int or not 0 < total <= MAX_FACTOR_BYTES:
        raise DataContractError(f"Cached job {job_id} has invalid byte size")
    sha = validate_sha256(state.get("sha256"))
    try:
        filename = download.check_filename(state.get("filename"))
        path = download.state_target(folder, state)
        if not download.regular(path):
            raise DataContractError(f"Cached job {job_id} artifact missing or not a regular file")
    except DataContractError:
        raise
    except (download.DownloadError, OSError) as exc:
        raise DataContractError(f"Cached job {job_id} artifact path is invalid") from exc
    if path.stat().st_size != total:
        raise DataContractError(f"Cached job {job_id} artifact is truncated or size-mismatched")
    return path, filename, total, sha


def _find_managed_cache_anchor(candidate: Path) -> tuple[Path, tuple[str, ...]] | None:
    """Locate the last ``xyquant-data/mcp-cache/factors`` segment in ``candidate`` if present."""
    parts = candidate.parts
    norm = tuple(p.lower() for p in parts) if os.name == "nt" else parts
    anchor = ("xyquant-data", "mcp-cache", "factors")
    found_idx = -1
    for i in range(len(norm) - len(anchor) + 1):
        if norm[i : i + len(anchor)] == anchor:
            found_idx = i
    if found_idx <= 0:
        return None
    project_root = Path(*parts[:found_idx])
    rel_parts = parts[found_idx + len(anchor) :]
    return project_root, rel_parts


def locate_managed_factor_cache(path: str | Path) -> tuple[Path, str, Path, Path] | None:
    """Return ``(project_root, job_id, job_folder, artifact_path)`` if ``path`` lies in a managed factor cache.

    Returns ``None`` for normal unmanaged local files outside ``xyquant-data/mcp-cache/factors/``.
    Raises ``DataContractError`` if ``path`` targets the managed factor cache root with an invalid
    layout, invalid job directory, or symlink/non-regular file.
    """
    raw_path = Path(path).expanduser()
    abs_path = Path(os.path.abspath(raw_path))
    candidates: list[Path] = [abs_path]
    if raw_path.exists() or raw_path.is_symlink():
        try:
            resolved = raw_path.resolve()
        except OSError as exc:
            raise DataContractError(f"Cannot resolve factor path: {raw_path.name}") from exc
        if resolved != abs_path:
            candidates.append(resolved)

    matched: tuple[Path, Path, tuple[str, ...]] | None = None
    for cand in candidates:
        hit = _find_managed_cache_anchor(cand)
        if hit is not None:
            matched = (cand, hit[0], hit[1])
            break
    if matched is None:
        return None

    cand_path, project_root, rel_parts = matched
    download = get_factor_download()
    if len(rel_parts) >= 2 and download.JOB.fullmatch(rel_parts[0]):
        if len(rel_parts) != 2:
            raise DataContractError(
                "Managed factor cache path must be under xyquant-data/mcp-cache/factors/<job_id>/<filename>"
            )
        job_id = rel_parts[0]
        folder = project_root / "xyquant-data" / "mcp-cache" / "factors" / job_id
        try:
            if not download.regular(folder, directory=True):
                raise DataContractError(f"Managed factor cache directory is missing or invalid: {job_id}")
            if not download.regular(cand_path):
                raise DataContractError(
                    f"Managed factor cache artifact is missing or not a regular file: {cand_path.name}"
                )
            if raw_path.is_symlink() or abs_path.is_symlink():
                raise DataContractError(f"Symlink refused for managed factor cache artifact: {raw_path.name}")
        except DataContractError:
            raise
        except (download.DownloadError, OSError) as exc:
            raise DataContractError(f"Invalid managed factor cache path: {cand_path.name}") from exc
        return project_root, job_id, folder, cand_path

    # If a non-job folder under mcp-cache/factors/ nevertheless carries managed state/scope markers,
    # treat it as a malformed managed cache directory rather than silently bypassing verification.
    parent_dir = cand_path.parent
    if any((parent_dir / marker).exists() or (parent_dir / marker).is_symlink() for marker in (".xyquant-state.json", *LEGACY_SCOPE_FILES)):
        raise DataContractError(
            "Managed factor cache path must be under xyquant-data/mcp-cache/factors/<32-hex-job_id>/<filename>"
        )
    return None


def verify_managed_cache_project(path: str | Path, project: str | Path) -> tuple[Path, str, Path, Path]:
    """Verify ``path`` belongs strictly to ``project``'s managed factor cache without symlinks or traversal."""
    proj_raw = Path(project).expanduser()
    if str(proj_raw).startswith(("\\\\", "//")) or ".." in proj_raw.parts:
        raise DataContractError("Project path must be a local directory without parent traversal")
    try:
        canonical_project = proj_raw.resolve(strict=True)
    except OSError as exc:
        raise DataContractError("Project directory does not exist") from exc
    if not canonical_project.is_dir():
        raise DataContractError("Project path is not a directory")

    located = locate_managed_factor_cache(path)
    if located is None:
        raise DataContractError("Path is not inside a managed xyquant-data/mcp-cache/factors/ directory")
    cache_project_root, job_id, folder, artifact_path = located
    try:
        resolved_cache_root = cache_project_root.resolve(strict=True)
    except OSError as exc:
        raise DataContractError("Managed cache project root cannot be resolved") from exc
    if resolved_cache_root != canonical_project:
        raise DataContractError("Cross-project managed factor cache rejected")
    if artifact_path.lstat().st_nlink != 1:
        raise DataContractError(f"Hardlinked managed factor cache artifact refused: {artifact_path.name}")
    return resolved_cache_root, job_id, folder, artifact_path


def resolve_managed_cache_record(
    path: str | Path,
    *,
    expected_sha256: str | None = None,
    expected_job_id: str | None = None,
    expected_version: str | None = None,
    expected_factors: Sequence[str] = (),
    expected_project: str | Path | None = None,
    expected_account_scope: str | None = None,
) -> CachedFactorExport | None:
    """Validate managed cache metadata records for a factor artifact before reading its contents.

    Returns ``None`` if ``path`` is a normal unmanaged local file outside ``xyquant-data/mcp-cache/factors/``.
    For any path inside a managed factor cache, requires valid non-contradictory ``.xyquant-state.json``
    and credential-free scope metadata and returns the authoritative ``CachedFactorExport`` whose
    ``sha256`` MUST be verified against actual file bytes before computation.
    """
    located = locate_managed_factor_cache(path)
    if located is None:
        return None

    cache_project_root, job_id, folder, canonical_path = located
    resolved_project_root = cache_project_root.resolve()
    if expected_project is not None:
        exp_root = Path(expected_project).expanduser().resolve(strict=True)
        if resolved_project_root != exp_root:
            raise DataContractError("Cross-project managed factor cache rejected")
    if expected_job_id is not None and expected_job_id != job_id:
        raise DataContractError(
            f"FactorSourceSpec job_id {expected_job_id!r} contradicts managed cache job {job_id!r}"
        )

    download = get_factor_download()
    state = _read_regular_json(folder / ".xyquant-state.json", MAX_STATE_BYTES, download)
    checked_path, filename, total, sha = _validated_state_fields(folder, job_id, state, download)
    if checked_path.resolve() != canonical_path.resolve():
        raise DataContractError(
            f"Managed cache file {canonical_path.name!r} does not match recorded artifact {filename!r} for job {job_id}"
        )

    parsed = _parse_all_scope_files(folder, state, checked_path, download)
    if parsed is None:
        raise DataContractError(f"Cached job {job_id} has no valid credential-free scope record")
    factors, start, end, codes, data_version, scope_kind, scope_kinds, acc_scope, sec_scope = parsed

    if expected_sha256 is not None:
        caller_sha = validate_sha256(expected_sha256)
        if caller_sha != sha:
            raise DataContractError(
                f"SHA-256 mismatch for {checked_path.name}: expected {caller_sha}, managed cache record has {sha}"
            )
    if expected_version is not None:
        _validate_version_match(data_version, expected_version, job_id)
    if expected_account_scope is not None or acc_scope is not None:
        _validate_account_scope_match(acc_scope, expected_account_scope, job_id)
    if expected_factors:
        req_factors = tuple(validate_factor_id(f) for f in expected_factors)
        if not set(req_factors).issubset(factors):
            raise DataContractError(
                f"Requested factors {req_factors!r} contradict managed cache scope {factors!r} for job {job_id}"
            )

    return CachedFactorExport(
        job_id=job_id,
        path=checked_path,
        filename=filename,
        bytes=total,
        sha256=sha,
        factors=factors,
        start=start,
        end=end,
        codes=codes,
        data_version=data_version,
        scope_kind=scope_kind,
        scope_kinds=scope_kinds,
        account_scope=acc_scope,
        security_scope=sec_scope,
        project_root=resolved_project_root,
        sha256_verified=False,
    )


def verify_cached_export(
    project: str | Path,
    job_id: str,
    *,
    expected_version: str | None = None,
    expected_account_scope: str | None = None,
    expected_sha256: str | None = None,
) -> CachedFactorExport:
    """Verify one cached MCP factor export under ``xyquant-data/mcp-cache/factors/<job_id>/``."""
    if expected_version is not None:
        validate_version_id(expected_version, "expected_version")
    if expected_account_scope is not None:
        validate_account_scope(expected_account_scope, "expected_account_scope")
    if expected_sha256 is not None:
        validate_sha256(expected_sha256, "expected_sha256")
    canonical_project = Path(project).expanduser().resolve()
    download = get_factor_download()
    state: Any = None
    for attempt in range(_READ_RETRY_ATTEMPTS):
        try:
            state = download.status(str(project), job_id)
            break
        except PermissionError as exc:
            if attempt + 1 == _READ_RETRY_ATTEMPTS:
                raise DataContractError(f"Cached job {job_id} is temporarily locked or unreadable") from exc
            time.sleep(_READ_RETRY_DELAY)
        except (download.DownloadError, ValueError, TypeError, KeyError, OSError, UnicodeDecodeError) as exc:
            raise DataContractError(f"Cached job {job_id} failed verification: {exc}") from exc

    if not isinstance(state, Mapping) or state.get("status") != "ready":
        status_val = state.get("status") if isinstance(state, Mapping) else None
        raise DataContractError(f"Cached job {job_id} is not ready (status={status_val!r})")
    raw_path = state.get("path")
    if not isinstance(raw_path, str) or not raw_path:
        raise DataContractError(f"Cached job {job_id} missing verified artifact path")
    path = Path(raw_path)
    folder = path.parent
    checked_path, filename, total, sha = _validated_state_fields(folder, job_id, state, download)
    if checked_path != path:
        raise DataContractError(f"Cached job {job_id} artifact path mismatch")
    if checked_path.lstat().st_nlink != 1:
        raise DataContractError(f"Cached job {job_id} artifact must be a single-link regular file")
    if expected_sha256 is not None and sha != expected_sha256:
        raise DataContractError(
            f"Cached job {job_id} SHA-256 {sha} does not match expected {expected_sha256}"
        )

    parsed = _parse_all_scope_files(folder, state, checked_path, download)
    if parsed is None:
        raise DataContractError(f"Cached job {job_id} has no valid credential-free scope record")
    factors, start, end, codes, data_version, scope_kind, scope_kinds, acc_scope, sec_scope = parsed
    _verify_artifact_structure(checked_path, factors)
    _validate_version_match(data_version, expected_version, job_id)
    if expected_account_scope is not None or acc_scope is not None:
        _validate_account_scope_match(acc_scope, expected_account_scope, job_id)
    return CachedFactorExport(
        job_id=job_id,
        path=checked_path,
        filename=filename,
        bytes=total,
        sha256=sha,
        factors=factors,
        start=start,
        end=end,
        codes=codes,
        data_version=data_version,
        scope_kind=scope_kind,
        scope_kinds=scope_kinds,
        account_scope=acc_scope,
        security_scope=sec_scope,
        project_root=canonical_project,
        sha256_verified=True,
    )


def _classify_scan_rejection(exc: Exception) -> str:
    msg = str(exc).lower()
    if "no valid credential-free scope record" in msg:
        return "missing_scope_record"
    if "not ready" in msg:
        return "cache_not_ready"
    if "file_changed" in msg or "sha-256" in msg or "checksum" in msg or "size" in msg or "truncated" in msg:
        return "digest_mismatch"
    if "symlink" in msg or "link" in msg or "invalid_path" in msg or "unsafe" in msg:
        return "unsafe_path"
    if "unknown account_scope" in msg or "unknown caller account" in msg:
        return "account_scope_unknown"
    if "account_scope" in msg:
        return "account_scope_mismatch"
    return "corrupt_cache_artifact"


def scan_cached_exports(
    project: str | Path,
    *,
    verify_sha256: bool = False,
    expected_account_scope: str | None = None,
) -> tuple[list[CachedFactorExport], list[dict[str, Any]]]:
    """Read-only scan of ``xyquant-data/mcp-cache/factors/`` returning valid caches and rejected directory diagnostics.

    Never creates directories, never writes/modifies any file, and never sends network requests.
    Enforces account_scope isolation on both fast scan and full SHA-256 scan so foreign-account or
    mismatched-account caches are never returned as valid entries.
    When ``verify_sha256=False`` (fast scan), returned items carry ``sha256_verified=False`` and
    MUST undergo full SHA-256 + content verification before computation.
    """
    if expected_account_scope is not None:
        validate_account_scope(expected_account_scope, "expected_account_scope")
    xydata = get_xyquant_data()
    download = get_factor_download()
    canonical_project = Path(project).expanduser().resolve()
    try:
        base = xydata.data_path(str(project), xydata.FACTOR_CACHE, create=False)
    except Exception:
        return [], []
    if not base.is_dir():
        return [], []

    found: list[CachedFactorExport] = []
    rejected: list[dict[str, Any]] = []
    for entry in sorted(base.iterdir(), key=lambda p: p.name):
        if not entry.is_dir() or not download.JOB.fullmatch(entry.name):
            continue
        job_id = entry.name
        try:
            if verify_sha256:
                found.append(
                    verify_cached_export(
                        project,
                        job_id,
                        expected_account_scope=expected_account_scope,
                    )
                )
            else:
                if not download.regular(entry, directory=True):
                    raise DataContractError(f"Cached job directory is not a regular directory: {job_id}")
                state = _read_regular_json(entry / ".xyquant-state.json", MAX_STATE_BYTES, download)
                path, filename, total, sha = _validated_state_fields(entry, job_id, state, download)
                if path.lstat().st_nlink != 1:
                    raise DataContractError(f"Cached job {job_id} artifact must be a single-link regular file")
                parsed = _parse_all_scope_files(entry, state, path, download)
                if parsed is None:
                    raise DataContractError(f"Cached job {job_id} has no valid credential-free scope record")
                factors, start, end, codes, data_version, scope_kind, scope_kinds, acc_scope, sec_scope = parsed
                if expected_account_scope is not None or acc_scope is not None:
                    _validate_account_scope_match(acc_scope, expected_account_scope, job_id)
                found.append(
                    CachedFactorExport(
                        job_id=job_id,
                        path=path,
                        filename=filename,
                        bytes=total,
                        sha256=sha,
                        factors=factors,
                        start=start,
                        end=end,
                        codes=codes,
                        data_version=data_version,
                        scope_kind=scope_kind,
                        scope_kinds=scope_kinds,
                        account_scope=acc_scope,
                        security_scope=sec_scope,
                        project_root=canonical_project,
                        sha256_verified=False,
                    )
                )
        except Exception as exc:
            rejected.append(
                {
                    "job_id": job_id,
                    "reason_code": _classify_scan_rejection(exc),
                    "message": str(exc),
                }
            )
            continue
    return found, rejected


def discover_cached_exports(
    project: str | Path,
    *,
    verify_sha256: bool = True,
    expected_account_scope: str | None = None,
) -> list[CachedFactorExport]:
    """Read-only scan of ``xyquant-data/mcp-cache/factors/`` returning all valid cached exports."""
    found, _ = scan_cached_exports(
        project,
        verify_sha256=verify_sha256,
        expected_account_scope=expected_account_scope,
    )
    return found


def find_matching_cache(
    cached_exports: Sequence[CachedFactorExport],
    shard: ExportShard,
    *,
    expected_version: str | None = None,
    expected_account_scope: str | None = None,
) -> CachedFactorExport | None:
    """Find a verified cached export that covers a planned shard with consistent version."""
    for item in cached_exports:
        if item.covers_shard(
            shard,
            expected_version=expected_version,
            expected_account_scope=expected_account_scope,
        ):
            return item
    return None


def apply_cache_hits(
    plan: ExportPlan,
    project: str | Path,
    *,
    verify_sha256: bool = True,
    expected_account_scope: str | None = None,
) -> tuple[ExportPlan, list[CachedFactorExport]]:
    """Mark any shards already satisfied by verified local cache as ``cached``."""
    cached = discover_cached_exports(
        project,
        verify_sha256=verify_sha256,
        expected_account_scope=expected_account_scope,
    )
    matched: list[CachedFactorExport] = []
    for shard in plan.pending_shards():
        hit = find_matching_cache(
            cached,
            shard,
            expected_version=plan.expected_version,
            expected_account_scope=expected_account_scope,
        )
        if hit is not None:
            plan.mark_shard(
                shard.shard_id,
                status="cached",
                job_id=hit.job_id,
                sha256=hit.sha256,
                bytes_actual=hit.bytes,
                cache_path=str(hit.path),
                error=None,
            )
            matched.append(hit)
    return plan, matched
