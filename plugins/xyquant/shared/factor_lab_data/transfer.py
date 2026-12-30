"""Safe MCP export reception, scope pinning, and interrupted-plan resumption.

Strictly reuses ``plugins/xyquant/skills/factor-download/scripts/download.py``
and ``mcp_receive.py``. Download tickets and URLs are never persisted to disk,
logs, scope files, or return payloads.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Iterator, Mapping

from ._compat import get_factor_download, get_mcp_receive
from .contracts import DataContractError, is_a_share, iso_date, normalize_code, validate_factor_id, validate_version_id
from .planner import MAX_CODES_PER_EXPORT, MAX_FACTORS_PER_EXPORT, ExportPlan, ExportShard, save_plan

SCOPE_FILE = ".xyquant-lab-scope.json"
LAB_LOCK_FILE = ".xyquant-lab.lock"
MAX_FACTOR_BYTES = 1024**3
_REPLACE_RETRY_ATTEMPTS = 8
_REPLACE_RETRY_DELAY = 0.02
_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.Lock] = {}


def _get_thread_lock(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


@contextmanager
def _lab_file_lock(path: Path, *, deadline: float, download: Any) -> Iterator[None]:
    """Thread-safe and process-safe exclusive file lock without pre-lock write races on Windows."""
    tlock = _get_thread_lock(path)
    wait_timeout = max(0.0, deadline - time.time())
    if not tlock.acquire(timeout=wait_timeout):
        download.fail("busy", "项目中已有下载在运行。")
    try:
        download.regular(path)
        fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        locked = False
        try:
            if os.name == "nt":
                import msvcrt

                def _try_acquire() -> None:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

                def _release() -> None:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                def _try_acquire() -> None:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

                def _release() -> None:
                    fcntl.flock(fd, fcntl.LOCK_UN)

            while True:
                try:
                    _try_acquire()
                    locked = True
                    break
                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    if time.time() >= deadline:
                        download.fail("busy", "项目中已有下载在运行。")
                    time.sleep(0.05)
            yield
        finally:
            if locked:
                try:
                    _release()
                except OSError:
                    pass
            os.close(fd)
    finally:
        tlock.release()


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise DataContractError(f"Duplicate JSON key: {key!r}")
        out[key] = val
    return out


def _strict_json_loads(raw: bytes | str) -> Any:
    if isinstance(raw, (bytes, bytearray)):
        text = raw.decode("utf-8")
    else:
        text = raw
    return json.loads(text, object_pairs_hook=_no_duplicate_keys)


def _atomic_store_json(folder: Path, data: Mapping[str, Any], *, filename: str, download: Any) -> Path:
    target = folder / filename
    download.regular(target)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        delete=False,
        dir=folder,
        prefix=".xyquant-lab-scope-",
    ) as out:
        tmp = Path(out.name)
        try:
            json.dump(data, out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            out.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        for attempt in range(_REPLACE_RETRY_ATTEMPTS):
            try:
                os.replace(tmp, target)
                break
            except PermissionError:
                if attempt + 1 == _REPLACE_RETRY_ATTEMPTS:
                    raise
                time.sleep(_REPLACE_RETRY_DELAY)
    finally:
        tmp.unlink(missing_ok=True)
    return target


def _extract_job_version(job: Mapping[str, Any], selection: Mapping[str, Any]) -> str | None:
    candidates: list[str] = []
    for raw_val in (job.get("data_version"), job.get("version"), selection.get("data_version")):
        if raw_val is None:
            continue
        if isinstance(raw_val, str) and raw_val == "":
            continue
        validated = validate_version_id(raw_val, "data_version")
        if validated not in candidates:
            candidates.append(validated)
    if len(candidates) > 1:
        raise DataContractError(f"Conflicting data_version declarations in MCP job: {candidates!r}")
    return candidates[0] if candidates else None


def scope_from_job(job: Mapping[str, Any]) -> dict[str, Any]:
    """Extract and validate a credential-free scope record from a ready MCP job dict."""
    download = get_factor_download()
    job_id, filename, size, digest, _ = download.checked_job(job)
    selection = job.get("selection")
    if (
        not isinstance(selection, Mapping)
        or not isinstance(selection.get("factors"), list)
        or not 1 <= len(selection["factors"]) <= MAX_FACTORS_PER_EXPORT
    ):
        raise DataContractError(
            f"MCP factor export must declare 1..{MAX_FACTORS_PER_EXPORT} factors in selection"
        )
    factors = [validate_factor_id(f) for f in selection["factors"]]
    if len(set(factors)) != len(factors):
        raise DataContractError("Duplicate factors in MCP export selection")

    start = iso_date(selection.get("start"))
    end = iso_date(selection.get("end"))
    if start > end:
        raise DataContractError("MCP export selection has inverted start/end dates")

    raw_codes = selection.get("codes", [])
    if raw_codes is None:
        raw_codes = []
    if not isinstance(raw_codes, list):
        raise DataContractError("MCP export selection.codes must be a list")
    codes = sorted({normalize_code(c) for c in raw_codes})
    if len(codes) > MAX_CODES_PER_EXPORT:
        raise DataContractError(f"MCP export codes exceed limit {MAX_CODES_PER_EXPORT}")
    if any(not is_a_share(c) for c in codes):
        raise DataContractError("MCP export selection contains non-A-share stock codes")

    data_version = _extract_job_version(job, selection)

    return {
        "schema_version": 1,
        "job_id": job_id,
        "filename": filename,
        "bytes": size,
        "sha256": digest,
        "factors": factors,
        "start": start,
        "end": end,
        "codes": codes,
        "data_version": data_version,
    }


def _inspect_existing_healthy_cache(
    folder: Path,
    job_id: str,
    download: Any,
) -> tuple[dict[str, Any], Path] | None:
    state_file = folder / ".xyquant-state.json"
    try:
        if not download.regular(state_file) or state_file.stat().st_size > 4096:
            return None
        state = _strict_json_loads(state_file.read_bytes())
        if not isinstance(state, dict) or state.get("status") != "ready" or state.get("job_id") != job_id:
            return None
        total = state.get("total")
        sha = state.get("sha256")
        if type(total) is not int or not 0 < total <= MAX_FACTOR_BYTES or not isinstance(sha, str):
            return None
        dest = download.state_target(folder, state)
        if not download.matches(dest, total, sha):
            return None
        return state, dest
    except Exception:
        return None


def _existing_scope_relation(folder: Path, new_scope: Mapping[str, Any], download: Any) -> str:
    marker = folder / SCOPE_FILE
    if not marker.exists() and not marker.is_symlink():
        return "missing"
    try:
        if not download.regular(marker):
            return "conflict"
        raw = marker.read_bytes()
        if not raw or len(raw) > 262_144:
            return "corrupt"
        existing = _strict_json_loads(raw)
        if not isinstance(existing, dict):
            return "corrupt"
    except Exception:
        return "corrupt"

    if existing.get("job_id") != new_scope["job_id"] or existing.get("sha256") != new_scope["sha256"]:
        return "conflict"
    if (
        existing.get("filename") != new_scope["filename"]
        or existing.get("bytes") != new_scope["bytes"]
        or existing.get("factors") != new_scope["factors"]
        or existing.get("start") != new_scope["start"]
        or existing.get("end") != new_scope["end"]
        or existing.get("codes") != new_scope["codes"]
    ):
        return "conflict"
    if existing.get("data_version") != new_scope["data_version"]:
        return "conflict"
    return "identical"


def save_factor_export(
    project: str | Path,
    job_id: str,
    raw_job: bytes | str | Mapping[str, Any],
    *,
    expected_version: str | None = None,
) -> dict[str, Any]:
    """Download, verify SHA-256/bytes via existing download.py, and store credential-free scope."""
    download = get_factor_download()
    mcp_receive = get_mcp_receive()
    try:
        download.check_id(job_id)
        if isinstance(raw_job, (bytes, bytearray)):
            if not 0 < len(raw_job) <= mcp_receive.MAX_JOB_BYTES:
                raise DataContractError("Job payload size out of bounds")
            job = _strict_json_loads(raw_job)
        elif isinstance(raw_job, str):
            raw_bytes = raw_job.encode("utf-8")
            if not 0 < len(raw_bytes) <= mcp_receive.MAX_JOB_BYTES:
                raise DataContractError("Job payload size out of bounds")
            job = _strict_json_loads(raw_job)
        elif isinstance(raw_job, Mapping):
            job = dict(raw_job)
        else:
            raise DataContractError("Job payload must be bytes, JSON string, or dict")

        if not isinstance(job, dict) or job.get("id") != job_id:
            raise DataContractError("Job ID mismatch")
        scope = scope_from_job(job)
        if expected_version is not None:
            expected_v = validate_version_id(expected_version, "expected_version")
            if scope["data_version"] != expected_v:
                raise DataContractError(
                    f"Version mismatch: expected {expected_v!r}, got {scope['data_version']!r}"
                )
        if job["download"]["expires_at"] <= time.time():
            download.fail("grant_expired", "请为同一任务重新取得下载凭据。")

        folder = download.job_folder(str(project), job_id, True)
        with _lab_file_lock(folder / LAB_LOCK_FILE, deadline=time.time() + 30, download=download):
            existing = _inspect_existing_healthy_cache(folder, job_id, download)
            if existing is not None:
                existing_state, existing_dest = existing
                if (
                    existing_state.get("filename") != scope["filename"]
                    or existing_state.get("total") != scope["bytes"]
                    or existing_state.get("sha256") != scope["sha256"]
                ):
                    download.fail("file_conflict", "目标任务已存在健康缓存且内容不同，拒绝覆盖。")
                relation = _existing_scope_relation(folder, scope, download)
                if relation == "conflict":
                    download.fail("scope_conflict", "目标任务已存在健康范围记录且口径冲突，拒绝覆盖。")
                if relation != "identical":
                    with _lab_file_lock(folder / ".xyquant.lock", deadline=time.time() + 30, download=download):
                        _atomic_store_json(folder, scope, filename=SCOPE_FILE, download=download)
                return {
                    "status": "ready",
                    "job_id": job_id,
                    "path": str(existing_dest),
                    "bytes": scope["bytes"],
                    "sha256": scope["sha256"],
                    "factors": scope["factors"],
                    "start": scope["start"],
                    "end": scope["end"],
                    "codes": scope["codes"],
                    "data_version": scope["data_version"],
                }

            result = download.save(str(project), job)
            with _lab_file_lock(folder / ".xyquant.lock", deadline=time.time() + 30, download=download):
                _atomic_store_json(folder, scope, filename=SCOPE_FILE, download=download)
            return {
                "status": result["status"],
                "job_id": job_id,
                "path": result.get("path"),
                "bytes": scope["bytes"],
                "sha256": scope["sha256"],
                "factors": scope["factors"],
                "start": scope["start"],
                "end": scope["end"],
                "codes": scope["codes"],
                "data_version": scope["data_version"],
            }
    except download.DownloadError as exc:
        return {"status": "failed", "code": exc.code, "message": str(exc)}
    except (DataContractError, ValueError, TypeError, KeyError, OSError, RecursionError, OverflowError) as exc:
        return {"status": "failed", "code": "invalid_job", "message": str(exc)}


def receive_factor_export(
    project: str | Path,
    job_id: str,
    *,
    wait_seconds: int = 120,
    expected_version: str | None = None,
) -> dict[str, Any]:
    """Receive one ready MCP export job over 127.0.0.1 one-shot nonce handoff."""
    download = get_factor_download()
    mcp_receive = get_mcp_receive()
    download.check_id(job_id)
    return mcp_receive.receive_job(
        job_id,
        wait_seconds,
        lambda raw: save_factor_export(project, job_id, raw, expected_version=expected_version),
    )


def resume_export_plan(
    plan: ExportPlan,
    project: str | Path,
    fetch_shard: Callable[[ExportShard], dict[str, Any]],
    *,
    plan_path: Path | None = None,
    stop_on_error: bool = False,
) -> ExportPlan:
    """Execute only pending/interrupted/failed shards in ``plan``, persisting progress after each shard.

    ``fetch_shard(shard)`` receives an ``ExportShard`` and returns a credential-free result dict
    with ``status`` in ``{"ready", "cached", "failed", "interrupted"}`` and optional
    ``job_id``, ``sha256``, ``bytes``, ``path``, ``message``.
    """
    for shard in plan.pending_shards():
        try:
            outcome = fetch_shard(shard)
        except Exception as exc:
            plan.mark_shard(shard.shard_id, status="interrupted", error=str(exc))
            if plan_path is not None:
                save_plan(plan, plan_path)
            if stop_on_error:
                break
            continue

        if not isinstance(outcome, Mapping):
            plan.mark_shard(shard.shard_id, status="failed", error="invalid_fetch_outcome")
            if plan_path is not None:
                save_plan(plan, plan_path)
            if stop_on_error:
                break
            continue

        status = str(outcome.get("status", "failed"))
        if status in ("ready", "cached"):
            if plan.expected_version is not None and "data_version" in outcome:
                returned_ver = outcome.get("data_version")
                if returned_ver != plan.expected_version:
                    plan.mark_shard(
                        shard.shard_id,
                        status="failed",
                        job_id=outcome.get("job_id"),
                        error=(
                            f"version_mismatch: expected {plan.expected_version!r}, "
                            f"got {returned_ver!r}"
                        ),
                    )
                    if plan_path is not None:
                        save_plan(plan, plan_path)
                    if stop_on_error:
                        break
                    continue
            plan.mark_shard(
                shard.shard_id,
                status=status,
                job_id=outcome.get("job_id"),
                sha256=outcome.get("sha256"),
                bytes_actual=outcome.get("bytes"),
                cache_path=outcome.get("path"),
                error=None,
            )
        else:
            mapped = status if status in ("failed", "interrupted") else "failed"
            plan.mark_shard(
                shard.shard_id,
                status=mapped,
                job_id=outcome.get("job_id"),
                error=str(outcome.get("message") or outcome.get("code") or "shard_failed"),
            )
            if plan_path is not None:
                save_plan(plan, plan_path)
            if stop_on_error:
                break
        if plan_path is not None:
            save_plan(plan, plan_path)
    return plan


def main(argv: list[str] | None = None) -> int:
    download = get_factor_download()
    mcp_receive = get_mcp_receive()
    parser = argparse.ArgumentParser(description="Safe credential-free MCP factor export receiver.")
    parser.add_argument("action", choices=("save", "receive"))
    parser.add_argument("--job", required=True)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--expected-version", default=None)
    parser.add_argument("--wait-seconds", type=int, default=120, choices=range(15, 241), metavar="15..240")
    args = parser.parse_args(argv)
    if not download.JOB.fullmatch(args.job) or not args.project.is_absolute() or not args.project.is_dir():
        parser.error("expected a valid 32-hex job ID and an existing absolute project directory")
    if args.action == "save":
        raw = sys.stdin.buffer.read(mcp_receive.MAX_JOB_BYTES + 1)
        result = save_factor_export(args.project, args.job, raw, expected_version=args.expected_version)
    else:
        result = receive_factor_export(
            args.project, args.job, wait_seconds=args.wait_seconds, expected_version=args.expected_version
        )
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result.get("status") == "ready" else 2


if __name__ == "__main__":
    raise SystemExit(main())
