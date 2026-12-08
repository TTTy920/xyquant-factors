"""Download one authorized publication and install it once for all four Skills."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import stat
import sys
import tempfile
import time
import zipfile

PLUGIN = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(PLUGIN), str(PLUGIN/'shared'), str(PLUGIN/'skills/portfolio-attribution/scripts')]
from xyquant_data import data_path, check_kind
from xyquant_download import DownloadError, file_lock
from download_original import transfer
from mcp_receive import MAX_JOB_BYTES, receive_job

CONTRACT = 'xyquant-futures-data-v1'
PARTS = ('inputs', 'futures')
MAX_BYTES = 128*1024**2
HASH = re.compile(r'[a-f0-9]{64}')
VERSION = re.compile(r'futures-[a-f0-9]{32}')


def require(condition):
    if not condition:raise ValueError('期货数据无效、损坏或已过期，请重新取数')


def valid_time(value):
    return type(value) in (int, float) and math.isfinite(value) and value > time.time()


def manifest(raw, expected, version):
    require(hashlib.sha256(raw).hexdigest() == expected)
    value = json.loads(raw)
    require(isinstance(value, dict) and value.get('schema_version') == 1 and value.get('origin') == 'xyquant_server'
            and value.get('dataset') == 'futures' and value.get('server_contract') == CONTRACT
            and value.get('data_version') == version and VERSION.fullmatch(version)
            and valid_time(value.get('expires_at')))
    created = value.get('created_at')
    require(type(created) in (int, float) and math.isfinite(created)
            and 0 < value['expires_at']-created <= 3600)
    files = value.get('files')
    require(isinstance(files, dict) and 1 <= len(files) <= 1001 and 'manifest.json' in files)
    for name, spec in files.items():
        require(isinstance(name, str))
        path = PurePosixPath(name)
        require(not path.is_absolute() and '..' not in path.parts and '\\' not in name
                and not PureWindowsPath(name).drive and ':' not in name and '\x00' not in name
                and path.as_posix() == name and name != 'futures-data.json'
                and path.suffix in {'.csv', '.xlsx', '.json'} and isinstance(spec, dict)
                and type(spec.get('bytes')) is int and 0 < spec['bytes'] <= MAX_BYTES
                and isinstance(spec.get('sha256'), str) and HASH.fullmatch(spec['sha256']))
    require(sum(x['bytes'] for x in files.values()) <= MAX_BYTES)
    return value


def check(project, *, version=None):
    folder = data_path(project, PARTS)
    current = data_path(project, (*PARTS, 'current'))
    if not current.is_dir():return {'status': 'missing'}
    receipt = data_path(project, (*PARTS, 'current'), current/'.xyquant-source.json', directory=False)
    record = json.loads(receipt.read_bytes())
    if version is not None and record.get('data_version') != version:
        return {'status': 'version_changed'}
    path = data_path(project, (*PARTS, 'current'), current/'futures-data.json', directory=False)
    value = manifest(path.read_bytes(), record['manifest_sha256'], record['data_version'])
    for name, spec in value['files'].items():
        path = data_path(project, (*PARTS, 'current'), current/name, directory=False)
        require(path.is_file() and path.stat().st_size == spec['bytes']
                and hashlib.sha256(path.read_bytes()).hexdigest() == spec['sha256'])
    publication = json.loads((current/'manifest.json').read_bytes())
    require(publication.get('status') == 'complete' and publication.get('snapshot') == value.get('snapshot'))
    for name, sha in publication['files'].items():
        require(name in value['files'] and value['files'][name]['sha256'] == sha)
    return {'status': 'ready', 'data_root': str(current), 'data_version': value['data_version'],
            'snapshot': value['snapshot'], 'data_date': publication.get('strategy_end'), 'expires_at': value['expires_at']}


def save(project, job):
    require(isinstance(job, dict) and job.get('status') == 'ready' and job.get('tool') == 'query_futures_data'
            and job.get('datasets') == ['futures'] and job.get('server_contract') == CONTRACT
            and isinstance(job.get('data_version'), str) and VERSION.fullmatch(job['data_version'])
            and type(job.get('bytes')) is int and 0 < job['bytes'] <= MAX_BYTES
            and valid_time(job.get('expires_at')))
    for key in ('sha256', 'manifest_sha256'):
        require(isinstance(job.get(key), str) and HASH.fullmatch(job[key]))
    parent = data_path(project, PARTS, create=True)
    with file_lock(parent/'.xyquant-install.lock', deadline=time.time()+30):
        try:existing = check(project, version=job['data_version'])
        except (OSError, ValueError, KeyError, TypeError):existing = {'status': 'invalid'}
        if existing['status'] == 'ready':return existing
        current = data_path(project, (*PARTS, 'current'))
        previous = data_path(project, (*PARTS, '.previous'))
        with tempfile.TemporaryDirectory(prefix='.download-', dir=parent) as tmp:
            temp = Path(tmp);archive_path = temp/'futures.zip';transfer(job, archive_path)
            stage = temp/'data';stage.mkdir()
            with zipfile.ZipFile(archive_path) as archive:
                info = archive.getinfo('futures-data.json')
                require(info.file_size <= MAX_JOB_BYTES)
                raw = archive.read(info);value = manifest(raw, job['manifest_sha256'], job['data_version'])
                require(value['expires_at'] == job['expires_at'])
                names = {'futures-data.json', *value['files']}
                entries = archive.infolist()
                require(len(entries) == len(names) and set(archive.namelist()) == names
                        and not any(stat.S_IFMT(i.external_attr >> 16) == stat.S_IFLNK for i in entries)
                        and sum(i.file_size for i in entries) <= MAX_BYTES)
                for name in sorted(names):
                    content = archive.read(name)
                    if name != 'futures-data.json':
                        spec = value['files'][name]
                        require(len(content) == spec['bytes'] and hashlib.sha256(content).hexdigest() == spec['sha256'])
                    target = stage/name;target.parent.mkdir(parents=True, exist_ok=True);target.write_bytes(content)
            publication = json.loads((stage/'manifest.json').read_bytes())
            require(publication.get('status') == 'complete' and publication.get('snapshot') == value['snapshot'])
            require(set(publication['files']) == set(value['files'])-{'manifest.json'})
            require(all(value['files'][name]['sha256'] == sha for name, sha in publication['files'].items()))
            (stage/'.xyquant-source.json').write_text(json.dumps({'data_version': value['data_version'],
                 'manifest_sha256': job['manifest_sha256']}, ensure_ascii=False), encoding='utf-8')
            if previous.exists():shutil.rmtree(previous)
            had_current = current.exists()
            if had_current:os.replace(current, previous)
            try:os.replace(stage, current)
            except BaseException:
                if had_current:os.replace(previous, current)
                raise
            if previous.exists():shutil.rmtree(previous)
        return check(project, version=job['data_version'])


def accept(project, job_id, raw):
    try:
        require(0 < len(raw) <= MAX_JOB_BYTES)
        job = json.loads(raw);require(isinstance(job, dict) and job.get('id') == job_id)
        return save(project, job)
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, DownloadError):
        return {'status': 'failed', 'message': '期货数据下载或校验失败，请重新查询任务及下载凭据'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('status', 'save', 'receive'))
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--job')
    parser.add_argument('--data-version')
    parser.add_argument('--wait-seconds', type=int, default=120, choices=range(15,241), metavar='15..240')
    args = parser.parse_args()
    if not args.project.is_absolute() or not args.project.is_dir():parser.error('existing absolute project required')
    if args.action == 'status':
        try:result = check(args.project, version=args.data_version)
        except (OSError, ValueError, KeyError, TypeError):result = {'status': 'invalid_or_expired'}
    else:
        if not re.fullmatch(r'[a-f0-9]{32}', args.job or ''):parser.error('valid job ID required')
        result = (accept(args.project, args.job, sys.stdin.buffer.read(MAX_JOB_BYTES+1)) if args.action == 'save'
                  else receive_job(args.job, args.wait_seconds, lambda raw: accept(args.project, args.job, raw)))
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result['status'] == 'ready' else 2


if __name__ == '__main__':raise SystemExit(main())
