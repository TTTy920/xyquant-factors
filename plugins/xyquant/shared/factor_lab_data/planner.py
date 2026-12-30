"""MCP factor export planner: batch limits, period/size sharding, privacy, and resume."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
import hashlib
import json
import math
import os
from pathlib import Path
import time
from typing import Any, Mapping, Sequence
import uuid

from .catalog import FactorCatalog, validate_authorized_factors
from .contracts import (
    DataContractError,
    is_a_share,
    iso_date,
    normalize_code,
    validate_factor_id,
    validate_sha256,
    validate_version_id,
)

MAX_FACTORS_PER_EXPORT = 10
MAX_CODES_PER_EXPORT = 200
DEFAULT_MAX_DAYS_PER_SHARD = 90
DEFAULT_MAX_ESTIMATED_BYTES = 64 * 1024 * 1024  # 64 MiB compressed estimate per shard
DEFAULT_FULL_MARKET_STOCKS = 5500
ESTIMATED_BYTES_PER_FACTOR_DAY_STOCK = 8  # Conservative compressed parquet estimate
SHARD_STATUSES = {"pending", "submitted", "ready", "cached", "failed", "interrupted"}
PLAN_UUID_NAMESPACE = uuid.UUID("a4b2c7c1-7d5b-4e0e-8d95-8306f0f0a912")


@dataclass
class ExportShard:
    """One atomic MCP ``create_export`` call within an ExportPlan."""

    shard_id: str
    request_id: str
    factors: tuple[str, ...]
    start: str
    end: str
    upload_codes: tuple[str, ...] = ()  # Empty means authorized full-market export
    estimated_bytes: int = 0
    status: str = "pending"
    job_id: str | None = None
    sha256: str | None = None
    bytes_actual: int | None = None
    cache_path: str | None = None
    error: str | None = None

    def to_mcp_create_export_params(self) -> dict[str, Any]:
        """Return exact credential-free arguments for MCP ``create_export``."""
        params: dict[str, Any] = {
            "factors": list(self.factors),
            "start": self.start,
            "end": self.end,
            "request_id": self.request_id,
        }
        if self.upload_codes:
            params["codes"] = list(self.upload_codes)
        return params

    def to_dict(self) -> dict[str, Any]:
        return {
            "shard_id": self.shard_id,
            "request_id": self.request_id,
            "factors": list(self.factors),
            "start": self.start,
            "end": self.end,
            "upload_codes": list(self.upload_codes),
            "estimated_bytes": self.estimated_bytes,
            "status": self.status,
            "job_id": self.job_id,
            "sha256": self.sha256,
            "bytes_actual": self.bytes_actual,
            "cache_path": self.cache_path,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ExportShard":
        if not isinstance(data, Mapping):
            raise DataContractError("ExportShard entry must be a JSON object")
        status = str(data.get("status", "pending"))
        if status not in SHARD_STATUSES:
            raise DataContractError(f"Invalid shard status: {status!r}")
        raw_factors = data.get("factors")
        if not isinstance(raw_factors, list):
            raise DataContractError("Shard factors must be a list")
        factors = tuple(validate_factor_id(f) for f in raw_factors)
        if not 1 <= len(factors) <= MAX_FACTORS_PER_EXPORT:
            raise DataContractError(f"Shard factors count must be in 1..{MAX_FACTORS_PER_EXPORT}")
        if len(set(factors)) != len(factors):
            raise DataContractError("Duplicate factors in shard")
        raw_codes = data.get("upload_codes", ())
        if not isinstance(raw_codes, (list, tuple)):
            raise DataContractError("Shard upload_codes must be a list")
        upload_codes = tuple(normalize_code(c) for c in raw_codes)
        if len(upload_codes) > MAX_CODES_PER_EXPORT:
            raise DataContractError(f"Shard upload_codes exceeds limit {MAX_CODES_PER_EXPORT}")
        start = iso_date(data.get("start"))
        end = iso_date(data.get("end"))
        if start > end:
            raise DataContractError("Shard start date cannot exceed end date")
        raw_sha = data.get("sha256")
        sha256_val = validate_sha256(raw_sha) if raw_sha is not None else None
        raw_bytes = data.get("bytes_actual")
        if raw_bytes is not None:
            if type(raw_bytes) is not int or raw_bytes < 0:
                raise DataContractError(f"Invalid shard bytes_actual: {raw_bytes!r}")
        return cls(
            shard_id=str(data["shard_id"]),
            request_id=str(uuid.UUID(str(data["request_id"]))),
            factors=factors,
            start=start,
            end=end,
            upload_codes=upload_codes,
            estimated_bytes=int(data.get("estimated_bytes", 0)),
            status=status,
            job_id=str(data["job_id"]) if data.get("job_id") else None,
            sha256=sha256_val,
            bytes_actual=raw_bytes,
            cache_path=str(data["cache_path"]) if data.get("cache_path") else None,
            error=str(data["error"]) if data.get("error") else None,
        )


@dataclass
class ExportPlan:
    """Resumable multi-shard MCP export plan with version pinning and privacy enforcement."""

    plan_id: str
    factors: tuple[str, ...]
    start: str
    end: str
    pool_mode: str  # "all_a" | "local_intersection" | "server_filtered"
    local_filter_codes: tuple[str, ...] = ()
    expected_version: str | None = None
    max_factors_per_shard: int = MAX_FACTORS_PER_EXPORT
    max_codes_per_request: int = MAX_CODES_PER_EXPORT
    max_days_per_shard: int = DEFAULT_MAX_DAYS_PER_SHARD
    max_estimated_bytes: int = DEFAULT_MAX_ESTIMATED_BYTES
    shards: list[ExportShard] = field(default_factory=list)

    @property
    def total_shards(self) -> int:
        return len(self.shards)

    def pending_shards(self) -> list[ExportShard]:
        return [s for s in self.shards if s.status in ("pending", "failed", "interrupted")]

    def completed_shards(self) -> list[ExportShard]:
        return [s for s in self.shards if s.status in ("ready", "cached")]

    def is_complete(self) -> bool:
        return bool(self.shards) and all(s.status in ("ready", "cached") for s in self.shards)

    def summary(self) -> dict[str, Any]:
        counts = {st: 0 for st in sorted(SHARD_STATUSES)}
        for shard in self.shards:
            counts[shard.status] = counts.get(shard.status, 0) + 1
        return {
            "plan_id": self.plan_id,
            "n_factors": len(self.factors),
            "start": self.start,
            "end": self.end,
            "pool_mode": self.pool_mode,
            "local_filter_count": len(self.local_filter_codes),
            "expected_version": self.expected_version,
            "total_shards": len(self.shards),
            "total_estimated_bytes": sum(s.estimated_bytes for s in self.shards),
            "status_counts": counts,
            "is_complete": self.is_complete(),
        }

    def mark_shard(
        self,
        shard_id: str,
        *,
        status: str,
        job_id: str | None = None,
        sha256: str | None = None,
        bytes_actual: int | None = None,
        cache_path: str | None = None,
        error: str | None = None,
    ) -> ExportShard:
        if status not in SHARD_STATUSES:
            raise DataContractError(f"Invalid shard status: {status!r}")
        for shard in self.shards:
            if shard.shard_id == shard_id:
                shard.status = status
                if job_id is not None:
                    shard.job_id = job_id
                if sha256 is not None:
                    shard.sha256 = sha256
                if bytes_actual is not None:
                    shard.bytes_actual = bytes_actual
                if cache_path is not None:
                    shard.cache_path = cache_path
                shard.error = error
                return shard
        raise DataContractError(f"Unknown shard_id: {shard_id!r}")

    def to_dict(self, *, include_local_codes: bool = False) -> dict[str, Any]:
        """Serialize plan cleanly. By default omits private watchlist codes to avoid leakage."""
        return {
            "schema_version": 1,
            "plan_id": self.plan_id,
            "factors": list(self.factors),
            "start": self.start,
            "end": self.end,
            "pool_mode": self.pool_mode,
            "local_filter_count": len(self.local_filter_codes),
            "local_filter_codes": list(self.local_filter_codes) if include_local_codes else [],
            "expected_version": self.expected_version,
            "max_factors_per_shard": self.max_factors_per_shard,
            "max_codes_per_request": self.max_codes_per_request,
            "max_days_per_shard": self.max_days_per_shard,
            "max_estimated_bytes": self.max_estimated_bytes,
            "shards": [s.to_dict() for s in self.shards],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ExportPlan":
        if not isinstance(data, Mapping):
            raise DataContractError("ExportPlan must be a JSON object")
        if data.get("schema_version") != 1:
            raise DataContractError("ExportPlan schema_version must be 1")
        raw_factors = data.get("factors")
        if not isinstance(raw_factors, list) or not raw_factors:
            raise DataContractError("ExportPlan factors must be a non-empty list")
        factors = tuple(validate_factor_id(f) for f in raw_factors)
        if len(set(factors)) != len(factors):
            raise DataContractError("Duplicate factors in ExportPlan")
        start = iso_date(data.get("start"))
        end = iso_date(data.get("end"))
        if start > end:
            raise DataContractError("ExportPlan start date cannot exceed end date")
        pool_mode = str(data.get("pool_mode", ""))
        if pool_mode not in {"all_a", "local_intersection", "server_filtered"}:
            raise DataContractError(f"Invalid ExportPlan pool_mode: {pool_mode!r}")
        raw_local = data.get("local_filter_codes", ())
        if not isinstance(raw_local, (list, tuple)):
            raise DataContractError("ExportPlan local_filter_codes must be a list")
        raw_expected = data.get("expected_version")
        expected_version = (
            None if raw_expected is None else validate_version_id(raw_expected, "expected_version")
        )
        raw_shards = data.get("shards")
        if not isinstance(raw_shards, list):
            raise DataContractError("ExportPlan shards must be a list")
        shards = [ExportShard.from_dict(item) for item in raw_shards]
        shard_ids = [s.shard_id for s in shards]
        if len(set(shard_ids)) != len(shard_ids):
            raise DataContractError("Duplicate shard_id in ExportPlan")
        return cls(
            plan_id=str(data["plan_id"]),
            factors=factors,
            start=start,
            end=end,
            pool_mode=pool_mode,
            local_filter_codes=tuple(normalize_code(c) for c in raw_local),
            expected_version=expected_version,
            max_factors_per_shard=int(data.get("max_factors_per_shard", MAX_FACTORS_PER_EXPORT)),
            max_codes_per_request=int(data.get("max_codes_per_request", MAX_CODES_PER_EXPORT)),
            max_days_per_shard=int(data.get("max_days_per_shard", DEFAULT_MAX_DAYS_PER_SHARD)),
            max_estimated_bytes=int(data.get("max_estimated_bytes", DEFAULT_MAX_ESTIMATED_BYTES)),
            shards=shards,
        )


def _split_date_windows(start: str, end: str, max_days: int) -> list[tuple[str, str]]:
    if max_days < 1:
        raise DataContractError("max_days_per_shard must be >= 1")
    d0 = date.fromisoformat(iso_date(start))
    d1 = date.fromisoformat(iso_date(end))
    if d0 > d1:
        raise DataContractError(f"start ({start}) > end ({end})")
    windows: list[tuple[str, str]] = []
    cur = d0
    step = timedelta(days=max_days - 1)
    while cur <= d1:
        win_end = min(cur + step, d1)
        windows.append((cur.isoformat(), win_end.isoformat()))
        cur = win_end + timedelta(days=1)
    return windows


def _estimate_shard_bytes(n_factors: int, start: str, end: str, n_stocks: int) -> int:
    cal_days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    trading_days_est = max(1, int(math.ceil(cal_days * 245.0 / 365.0)))
    return int(n_factors * trading_days_est * max(1, n_stocks) * ESTIMATED_BYTES_PER_FACTOR_DAY_STOCK)


def _deterministic_shard_ids(
    factors: tuple[str, ...],
    start: str,
    end: str,
    upload_codes: tuple[str, ...],
    expected_version: str | None,
) -> tuple[str, str]:
    canonical = json.dumps(
        {
            "factors": list(factors),
            "start": start,
            "end": end,
            "codes": list(upload_codes),
            "version": expected_version or "",
        },
        sort_keys=True,
        ensure_ascii=True,
    )
    shard_id = hashlib.sha256(canonical.encode("ascii")).hexdigest()[:16]
    request_id = str(uuid.uuid5(PLAN_UUID_NAMESPACE, canonical))
    return shard_id, request_id


def build_export_plan(
    factors: Sequence[str],
    start: str,
    end: str,
    *,
    codes: Sequence[str] | None = None,
    private_pool: bool = True,
    catalog: FactorCatalog | None = None,
    expected_version: str | None = None,
    max_factors_per_shard: int = MAX_FACTORS_PER_EXPORT,
    max_codes_per_request: int = MAX_CODES_PER_EXPORT,
    max_days_per_shard: int = DEFAULT_MAX_DAYS_PER_SHARD,
    max_estimated_bytes: int = DEFAULT_MAX_ESTIMATED_BYTES,
    estimated_market_stocks: int = DEFAULT_FULL_MARKET_STOCKS,
) -> ExportPlan:
    """Build a bounded, deterministic, resumable MCP factor export plan.

    Rules enforced:
    - Each shard requests at most ``max_factors_per_shard`` (hard capped at 10).
    - Server ``codes`` filter is hard capped at 200; when ``private_pool=True`` or
      ``len(codes) > 200``, codes are NEVER uploaded and local intersection is enforced.
    - Shards are split by both calendar period and estimated byte size.
    """
    start_iso, end_iso = iso_date(start), iso_date(end)
    if start_iso > end_iso:
        raise DataContractError("Export start date cannot exceed end date")
    if not 1 <= max_factors_per_shard <= MAX_FACTORS_PER_EXPORT:
        raise DataContractError(f"max_factors_per_shard must be in 1..{MAX_FACTORS_PER_EXPORT}")
    if not 1 <= max_codes_per_request <= MAX_CODES_PER_EXPORT:
        raise DataContractError(f"max_codes_per_request must be in 1..{MAX_CODES_PER_EXPORT}")
    if max_estimated_bytes < 1024:
        raise DataContractError("max_estimated_bytes must be >= 1024")

    if catalog is not None:
        validate_authorized_factors(catalog, factors, start=start_iso, end=end_iso, strict_window=True)
        if expected_version is None and catalog.catalog_version is not None:
            expected_version = catalog.catalog_version

    if expected_version is not None:
        expected_version = validate_version_id(expected_version, "expected_version")

    clean_factors: list[str] = []
    seen_factors: set[str] = set()
    for raw in factors:
        fid = validate_factor_id(raw)
        if fid in seen_factors:
            raise DataContractError(f"Duplicate factor in export plan: {fid}")
        seen_factors.add(fid)
        clean_factors.append(fid)
    if not clean_factors:
        raise DataContractError("Export plan requires at least one factor")

    norm_codes: tuple[str, ...] = ()
    if codes:
        parsed = sorted({normalize_code(c) for c in codes})
        if any(not is_a_share(c) for c in parsed):
            raise DataContractError("Export stock pool accepts A-share stock codes only")
        norm_codes = tuple(parsed)

    # Privacy and 200-code ceiling rule
    if not norm_codes:
        pool_mode = "all_a"
        upload_codes: tuple[str, ...] = ()
        local_filter_codes: tuple[str, ...] = ()
        n_stocks_est = estimated_market_stocks
    elif private_pool or len(norm_codes) > max_codes_per_request:
        pool_mode = "local_intersection"
        upload_codes = ()
        local_filter_codes = norm_codes
        n_stocks_est = estimated_market_stocks
    else:
        pool_mode = "server_filtered"
        upload_codes = norm_codes
        local_filter_codes = norm_codes
        n_stocks_est = len(norm_codes)

    # Dynamically tighten max_days_per_shard if a single 1-factor window would exceed max_estimated_bytes
    bytes_per_factor_day = max(1, int(math.ceil(n_stocks_est * ESTIMATED_BYTES_PER_FACTOR_DAY_STOCK * 245.0 / 365.0)))
    effective_max_days = max_days_per_shard
    effective_max_factors = max_factors_per_shard

    # Shrink factor batch size first if needed, then shrink date window
    while effective_max_factors > 1 and (
        effective_max_factors * effective_max_days * bytes_per_factor_day > max_estimated_bytes
    ):
        effective_max_factors -= 1
    if effective_max_factors * effective_max_days * bytes_per_factor_day > max_estimated_bytes:
        effective_max_days = max(1, max_estimated_bytes // max(1, effective_max_factors * bytes_per_factor_day))

    windows = _split_date_windows(start_iso, end_iso, effective_max_days)
    factor_batches = [
        tuple(clean_factors[i : i + effective_max_factors])
        for i in range(0, len(clean_factors), effective_max_factors)
    ]

    shards: list[ExportShard] = []
    for f_batch in factor_batches:
        for w_start, w_end in windows:
            shard_id, req_id = _deterministic_shard_ids(f_batch, w_start, w_end, upload_codes, expected_version)
            est = _estimate_shard_bytes(len(f_batch), w_start, w_end, n_stocks_est)
            shards.append(
                ExportShard(
                    shard_id=shard_id,
                    request_id=req_id,
                    factors=f_batch,
                    start=w_start,
                    end=w_end,
                    upload_codes=upload_codes,
                    estimated_bytes=est,
                )
            )

    plan_digest = hashlib.sha256(
        json.dumps([s.shard_id for s in shards], ensure_ascii=True).encode("ascii")
    ).hexdigest()[:16]
    return ExportPlan(
        plan_id=f"plan-{plan_digest}",
        factors=tuple(clean_factors),
        start=start_iso,
        end=end_iso,
        pool_mode=pool_mode,
        local_filter_codes=local_filter_codes,
        expected_version=expected_version,
        max_factors_per_shard=effective_max_factors,
        max_codes_per_request=max_codes_per_request,
        max_days_per_shard=effective_max_days,
        max_estimated_bytes=max_estimated_bytes,
        shards=shards,
    )


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise DataContractError(f"Duplicate JSON key in ExportPlan: {key!r}")
        out[key] = val
    return out


def save_plan(plan: ExportPlan, path: Path, *, include_local_codes: bool = False) -> Path:
    """Persist an ExportPlan atomically to disk (never contains download credentials)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
    payload = json.dumps(plan.to_dict(include_local_codes=include_local_codes), ensure_ascii=False, indent=2)
    try:
        with tmp.open("w", encoding="utf-8") as stream:
            stream.write(payload + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(8):
            try:
                os.replace(tmp, target)
                break
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(0.02)
    finally:
        tmp.unlink(missing_ok=True)
    return target


def load_plan(path: Path) -> ExportPlan:
    """Load a persisted ExportPlan from disk."""
    target = Path(path)
    raw_text = None
    for attempt in range(5):
        try:
            raw_text = target.read_text(encoding="utf-8")
            break
        except PermissionError as exc:
            if attempt == 4:
                raise DataContractError(f"ExportPlan is locked or unreadable: {target.name}") from exc
            time.sleep(0.02)
        except (OSError, UnicodeDecodeError) as exc:
            raise DataContractError(f"Cannot read ExportPlan: {target.name}") from exc
    try:
        raw = json.loads(raw_text or "", object_pairs_hook=_no_duplicate_keys)
    except DataContractError:
        raise
    except (ValueError, TypeError, RecursionError) as exc:
        raise DataContractError(f"ExportPlan JSON is malformed or truncated: {target.name}") from exc
    try:
        return ExportPlan.from_dict(raw)
    except DataContractError:
        raise
    except (ValueError, TypeError, KeyError) as exc:
        raise DataContractError(f"ExportPlan schema is invalid: {exc}") from exc
