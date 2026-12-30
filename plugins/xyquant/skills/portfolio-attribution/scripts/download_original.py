"""Download and reuse the checked original-data snapshot; calculate nothing."""
import argparse
from contextlib import contextmanager
import errno
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import tempfile
import threading
import time
import zipfile
import urllib.request

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
_PLUGIN_ROOT = str(Path(__file__).resolve().parents[3])
_ADDED_PATHS = []
for _entry in (_PLUGIN_ROOT, _SCRIPT_DIR):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)
        _ADDED_PATHS.append(_entry)
try:
    import xyquant_resume as resume
    from xyquant_data import DataPathError, ORIGINAL_CACHE, check_kind, data_path
    try:
        import rc15_bridge as _rc15_bridge
    except ImportError:
        _rc15_bridge = None
finally:
    for _entry in _ADDED_PATHS:
        if _entry in sys.path:
            sys.path.remove(_entry)

ORIGIN = 'https://47.103.215.251'
LOCK_TIMEOUT = 30.0
LOCK_POLL_INTERVAL = 0.05
_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS = {}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('数据地址发生重定向，请重新查询任务')


class OriginalDataError(ValueError):
    """Controlled user-facing error without local paths or credentials."""


def _thread_lock_for(path):
    key = os.path.normcase(os.path.abspath(str(path)))
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


@contextmanager
def file_lock(path, timeout=LOCK_TIMEOUT):
    path = Path(path)
    deadline = time.monotonic() + max(0.0, float(timeout))
    thread_lock = _thread_lock_for(path)
    remaining = max(0.0, deadline - time.monotonic())
    if not thread_lock.acquire(timeout=remaining):
        raise OriginalDataError('当前版本的原版数据正在下载，请稍后重试')
    try:
        check_kind(path, directory=False)
        fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        locked = False
        try:
            if os.name == 'nt':
                import msvcrt

                def _acquire():
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

                def _release():
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                def _acquire():
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

                def _release():
                    fcntl.flock(fd, fcntl.LOCK_UN)

            retryable = {errno.EACCES, errno.EAGAIN, errno.EDEADLK, getattr(errno, 'EWOULDBLOCK', errno.EAGAIN)}
            while True:
                try:
                    _acquire()
                    locked = True
                    break
                except OSError as error:
                    if error.errno not in retryable and getattr(error, 'winerror', None) not in (32, 33):
                        raise
                    if time.monotonic() >= deadline:
                        raise OriginalDataError('当前版本的原版数据正在下载，请稍后重试') from None
                    time.sleep(min(LOCK_POLL_INTERVAL, max(0.005, deadline - time.monotonic())))
            yield
        finally:
            if locked:
                try:
                    _release()
                except OSError:
                    pass
            os.close(fd)
    finally:
        thread_lock.release()


def _publish_file_exclusive(source, target):
    if os.name == 'nt':
        os.rename(source, target)
    else:
        os.link(source, target)


def digest(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def cache_folder(project, version, manifest_sha256, *, create=False):
    project = Path(project)
    if not project.is_absolute() or not project.is_dir():
        raise OriginalDataError('请指定已有本地项目的绝对路径')
    if not isinstance(version, str) or not re.fullmatch(r'original-[0-9]{8}-[a-f0-9]{12}', version):
        raise OriginalDataError('原版数据版本无效')
    if not isinstance(manifest_sha256, str) or not re.fullmatch(r'[a-f0-9]{64}', manifest_sha256):
        raise OriginalDataError('原版数据清单校验值无效')
    return data_path(project, (*ORIGINAL_CACHE, version), create=create)


def manifest_value(content, version, expected):
    if hashlib.sha256(content).hexdigest() != expected:
        raise OriginalDataError('原版数据清单校验失败')
    try:
        manifest = json.loads(content)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise OriginalDataError('原版数据清单格式无效') from None
    if (not isinstance(manifest, dict) or manifest.get('origin') != 'xyquant_server'
            or manifest.get('dataset') != 'original_attribution'
            or manifest.get('data_version') != version or manifest.get('catalog') != 'catalog.json'):
        raise OriginalDataError('原版数据来源或版本不一致')
    files = manifest.get('files', {})
    if not isinstance(files, dict) or not 1 <= len(files) <= 100 or 'catalog.json' not in files:
        raise OriginalDataError('原版数据文件清单无效')
    for name, spec in files.items():
        if not isinstance(name, str) or not isinstance(spec, dict):
            raise OriginalDataError('原版数据文件信息无效')
        path = PurePosixPath(name)
        if (path.is_absolute() or '..' in path.parts or '\\' in name or path.as_posix() != name
                or path.suffix not in {'.parquet', '.json', '.md'} or name == 'original-data.json'
                or type(spec.get('bytes')) is not int or spec['bytes'] < 0
                or not isinstance(spec.get('sha256'), str)
                or not re.fullmatch(r'[a-f0-9]{64}', spec['sha256'])):
            raise OriginalDataError('原版数据文件信息无效')
    if sum(spec['bytes'] for spec in files.values()) > 1024 ** 3:
        raise OriginalDataError('原版数据超过允许大小')
    return manifest


def _with_rc15_status(payload, *, version=None, manifest_sha256=None, exit_code=0, error_code=None, error_message=None):
    if _rc15_bridge is None:
        return dict(payload)
    return _rc15_bridge.attach_original_cache_status(
        payload,
        version=version,
        manifest_sha256=manifest_sha256,
        exit_code=exit_code,
        error_code=error_code,
        error_message=error_message,
    )


def check(project, version, manifest_sha256):
    folder = cache_folder(project, version, manifest_sha256)
    root = folder / 'data'
    if not check_kind(root, directory=True):
        return _with_rc15_status(
            {'status': 'missing', 'data_version': version},
            version=version,
            manifest_sha256=manifest_sha256,
            exit_code=0,
        )
    manifest_path = data_path(project, (*ORIGINAL_CACHE, version, 'data'), root / 'original-data.json', directory=False)
    if not check_kind(manifest_path, directory=False):
        raise OriginalDataError('本地原版数据校验失败：original-data.json')
    if manifest_path.stat().st_size > 1024 * 1024:
        raise OriginalDataError('原版数据清单过大')
    manifest = manifest_value(manifest_path.read_bytes(), version, manifest_sha256)
    expiry = manifest.get('expires_at')
    if type(expiry) not in (float, int) or not math.isfinite(expiry) or expiry <= time.time():
        return {'status': 'expired', 'data_version': version,
                'message': '数据包已过期，请重新查询服务器目录并下载当前版本'}
    for name, spec in manifest['files'].items():
        path = data_path(project, (*ORIGINAL_CACHE, version, 'data'), root / name, directory=False)
        if not path.is_file() or path.stat().st_size != spec['bytes'] or digest(path) != spec['sha256']:
            raise OriginalDataError('本地原版数据校验失败：' + name)
    return _with_rc15_status(
        {'status': 'ready', 'data_version': version, 'data_root': str(root),
         'manifest_sha256': manifest_sha256, 'expires_at': expiry},
        version=version,
        manifest_sha256=manifest_sha256,
        exit_code=0,
    )


def _verify_archive_manifest(archive_path, version, expected):
    try:
        with zipfile.ZipFile(archive_path) as archive:
            if archive.getinfo('original-data.json').file_size > 1024 * 1024:
                raise OriginalDataError('原版数据清单过大')
            manifest = manifest_value(archive.read('original-data.json'), version, expected)
            names = {'original-data.json', *manifest['files']}
            if (len(archive.infolist()) != len(names) or set(archive.namelist()) != names
                    or any((item.external_attr >> 16) & 0o170000 == 0o120000 for item in archive.infolist())
                    or sum(item.file_size for item in archive.infolist()) > 1024 ** 3):
                raise OriginalDataError('原版数据包文件集合无效')
    except (zipfile.BadZipFile, zipfile.LargeZipFile, KeyError):
        raise OriginalDataError('原版数据包文件集合无效') from None


def transfer(job, target):
    # Other downloaders authenticate their own manifest after the common ZIP transfer.
    kind = "original_attribution"
    if (job.get('tool') == 'query_ipo_data' and job.get('datasets') == ['ipo']
            and job.get('server_contract') == 'xyquant-ipo-data-v1'):
        kind = 'ipo'
    elif (job.get('tool') == 'query_market_observation' and job.get('datasets') == ['divergence_inputs']
          and job.get('server_contract') == 'xyquant-divergence-inputs-v1'):
        kind = 'divergence_inputs'
    elif (job.get('tool') in ('query_rankic_data','query_stock_data') and job.get('datasets') == ['flat_inputs']
          and job.get('server_contract') == 'xyquant-flat-data-v1'):
        kind = 'dataset_bundle'
    key = resume.checkpoint_key(job, kind)
    active, superseded = resume.stage_folder(target.parent, key)
    pending = None
    try:
        pending = resume.fetch(job, ORIGIN, NoRedirect, active, kind)
        if kind == 'original_attribution' and 'data_version' in job and 'manifest_sha256' in job:
            _verify_archive_manifest(pending, job['data_version'], job['manifest_sha256'])
        try:
            _publish_file_exclusive(pending, target)
        except FileExistsError:
            if (not check_kind(target, directory=False)
                    or target.stat().st_size != job['bytes']
                    or digest(target) != job['sha256']):
                raise OriginalDataError('已有数据包与本次任务不一致') from None
        resume.drop_superseded(target.parent, superseded)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)
        resume.cleanup_stage(active, target.parent)


def save(job, project):
    if (not isinstance(job, dict) or job.get('status') != 'ready' or job.get('tool') != 'query_stock_data'
            or job.get('datasets') != ['original_attribution'] or type(job.get('bytes')) is not int
            or not 0 < job['bytes'] <= 1024 ** 3
            or not isinstance(job.get('sha256'), str)
            or not re.fullmatch(r'[a-f0-9]{64}', job['sha256'])):
        raise OriginalDataError('请提供原版归因数据包的就绪任务')
    expiry = job.get('expires_at')
    if type(expiry) not in (int, float) or not math.isfinite(expiry) or expiry <= time.time():
        raise OriginalDataError('数据包已过期，请重新查询服务器目录并下载当前版本')
    resume.validate(job, ORIGIN)
    version, expected = job.get('data_version'), job.get('manifest_sha256')
    def checked_snapshot():
        cached = check(project, version, expected)
        if cached['status'] == 'expired' or (cached['status'] == 'ready' and cached['expires_at'] != expiry):
            raise OriginalDataError('数据包已过期或有效期不一致，请重新查询服务器目录')
        return cached

    result = checked_snapshot()
    if result['status'] == 'ready':
        return result
    folder = cache_folder(project, version, expected, create=True)
    with file_lock(folder / '.xyquant-original.lock', timeout=LOCK_TIMEOUT):
        result = checked_snapshot()
        if result['status'] == 'ready':
            return result
        archive_path = folder / 'attribution-data.zip'
        if check_kind(archive_path, directory=False):
            if archive_path.stat().st_size != job['bytes'] or digest(archive_path) != job['sha256']:
                raise OriginalDataError('已有数据包与本次任务不一致')
        else:
            transfer(job, archive_path)
        try:
            with zipfile.ZipFile(archive_path) as archive:
                if archive.getinfo('original-data.json').file_size > 1024 * 1024:
                    raise OriginalDataError('原版数据清单过大')
                manifest = manifest_value(archive.read('original-data.json'), version, expected)
                if manifest.get('expires_at') != expiry or expiry <= time.time():
                    raise OriginalDataError('数据包已过期或有效期不一致，请重新查询服务器目录')
                names = {'original-data.json', *manifest['files']}
                if (len(archive.infolist()) != len(names) or set(archive.namelist()) != names
                        or any((item.external_attr >> 16) & 0o170000 == 0o120000 for item in archive.infolist())
                        or sum(item.file_size for item in archive.infolist()) > 1024 ** 3):
                    raise OriginalDataError('原版数据包文件集合无效')
                with tempfile.TemporaryDirectory(dir=folder, prefix='.extract-') as tmp:
                    root = Path(tmp) / 'data'
                    root.mkdir()
                    for name in sorted(names):
                        path = root / name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        with archive.open(name) as source, path.open('wb') as dest:
                            shutil.copyfileobj(source, dest)
                    for name, spec in manifest['files'].items():
                        path = root / name
                        if path.stat().st_size != spec['bytes'] or digest(path) != spec['sha256']:
                            raise OriginalDataError('原版数据文件校验失败：' + name)
                    target_root = folder / 'data'
                    try:
                        root.rename(target_root)
                    except OSError as error:
                        is_conflict = (
                            isinstance(error, FileExistsError)
                            or error.errno in (errno.EEXIST, errno.ENOTEMPTY)
                            or (os.name == 'nt' and error.errno == errno.EACCES and check_kind(target_root, directory=True))
                        )
                        if is_conflict:
                            existing = checked_snapshot()
                            if existing['status'] == 'ready':
                                return existing
                            raise OriginalDataError('本地原版数据写入冲突，请重试') from None
                        raise
        except (zipfile.BadZipFile, zipfile.LargeZipFile, KeyError):
            raise OriginalDataError('原版数据包文件集合无效') from None
        return checked_snapshot()


def _safe_error_message(error):
    if isinstance(error, (OriginalDataError, DataPathError)):
        return str(error)
    if isinstance(error, json.JSONDecodeError):
        return '输入任务 JSON 格式无效'
    if isinstance(error, OSError):
        return '本地目录访问或写入失败，请检查项目目录权限与磁盘空间'
    return '原版数据下载或校验失败，请检查任务信息与项目目录'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    for command in ['status', 'save']:
        p = sub.add_parser(command)
        p.add_argument('--project', required=True)
        if command == 'status':
            p.add_argument('--data-version', required=True)
            p.add_argument('--manifest-sha256', required=True)
    args = parser.parse_args()
    try:
        if args.command == 'status':
            result = check(args.project, args.data_version, args.manifest_sha256)
        else:
            raw = sys.stdin.read(262145)
            if len(raw) > 262144:
                raise OriginalDataError('任务描述过大')
            result = save(json.loads(raw), args.project)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except resume.BundleError as error:
        err = _with_rc15_status(
            dict(status="error", code=error.code, message=str(error)),
            exit_code=2,
            error_code=error.code,
            error_message=str(error),
        )
        print(json.dumps(err, ensure_ascii=False), file=sys.stderr)
        return 2
    except Exception as error:
        safe_msg = _safe_error_message(error)
        err = _with_rc15_status(
            {'status': 'error', 'message': safe_msg},
            exit_code=2,
            error_message=safe_msg,
        )
        print(json.dumps(err, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8')
    sys.exit(main())
