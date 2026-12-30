"""Receive only the versioned ESG data files, never code or client materials."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

PLUGIN = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(PLUGIN), str(PLUGIN / 'shared')]
from mcp_receive import receive_job, MAX_JOB_BYTES
from xyquant_data import data_path, check_kind
from xyquant_download import file_lock, ORIGIN

NAME = 'esg-research.zip'
PARTS = ('inputs', 'esg')
LIMIT = 100 * 1024**2
FILES = frozenset({
    'assets/client-intake.json', 'assets/manager-aliases.json', 'assets/policy-clauses.json',
    'assets/research-data/fund_esg.sqlite.gz', 'assets/research-data/manifest.json',
    'references/huaan-topics.json', 'references/peer-practices.json',
    'references/peer-source-passages.json', 'references/regulatory-baseline.json',
    'references/user-approved-guides.json',
})


def validate(job):
    if (not isinstance(job, dict) or job.get('id') != 'esg-input' or job.get('status') != 'ready'
            or job.get('dataset') != 'esg_research' or job.get('schema_version') != 1
            or job.get('transport') != 'zip' or not isinstance(job.get('files'), list)
            or len(job['files']) != 1):
        raise ValueError('需要 query_esg_data 的 bundle 响应。')
    item, = job['files']
    version = job.get('version')
    if (not isinstance(version, str) or not re.fullmatch('[0-9a-f]{64}', version)
            or not isinstance(item, dict) or item.get('name') != NAME or item.get('sha256') != version
            or type(item.get('bytes')) is not int or not 0 < item['bytes'] <= LIMIT):
        raise ValueError('研究包版本、名称或大小无效。')
    url = ORIGIN + '/factors/api/esg-inputs/' + version + '/' + NAME
    grant = item.get('download')
    if (not isinstance(grant, dict) or grant.get('url') != url
            or not isinstance(grant.get('ticket'), str)
            or not re.fullmatch('[A-Za-z0-9_.-]{1,4096}', grant['ticket'])
            or type(grant.get('expires_at')) not in (int, float)
            or not time.time() < grant['expires_at'] <= time.time() + 1800):
        raise ValueError('请重新取得限时下载凭据。')
    return item


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('研究资料下载不接受重定向。')


def download(item):
    grant = item['download']
    req = urllib.request.Request(grant['url'], headers={'Authorization': 'XYQuant-Data ' + grant['ticket']})
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=75) as stream:
        return stream.read(item['bytes'] + 1)


def contents(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if (len(archive.filelist) != len(FILES) or set(archive.namelist()) != FILES
                or sum(f.file_size for f in archive.filelist) > LIMIT):
            raise ValueError('研究包文件集合无效。')
        files = {k: archive.read(k) for k in FILES}
    for name, data in files.items():
        if name.endswith('.json'):
            json.loads(data)
    manifest = json.loads(files['assets/research-data/manifest.json'])
    if hashlib.sha256(files['assets/research-data/fund_esg.sqlite.gz']).hexdigest() != manifest['compressed_sha256']:
        raise ValueError('数据库校验失败。')
    return files


def atomic(path, data):
    check_kind(path, directory=False)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
    try:
        temp.write_bytes(data)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def save(project, job):
    item = validate(job)
    version = item['sha256']
    base = data_path(project, PARTS, create=True)
    parts = PARTS + (version,)
    with file_lock(base / '.lock'):
        folder = data_path(project, parts, create=True)
        path = folder / NAME
        raw = b''
        if check_kind(path, directory=False) and path.stat().st_size == item['bytes']:
            raw = path.read_bytes()
        reused = hashlib.sha256(raw).hexdigest() == version and len(raw) == item['bytes']
        if not reused:
            raw = download(item)
        if len(raw) != item['bytes'] or hashlib.sha256(raw).hexdigest() != version:
            raise ValueError('研究包完整性校验失败。')
        files = contents(raw)
        if not reused:
            atomic(path, raw)
        for name, data in files.items():
            dest = data_path(project, parts, folder / name, directory=False, create=True)
            if not dest.exists() or dest.stat().st_size != len(data) or dest.read_bytes() != data:
                atomic(dest, data)
        atomic(base / 'current', version.encode('ascii'))
    return dict(status='ready', path=str(folder), version=version, reused=reused)


def accept(project, raw):
    if len(raw) > MAX_JOB_BYTES:
        raise ValueError('研究包响应过大。')
    return save(project, json.loads(raw))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('save', 'receive'))
    parser.add_argument('--project', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == 'receive':
            result = receive_job('esg-input', 120, lambda raw: accept(args.project, raw))
        else:
            result = accept(args.project, sys.stdin.buffer.read(MAX_JOB_BYTES + 1))
    except Exception:
        print('ESG 研究资料下载或校验失败，请核对项目目录并重新获取授权版本。', file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result.get('status') == 'ready' else 2


if __name__ == '__main__':
    raise SystemExit(main())
