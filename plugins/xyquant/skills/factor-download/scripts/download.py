"""Save one authorized XYQuant export. The job descriptor is read from stdin."""
import argparse
from contextlib import contextmanager
import errno
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from xyquant_data import DataPathError, FACTOR_CACHE, data_path
from shared.execution_status import (
    STATUS_RETRYABLE_ERROR,
    STATUS_SUCCESS,
    adapt_download_result,
    attach_execution_status,
    classify_error,
    evaluate_execution_status,
)
sys.path.pop(0)

ORIGIN = "https://47.103.215.251"
CHUNK = 1024 * 1024
RETRIES = (2, 5)
JOB = re.compile(r"[0-9a-f]{32}")
HASH = re.compile(r"[0-9a-f]{64}")


class DownloadError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def fail(code, message):
    raise DownloadError(code, message)


def check_id(value):
    if not isinstance(value, str) or not JOB.fullmatch(value):
        fail("invalid_job", "任务编号无效。")
    return value


def check_filename(name):
    if (not isinstance(name, str) or len(name.encode("utf-8")) > 255
            or not re.fullmatch(r'[^/\\:<>"|?*\x00-\x1f\x7f-\x9f]+\.(?:parquet|zip)', name)
            or name.startswith(".") or re.match(r"(?i)^(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³]) *\.", name)):
        fail("invalid_filename", "导出文件名无效。")
    return name


def checked_job(job):
    if not isinstance(job, dict) or job.get("status") != "ready":
        fail("not_ready", "请先查询已就绪的导出任务。")
    jid = check_id(job.get("id"))
    name = check_filename(job.get("filename"))
    size, checksum = job.get("bytes"), job.get("sha256")
    if type(size) is not int or not 0 < size <= 1024 ** 3 or not isinstance(checksum, str) or not HASH.fullmatch(checksum):
        fail("invalid_manifest", "导出文件的大小或校验值无效。")
    grant = job.get("download")
    if not isinstance(grant, dict) or grant.get("url") != ORIGIN + "/mcp/downloads/" + jid:
        fail("download_unavailable", "请取得该任务的下载凭据，或在网站的最近导出中下载。")
    token, expiry = grant.get("ticket"), grant.get("expires_at")
    if (not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,512}", token)
            or type(expiry) not in (float, int) or not math.isfinite(expiry)):
        fail("invalid_grant", "下载凭据格式无效。")
    return jid, name, size, checksum, grant


def regular(path, directory=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    required = stat.S_ISDIR if directory else stat.S_ISREG
    if getattr(info, "st_file_attributes", 0) & 0x400 or not required(info.st_mode):
        fail("invalid_path", "下载路径包含链接或类型不匹配的文件。")
    return True


def job_folder(project, jid, create):
    path = Path(project)
    if not path.is_absolute() or ".." in path.parts or str(path).startswith(("\\\\", "//")):
        fail("invalid_project", "请指定已存在的本地项目绝对路径。")
    for parent in (*reversed(path.parents), path):
        if not regular(parent, directory=True):
            fail("invalid_project", "项目目录不存在。")
    try:
        path = data_path(path, (*FACTOR_CACHE, check_id(jid)), create=create)
    except DataPathError as exc:
        fail("invalid_path", str(exc))
    if not path.is_dir():
        fail("not_found", "项目中没有此下载任务。")
    return path


def state_target(folder, state):
    return folder / check_filename(state.get("filename"))


@contextmanager
def file_lock(path, deadline=None):
    regular(path)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "r+b", buffering=0) as handle:
        if os.name == "nt":
            import msvcrt
            if os.fstat(fd).st_size == 0:
                handle.write(b"0")
            handle.seek(0)
            def acquire():
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            def acquire():
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            try:
                acquire()
                break
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                if deadline is None or time.time() >= deadline:
                    fail("busy", "项目中已有下载在运行。")
                time.sleep(0.25)
        yield


def store(folder, state, *, filename=".xyquant-state.json"):
    target = folder / filename
    regular(target)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False,
                                     dir=folder, prefix=".xyquant-state-") as out:
        tmp = Path(out.name)
        try:
            json.dump(state, out, ensure_ascii=False)
        except BaseException:
            out.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def matches(path, size, checksum):
    if not regular(path) or path.stat().st_size != size:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as src:
        for block in iter(lambda: src.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest() == checksum


def legacy_ready(project, jid):
    """Read the 0.7 portable download only within this project's checked job directory."""
    folder = Path(project)
    for component in ("downloads", "factors", check_id(jid)):
        folder /= component
        if not regular(folder, directory=True):
            return None
    marker = folder / ".xyquant-state.json"
    if not regular(marker) or marker.stat().st_size > 4096:
        return None
    try:
        state = json.loads(marker.read_bytes())
    except (ValueError, OSError):
        return None
    if (not isinstance(state, dict) or state.get("job_id") != jid or state.get("status") != "ready"
            or not isinstance(state.get("path"), str)):
        return None
    target = Path(state["path"])
    if target.parent != folder:
        return None
    name = check_filename(target.name)
    size, digest = state.get("total"), state.get("sha256")
    if (type(size) is not int or not 0 < size <= 1024 ** 3
            or not isinstance(digest, str) or not HASH.fullmatch(digest)
            or not matches(target, size, digest)):
        return None
    return dict(job_id=jid, status="ready", path=str(target), filename=name,
                total=size, bytes=size, sha256=digest, legacy=True)


def status(project, jid):
    try:
        folder = job_folder(project, jid, False)
    except DownloadError as error:
        if error.code == "not_found":
            cached = legacy_ready(project, jid)
            if cached:
                return cached
        raise
    state_file = folder / ".xyquant-state.json"
    if not regular(state_file) or state_file.stat().st_size > 4096:
        fail("not_found", "没有本地任务记录。")
    state = json.loads(state_file.read_text(encoding="utf-8"))
    if state["status"] in ("queued", "downloading", "verifying"):
        try:
            with file_lock(folder / ".xyquant.lock"):
                # Read again under the lock: a writer may just have finished.
                state = json.loads(state_file.read_text(encoding="utf-8"))
                if state["status"] in ("queued", "downloading", "verifying"):
                    state["status"] = "interrupted"
        except DownloadError as error:
            if error.code != "busy":
                raise
    if state["status"] == "ready":
        target = state_target(folder, state)
        if state.get("job_id") != jid or not matches(target, state["total"], state["sha256"]):
            fail("file_changed", "任务文件已移动、删除或发生变化。")
        state["path"] = str(target)
    return state


class RefuseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        fail("redirect_refused", "下载地址发生重定向，请重新查询导出任务。")


def transfer(grant, part, size, checksum, progress):
    if grant["expires_at"] <= time.time():
        fail("grant_expired", "请为同一任务重新取得下载凭据。")
    request = urllib.request.Request(grant["url"], headers={
        "Authorization": "XYQuant-Download " + grant["ticket"], "Accept-Encoding": "identity"})
    opener = urllib.request.build_opener(RefuseRedirect)
    digest = hashlib.sha256()
    received = 0
    last = time.monotonic()
    with opener.open(request, timeout=35) as response, part.open("xb") as dest:
        if (response.status != 200 or response.headers.get("Content-Length") != str(size)
                or response.headers.get("X-Checksum-SHA256") != checksum):
            fail("invalid_response", "下载响应与导出文件信息不符。")
        while True:
            block = response.read(CHUNK)
            if not block:
                break
            received += len(block)
            if received > size:
                fail("invalid_size", "下载内容超出声明的大小。")
            dest.write(block)
            digest.update(block)
            if time.monotonic() - last >= 1:
                progress(received)
                last = time.monotonic()
        if received < size:
            raise http.client.IncompleteRead(b"")
        progress(received)
        if digest.hexdigest() != checksum:
            fail("checksum_mismatch", "SHA-256 校验失败。")
        dest.flush()
        os.fsync(dest.fileno())


def download_attempts(grant, part, size, checksum, update):
    for attempt in range(len(RETRIES) + 1):
        update(status="downloading", bytes=0, attempt=attempt + 1)
        pause = RETRIES[min(attempt, len(RETRIES) - 1)]
        try:
            transfer(grant, part, size, checksum, lambda n: update(bytes=n))
            return
        except urllib.error.HTTPError as error:
            with error:
                if error.code in (401, 410):
                    fail("grant_expired", "凭据或文件已到期，请重新查询同一任务。")
                if error.code == 403:
                    fail("permission_denied", "当前账号或连接的下载权限不足。")
                if error.code == 404:
                    fail("not_found", "文件不存在或已过期。")
                if error.code not in (408, 429, 500, 502, 503, 504):
                    fail("http_error", "下载服务无法处理此请求。")
                retry_after = error.headers.get("Retry-After", "")
                if retry_after.isdigit():
                    pause = min(30, max(pause, int(retry_after)))
                code = "busy" if error.code == 429 else "network_error"
        except (urllib.error.URLError, socket.timeout, ConnectionError, http.client.HTTPException) as error:
            if isinstance(getattr(error, "reason", None), ssl.SSLCertVerificationError):
                fail("tls_error", "无法验证下载服务的 HTTPS 证书。")
            code = "network_error"
        if attempt == len(RETRIES):
            fail(code, "下载重试次数已用完，可凭同一任务编号重试。")
        part.unlink(missing_ok=True)
        time.sleep(pause)


def healthy_ready_state(folder, jid):
    state_file = folder / ".xyquant-state.json"
    if not regular(state_file) or state_file.stat().st_size > 4096:
        return None
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
    if not isinstance(state, dict) or state.get("status") != "ready" or state.get("job_id") != jid:
        return None
    total, checksum = state.get("total"), state.get("sha256")
    if type(total) is not int or not 0 < total <= 1024 ** 3 or not isinstance(checksum, str) or not HASH.fullmatch(checksum):
        return None
    try:
        target = state_target(folder, state)
    except DownloadError:
        return None
    if not matches(target, total, checksum):
        return None
    return state


def _cache_reuse_summary(
    decision,
    *,
    reused,
    verified_sha256,
    job_id=None,
    filename=None,
    checksum=None,
    miss_reason=None,
    authorization_required=False,
    warnings=(),
):
    resource = f"job:{job_id}:{filename}" if (job_id and filename) else (f"job:{job_id}" if job_id else "factor_export")
    hits = []
    misses = []
    if decision == "hit":
        hits.append({
            "cache_kind": "factor_export",
            "resource": resource,
            "fingerprint": checksum,
            "data_version": None,
            "scope_verified": True,
            "reused": bool(reused),
        })
    elif decision in ("miss", "rejected"):
        misses.append({
            "cache_kind": "factor_export",
            "resource": resource,
            "reason": miss_reason or ("checksum_mismatch" if decision == "rejected" else "not_found"),
            "authorization_required": bool(authorization_required),
        })
    return {
        "schema_version": "xyquant-rc15-cache-v1",
        "decision": decision,
        "reused": bool(reused),
        "verified_sha256": bool(verified_sha256),
        "hits": hits,
        "misses": misses,
        "warnings": list(warnings),
    }


def _save_with_cache(project, job):
    jid, name, size, checksum, grant = checked_job(job)
    folder = job_folder(project, jid, True)
    dest, part = folder / name, folder / ".xyquant.partial"
    state = dict(job_id=jid, status="queued", total=size, bytes=0)

    def update(**changes):
        state.update(changes)
        if state.get("status") != "ready" and healthy_ready_state(folder, jid) is not None:
            return
        store(folder, state)

    def record_failure(code):
        try:
            update(status="failed", code=code)
        except (DownloadError, OSError):
            pass

    with file_lock(folder / ".xyquant.lock", deadline=time.time() + 30):
        entered_download = False
        try:
            existing_ready = healthy_ready_state(folder, jid)
            if existing_ready is not None:
                if (existing_ready["filename"] == name
                        and existing_ready["total"] == size
                        and existing_ready["sha256"] == checksum):
                    cache_info = _cache_reuse_summary(
                        "hit",
                        reused=True,
                        verified_sha256=True,
                        job_id=jid,
                        filename=name,
                        checksum=checksum,
                        warnings=("authorization_unverified_offline: 本地健康缓存核验命中，零网络请求复用",),
                    )
                    if existing_ready.get("bytes") != size:
                        update(status="ready", bytes=size, filename=name, sha256=checksum)
                        return dict(state, path=str(dest)), cache_info
                    return dict(existing_ready, path=str(dest)), cache_info
                if existing_ready["filename"] == name:
                    fail("file_conflict", "目标文件存在且内容不同。")
                fail("file_conflict", "该任务已有其他已就绪文件，与当前请求冲突。")
            if regular(dest):
                if not matches(dest, size, checksum):
                    fail("file_conflict", "目标文件存在且内容不同。")
                update(status="ready", bytes=size, filename=name, sha256=checksum)
                cache_info = _cache_reuse_summary(
                    "hit",
                    reused=True,
                    verified_sha256=True,
                    job_id=jid,
                    filename=name,
                    checksum=checksum,
                    warnings=("authorization_unverified_offline: 本地完整文件经 SHA-256 核验复用，零网络请求",),
                )
                return dict(state, path=str(dest)), cache_info
            entered_download = True
            update(status="queued")
            with file_lock(folder.parent / ".xyquant-queue.lock", deadline=grant["expires_at"]):
                if regular(part):
                    part.unlink()
                if shutil.disk_usage(folder).free < size:
                    fail("disk_full", "目标磁盘空间不足。")
                cached = legacy_ready(project, jid)
                reused = (cached is not None and cached["filename"] == name
                          and cached["total"] == size and cached["sha256"] == checksum)
                if reused:
                    with Path(cached["path"]).open("rb") as src, part.open("xb") as dst:
                        shutil.copyfileobj(src, dst, CHUNK)
                    if not matches(part, size, checksum):
                        fail("file_changed", "旧版缓存文件在复制时发生变化。")
                else:
                    download_attempts(grant, part, size, checksum, update)
                update(status="verifying", bytes=size)
                # Publish atomically without overwriting a file created concurrently.
                try:
                    if os.name == "nt":
                        os.rename(part, dest)
                    else:
                        os.link(part, dest)
                except FileExistsError:
                    if not matches(dest, size, checksum):
                        fail("file_conflict", "目标文件已被其他程序创建。")
            update(status="ready", bytes=size, filename=name, sha256=checksum)
            cache_info = _cache_reuse_summary(
                "hit" if reused else "miss",
                reused=reused,
                verified_sha256=True,
                job_id=jid,
                filename=name,
                checksum=checksum,
                miss_reason=None if reused else "not_found",
            )
            return dict(state, path=str(dest)), cache_info
        except DownloadError as error:
            if entered_download:
                record_failure(error.code)
            raise
        except OSError as error:
            code = "disk_full" if error.errno == errno.ENOSPC else "local_io"
            if entered_download:
                record_failure(code)
            fail(code, "无法写入项目下载目录。")
        finally:
            if entered_download and regular(part):
                part.unlink(missing_ok=True)


def save(project, job):
    result, _ = _save_with_cache(project, job)
    return result


def _build_execution_status(action, result, *, exit_code, cache_reuse=None):
    if action == "save":
        return adapt_download_result(result, exit_code=exit_code, cache_reuse=cache_reuse)
    raw_status = result.get("status")
    raw_code = result.get("code") if isinstance(result.get("code"), str) else None
    raw_msg = result.get("message") if isinstance(result.get("message"), str) else None
    if raw_status == "ready":
        return evaluate_execution_status(
            entry="factor-download",
            operation="status",
            exit_code=exit_code,
            status=STATUS_SUCCESS,
            legacy_status="ready",
            authorization_state="unknown",
            cache_reuse=cache_reuse,
            warnings=("authorization_unverified_offline: 离线状态检查仅核验本地缓存完整性，不确认在线授权",),
        )
    if raw_status == "interrupted":
        return evaluate_execution_status(
            entry="factor-download",
            operation="status",
            exit_code=exit_code,
            status=STATUS_RETRYABLE_ERROR,
            legacy_status="interrupted",
            reason_code="interrupted",
            message="下载任务已中断，可使用同一任务编号重试",
            cache_reuse=cache_reuse,
        )
    st, rc = classify_error(code=raw_code, message=raw_msg)
    if raw_status in ("queued", "downloading", "verifying"):
        st, rc = STATUS_RETRYABLE_ERROR, str(raw_status)
    return evaluate_execution_status(
        entry="factor-download",
        operation="status",
        exit_code=exit_code,
        status=st,
        legacy_status=str(raw_status) if raw_status is not None else None,
        reason_code=rc,
        message=raw_msg,
        cache_reuse=cache_reuse,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("save").add_argument("--project", required=True)
    inspect = actions.add_parser("status")
    inspect.add_argument("--project", required=True)
    inspect.add_argument("--job", required=True)
    args = parser.parse_args()
    cache_reuse = None
    job_id_hint = getattr(args, "job", None)
    filename_hint = None
    try:
        if args.action == "save":
            raw = sys.stdin.buffer.read(262145)
            if len(raw) > 262144:
                fail("invalid_manifest", "任务描述过大。")
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                if isinstance(parsed.get("id"), str) and JOB.fullmatch(parsed["id"]):
                    job_id_hint = parsed["id"]
                if isinstance(parsed.get("filename"), str):
                    filename_hint = parsed["filename"]
            result, cache_reuse = _save_with_cache(args.project, parsed)
        else:
            result = status(args.project, args.job)
            if result.get("status") == "ready":
                cache_reuse = _cache_reuse_summary(
                    "hit",
                    reused=False,
                    verified_sha256=True,
                    job_id=result.get("job_id"),
                    filename=result.get("filename"),
                    checksum=result.get("sha256"),
                    warnings=("cache_available_not_yet_consumed: status 仅核验本地缓存可用，未执行实际复用",),
                )
            elif result.get("status") in ("interrupted", "queued", "downloading", "verifying"):
                cache_reuse = _cache_reuse_summary(
                    "miss",
                    reused=False,
                    verified_sha256=False,
                    job_id=result.get("job_id") or job_id_hint,
                    filename=result.get("filename"),
                    miss_reason="other",
                )
    except DownloadError as error:
        result = dict(status="failed", code=error.code, message=str(error))
        if error.code in ("file_conflict", "file_changed", "checksum_mismatch"):
            cache_reuse = _cache_reuse_summary(
                "rejected",
                reused=False,
                verified_sha256=True,
                job_id=job_id_hint,
                filename=filename_hint,
                miss_reason="checksum_mismatch",
            )
        elif error.code == "not_found":
            cache_reuse = _cache_reuse_summary(
                "miss",
                reused=False,
                verified_sha256=False,
                job_id=job_id_hint,
                filename=filename_hint,
                miss_reason="not_found",
            )
        elif error.code in ("grant_expired", "permission_denied", "download_unavailable"):
            cache_reuse = _cache_reuse_summary(
                "miss",
                reused=False,
                verified_sha256=False,
                job_id=job_id_hint,
                filename=filename_hint,
                miss_reason="expired" if error.code == "grant_expired" else "other",
                authorization_required=True,
            )
    except (ValueError, OSError, KeyError, TypeError, OverflowError):
        result = dict(status="failed", code="invalid_input", message="请检查任务信息和项目目录。")
    exit_code = int(result.get("status") == "failed")
    exec_status = _build_execution_status(args.action, result, exit_code=exit_code, cache_reuse=cache_reuse)
    output = attach_execution_status(result, exec_status)
    print(json.dumps(output, ensure_ascii=True))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
