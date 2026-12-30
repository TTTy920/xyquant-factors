"""Bounded GETs for the two manifest-backed XYQuant data bundles.

Caller holds a lock spanning the checkpoint namespace through publication.
The authenticated host supplies a new ready job on each invocation.
"""
import hashlib
import http.client
import json
import math
import os
import re
import ssl
import tempfile
import time
import urllib.error
import urllib.request

from xyquant_data import check_kind

MIB = 1024 ** 2
RENEW = "请由已授权宿主用原工具仅传 job_id 重查凭据，经非回显标准输入或原接收命令重试。任务已过期时重新申请同版本。"


class BundleError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def validate(job, origin):
    if not isinstance(job, dict):
        raise BundleError("invalid_grant", "请提供已授权的就绪任务")
    grant = job.get("download")
    jid = job.get("id")
    if (not isinstance(jid, str) or not re.fullmatch("[a-f0-9]{32}", jid)
            or not isinstance(grant, dict)
            or grant.get("url") != origin + "/factors/api/attribution-data/" + jid
            or not isinstance(grant.get("ticket"), str)
            or not re.fullmatch("[A-Za-z0-9_-]{30,128}", grant["ticket"])
            or type(grant.get("expires_at")) not in (float, int)
            or not 0 < grant["expires_at"] < math.inf):
        raise BundleError("invalid_grant", "请通过同一数据任务取得有效下载凭据")
    if grant["expires_at"] <= time.time():
        raise BundleError("grant_expired", RENEW)
    return grant


def digest_file(path, count):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while count:
            block = stream.read(min(MIB, count))
            if not block:
                break
            digest.update(block)
            count -= len(block)
    return digest


def restore(part, marker, key, size):
    # Never reopen a completed object as authorized merely because a file exists.
    for path in (part, marker):
        if check_kind(path, directory=False) and path.stat().st_nlink != 1:
            raise BundleError("unsafe_path", "断点文件含硬链接")
    if part.exists() and marker.exists() and marker.stat().st_size <= 1024:
        try:
            state = json.loads(marker.read_bytes())
            offset = state["offset"]
            if (state["key"] == key and type(offset) is int and 0 < offset < size
                    and part.stat().st_size >= offset):
                digest = digest_file(part, offset)
                if digest.hexdigest() == state["digest"]:
                    if part.stat().st_size != offset:
                        with part.open("r+b") as stream:
                            stream.truncate(offset)
                    return offset, digest
        except (ValueError, KeyError, TypeError, RecursionError):
            pass
    marker.unlink(missing_ok=True)
    part.unlink(missing_ok=True)
    return 0, hashlib.sha256()


def checkpoint(marker, key, offset, digest):
    stream = tempfile.NamedTemporaryFile(dir=marker.parent, delete=False)
    try:
        with stream:
            stream.write(json.dumps(dict(key=key, offset=offset, digest=digest.hexdigest())).encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(stream.name, marker)
    finally:
        try:
            os.unlink(stream.name)
        except FileNotFoundError:
            pass


def header(response, name):
    headers = response.headers or {}
    if hasattr(headers, "get_all") and len(headers.get_all(name, [])) > 1:
        raise BundleError("invalid_response", "下载响应头重复")
    return headers.get(name)


def consume(response, part, marker, offset, end, total, checksum, digest, full):
    status = response.status
    length = header(response, "Content-Length")
    bounds = header(response, "Content-Range")
    tag = header(response, "ETag")
    advertised = header(response, "X-Checksum-SHA256")
    expected = '"' + checksum + '"'
    if (header(response, "Content-Encoding") not in (None, "identity")
            or advertised not in (None, checksum) or tag not in (None, expected)
            or (header(response, "Transfer-Encoding") and (length is not None or status == 206))):
        raise BundleError("invalid_response", "下载对象或编码与授权清单不符")
    if status == 206 and not full:
        if (bounds != f"bytes {offset}-{end}/{total}" or length != str(end - offset + 1)
                or tag != expected or advertised != checksum):
            raise BundleError("invalid_response", "分段响应与授权清单不符")
        digest = digest.copy()
    elif status == 200 and bounds is None and length in (None, str(total)):
        # A legacy server or If-Range miss always starts a distinct full body.
        marker.unlink(missing_ok=True)
        offset, end, digest = 0, total - 1, hashlib.sha256()
    else:
        raise BundleError("invalid_response", "下载响应状态或长度无效")

    if not offset:
        part.unlink(missing_ok=True)
    with part.open("r+b" if offset else "xb") as stream:
        stream.seek(offset)
        stream.truncate()
        while offset <= end:
            block = response.read(min(MIB, end + 1 - offset))
            if not block:
                raise http.client.IncompleteRead(b"")
            if len(block) > end + 1 - offset:
                raise BundleError("invalid_size", "数据下载超过声明大小")
            stream.write(block)
            digest.update(block)
            offset += len(block)
        if response.read(1):
            raise BundleError("invalid_size", "数据下载超过声明大小")
        stream.flush()
        os.fsync(stream.fileno())
    return offset, digest


def checkpoint_key(job, kind):
    # Legacy public jobs can omit version and manifest. The complete ZIP
    # digest is then the content version. Bind every supplied identifier too.
    identity = [kind, job.get("tool"), job.get("data_version"), job.get("version"),
                job.get("manifest_sha256"), job.get("object_id"), job.get("dataset"),
                job.get("datasets"), job.get("dataset_ids"), job.get("snapshot_id"),
                job.get("server_contract"), job.get("bundle_group"), job["bytes"], job["sha256"]]
    if kind.startswith("flat-"):
        identity.append(job["rows"]["files"])
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def stage_folder(cache, key):
    """Isolate a different-key attempt so an existing valid checkpoint survives failure."""
    marker, part = cache / ".xyquant-bundle.json", cache / ".xyquant-bundle.part"
    alt = cache / (".r" + key[:16])
    if check_kind(marker, directory=False) and check_kind(part, directory=False):
        if marker.stat().st_size <= 1024 and marker.stat().st_nlink == part.stat().st_nlink == 1:
            try:
                old = json.loads(marker.read_bytes())["key"]
            except (ValueError, TypeError, KeyError, RecursionError):
                old = None
            if isinstance(old, str) and re.fullmatch("[a-f0-9]{64}", old) and old != key:
                check_kind(alt, directory=True)
                alt.mkdir(mode=0o700, exist_ok=True)
                check_kind(alt, directory=True)
                return alt, old
    if check_kind(alt, directory=True) and check_kind(alt / ".xyquant-bundle.json", directory=False):
        return alt, None
    return cache, None


def cleanup_stage(active, cache):
    """Remove an empty alternate stage directory after completion or failure."""
    if active != cache:
        try:
            active.rmdir()
        except OSError:
            pass


def drop_superseded(cache, old_key):
    """Drop the superseded primary checkpoint only if it still belongs to old_key."""
    if not old_key:
        return
    marker, part = cache / ".xyquant-bundle.json", cache / ".xyquant-bundle.part"
    if check_kind(marker, directory=False) and marker.stat().st_size <= 1024:
        try:
            current = json.loads(marker.read_bytes()).get("key")
        except (ValueError, TypeError, KeyError, RecursionError):
            return
        if current == old_key:
            marker.unlink(missing_ok=True)
            part.unlink(missing_ok=True)


def fetch(job, origin, redirect, folder, kind):
    """Return a verified staging path. Caller publishes exclusively and cleans up."""
    grant = validate(job, origin)
    size, checksum = job["bytes"], job["sha256"]
    if (type(size) is not int or not 0 < size <= 1024 ** 3
            or not isinstance(checksum, str) or not re.fullmatch("[a-f0-9]{64}", checksum)):
        raise BundleError("invalid_manifest", "数据包信息无效")
    key = checkpoint_key(job, kind)
    try:
        chunk = int(os.environ.get("XYQUANT_RANGE_MIB", "16"))
        if not 1 <= chunk <= 256:
            raise ValueError
    except ValueError:
        raise BundleError("invalid_chunk", "XYQUANT_RANGE_MIB 须为 1 到 256 的整数") from None
    part = folder / ".xyquant-bundle.part"
    marker = folder / ".xyquant-bundle.json"
    offset, digest = restore(part, marker, key, size)
    try:
        return _receive(grant, redirect, part, marker, key, size, checksum, chunk, offset, digest)
    except Exception:
        # No glob cleanup: revalidate this locked object's committed prefix
        # and drop only its own uncommitted tail before returning control.
        restore(part, marker, key, size)
        raise


def _receive(grant, redirect, part, marker, key, size, checksum, chunk, offset, digest):
    opener = urllib.request.build_opener(redirect)
    full = False
    failures = 0
    while offset < size:
        if grant["expires_at"] <= time.time():
            raise BundleError("grant_expired", RENEW)
        end = min(size, offset + chunk * MIB) - 1
        request = urllib.request.Request(grant["url"], headers={"Accept-Encoding": "identity"})
        request.add_unredirected_header("Authorization", "XYQuant-Data " + grant["ticket"])
        if not full:
            request.add_header("Range", f"bytes={offset}-{end}")
            request.add_header("If-Range", '"' + checksum + '"')
        delay = 2 ** failures
        try:
            with opener.open(request, timeout=60) as response:
                if response.status == 200:
                    # A failed full read must also retry from zero.
                    offset, digest, full = 0, hashlib.sha256(), True
                offset, digest = consume(response, part, marker, offset, end, size, checksum, digest, full)
        except urllib.error.HTTPError as error:
            with error:
                if error.code == 403:
                    raise BundleError("permission_denied", "下载权限不足或已撤销，停止下载。") from None
                if error.code in (401, 410):
                    raise BundleError("grant_expired", RENEW) from None
                if error.code == 416 and not full and header(error, "Content-Range") == f"bytes */{size}":
                    offset, digest, full = 0, hashlib.sha256(), True
                    continue
                if error.code not in (408, 429, 500, 502, 503, 504):
                    raise BundleError("http_error", "下载请求被拒绝，请检查任务状态。") from None
                retry = header(error, "Retry-After") or ""
                if re.fullmatch("[0-9]{1,8}", retry):
                    delay = min(30, max(delay, int(retry)))
        except (urllib.error.URLError, ConnectionError, TimeoutError, http.client.HTTPException, ssl.SSLError) as error:
            if isinstance(getattr(error, "reason", error), ssl.SSLCertVerificationError):
                raise BundleError("tls_error", "无法验证下载服务证书") from None
        else:
            if offset < size:
                checkpoint(marker, key, offset, digest)
            continue
        if failures >= 3:
            raise BundleError("network_error", "网络重试已用尽，请保留任务编号和项目目录后重试。")
        failures += 1
        time.sleep(delay)
    marker.unlink(missing_ok=True)
    if (part.stat().st_size != size or digest.hexdigest() != checksum
            or digest_file(part, size).hexdigest() != checksum):
        part.unlink(missing_ok=True)
        raise BundleError("checksum_mismatch", "数据下载未通过完整性校验")
    return part
