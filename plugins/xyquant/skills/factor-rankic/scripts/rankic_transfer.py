"""Save a verified single-factor MCP export and its credential-free scope."""
import argparse
import json
from pathlib import Path
import sys
import time

from rankic_mcp import MAX_JOB_BYTES, SCOPE_FILE, download, receive_job, scope_from_job

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from shared.execution_status import adapt_download_result, attach_execution_status
sys.path.pop(0)


def _save_with_cache(project, job_id, raw):
    cache_reuse = None
    filename_hint = None
    try:
        if not 0 < len(raw) <= MAX_JOB_BYTES:
            raise ValueError
        job = json.loads(raw)
        if not isinstance(job, dict) or job.get("id") != job_id:
            raise ValueError
        if isinstance(job.get("filename"), str):
            filename_hint = job["filename"]
        scope = scope_from_job(job)
        if job["download"]["expires_at"] <= time.time():
            download.fail("grant_expired", "请为同一任务重新取得下载凭据。")
        result, cache_reuse = download._save_with_cache(project, job)
        folder = download.job_folder(project, job_id, False)
        # The common atomic writer can also publish the scope without retaining a grant.
        download.store(folder, scope, filename=SCOPE_FILE)
        return result, cache_reuse
    except download.DownloadError as exc:
        if exc.code in ("file_conflict", "file_changed", "checksum_mismatch"):
            cache_reuse = download._cache_reuse_summary(
                "rejected", reused=False, verified_sha256=True,
                job_id=job_id, filename=filename_hint, miss_reason="checksum_mismatch",
            )
        elif exc.code in ("grant_expired", "permission_denied", "download_unavailable"):
            cache_reuse = download._cache_reuse_summary(
                "miss", reused=False, verified_sha256=False,
                job_id=job_id, filename=filename_hint,
                miss_reason="expired" if exc.code == "grant_expired" else "other",
                authorization_required=True,
            )
        return dict(status="failed", code=exc.code, message=str(exc)), cache_reuse
    except (ValueError, TypeError, KeyError, OSError, RecursionError, OverflowError):
        return dict(status="failed", code="invalid_job", message="历史因子导出任务或本地缓存不可用。"), cache_reuse


def save(project, job_id, raw):
    result, _ = _save_with_cache(project, job_id, raw)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("save", "receive"))
    parser.add_argument("--job", required=True)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--wait-seconds", type=int, default=120, choices=range(15, 241), metavar="15..240")
    args = parser.parse_args()
    if not download.JOB.fullmatch(args.job) or not args.project.is_absolute() or not args.project.is_dir():
        parser.error("expected a job ID and an existing absolute project directory")
    cache_holder = [None]
    if args.action == "save":
        result, cache_holder[0] = _save_with_cache(args.project, args.job, sys.stdin.buffer.read(MAX_JOB_BYTES + 1))
    else:
        def _receive_transfer(raw):
            res, cinfo = _save_with_cache(args.project, args.job, raw)
            cache_holder[0] = cinfo
            return res
        result = receive_job(args.job, args.wait_seconds, _receive_transfer)
    exit_code = 0 if result["status"] == "ready" else 2
    exec_status = adapt_download_result(result, exit_code=exit_code, cache_reuse=cache_holder[0])
    output = attach_execution_status(result, exec_status)
    print(json.dumps(output, ensure_ascii=True))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
