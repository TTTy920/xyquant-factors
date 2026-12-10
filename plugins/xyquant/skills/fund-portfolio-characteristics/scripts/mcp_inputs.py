"""Obtain the original workbook/H5 pair through authorized XYQuant MCP grants."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

PLUGIN = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(PLUGIN), str(PLUGIN / 'shared')]
from xyquant_data import data_path
from xyquant_download import file_lock, regular, matches
from mcp_receive import receive_job, MAX_JOB_BYTES

DATASET = 'fund_portfolio_characteristics'
NAMES = {'workbook': '【兴证金工】定量选基展示数据底稿.xlsx', 'holdings_h5': 'fund_holdings.h5'}
ROUTES = {'workbook': 'workbook.xlsx', 'holdings_h5': 'holdings.h5'}
ORIGIN = 'https://47.103.215.251'
PARTS = ('inputs', 'fund-portfolio-characteristics')
HASH = re.compile('[a-f0-9]{64}')
CHUNK = 1024 * 1024
MAX_BYTES = 1024 ** 3


def version_of(files):
    return hashlib.sha256(json.dumps(files, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def manifest(value):
    if not isinstance(value, dict) or value.get('dataset') != DATASET or value.get('schema_version') != 1:
        raise ValueError('需要基金组合特征的 MCP 文件目录。')
    files = value.get('files')
    if not isinstance(files, list) or len(files) != 2:
        raise ValueError('目录必须包含工作簿和 H5 两个文件。')
    clean = []
    for item, (key, name) in zip(files, NAMES.items()):
        if not isinstance(item, dict) or item.get('key') != key or item.get('name') != name:
            raise ValueError('文件名称或顺序无效。')
        if type(item.get('bytes')) is not int or not 1 <= item['bytes'] <= MAX_BYTES:
            raise ValueError('文件大小无效。')
        if not isinstance(item.get('sha256'), str) or not HASH.fullmatch(item['sha256']):
            raise ValueError('文件校验值无效。')
        clean.append({k: item[k] for k in ('key', 'name', 'bytes', 'sha256')})
    version = version_of(clean)
    if value.get('version') != version:
        raise ValueError('两文件共同版本校验失败。')
    return dict(schema_version=1, dataset=DATASET, version=version, files=clean)


def check_format(path, key):
    if key == 'holdings_h5':
        with path.open('rb') as stream:
            if stream.read(8) != b'\x89HDF\r\n\x1a\n':
                raise ValueError('H5 文件格式无效。')
    else:
        try:
            with zipfile.ZipFile(path) as book:
                if not {'[Content_Types].xml', 'xl/workbook.xml'}.issubset(book.namelist()):
                    raise ValueError('工作簿格式无效。')
        except zipfile.BadZipFile:
            raise ValueError('工作簿格式无效。') from None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('数据下载不接受重定向。')


def download(item, version, target):
    grant = item.get('download')
    expected = ORIGIN + '/factors/api/fund-portfolio-inputs/' + version + '/' + ROUTES[item['key']]
    if (not isinstance(grant, dict) or grant.get('url') != expected or not isinstance(grant.get('ticket'), str)
            or not re.fullmatch('[A-Za-z0-9_.-]{1,4096}', grant['ticket'])):
        raise ValueError('请通过 MCP 获取当前版本的文件下载凭据。')
    expiry = grant.get('expires_at')
    if type(expiry) not in (int, float) or not math.isfinite(expiry) or expiry <= time.time():
        raise ValueError('下载凭据已过期，请重新调用 MCP。')
    regular(target)
    request = urllib.request.Request(expected, headers={'Authorization': 'XYQuant-Data ' + grant['ticket']})
    opener = urllib.request.build_opener(NoRedirect())
    for attempt in range(3):
        try:
            digest = hashlib.sha256()
            size = 0
            with opener.open(request, timeout=60) as response, target.open('wb') as output:
                while True:
                    block = response.read(CHUNK)
                    if not block:
                        break
                    size += len(block)
                    if size > item['bytes']:
                        raise ValueError('下载文件大小超出目录声明。')
                    digest.update(block)
                    output.write(block)
            if size != item['bytes'] or digest.hexdigest() != item['sha256']:
                raise ValueError('文件下载不完整或 SHA256 校验失败。')
            check_format(target, item['key'])
            return
        except urllib.error.HTTPError as error:
            if error.code < 500 or attempt == 2:
                raise ValueError('数据下载失败（HTTP ' + str(error.code) + '），请重新读取 catalog。') from None
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt == 2:
                raise ValueError('数据下载未完成，请重试。') from None
        time.sleep(attempt + 1)


def cache_files(folder, clean):
    if not regular(folder, directory=True):
        return []
    return [item['key'] for item in clean['files'] if matches(folder / item['name'], item['bytes'], item['sha256'])]


def write_json(path, value):
    regular(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.metadata-', delete=False) as out:
        temporary = Path(out.name)
        out.write((json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def metadata(folder, clean):
    write_json(folder / 'manifest.json', clean)
    write_json(folder / 'data-sources.json', {k: './' + v for k, v in NAMES.items()})


def save(project, value, check_only=False):
    clean = manifest(value)
    base = data_path(project, PARTS, create=True)
    current, previous = base / 'current', base / '.previous'
    with file_lock(base / '.lock'):
        regular(current, directory=True)
        if regular(previous, directory=True):
            if not current.exists():
                os.replace(previous, current)
            else:
                shutil.rmtree(previous)
        # Interrupted staging from a previous run cannot contain a committed pair.
        for stale in base.glob('.incoming-*'):
            regular(stale, directory=True)
            shutil.rmtree(stale)
        found = cache_files(current, clean)
        reused = len(found) == 2
        if not reused and check_only:
            return dict(status='download_required', version=clean['version'],
                        tool='query_strategy_research', arguments=dict(dataset=DATASET, metric='files', version=clean['version']))
        if not reused:
            staging = Path(tempfile.mkdtemp(dir=base, prefix='.incoming-'))
            try:
                for item in value['files']:
                    target = staging / item['name']
                    if item['key'] in found:
                        try:
                            os.link(current / item['name'], target)
                        except OSError:
                            shutil.copyfile(current / item['name'], target)
                    else:
                        download(item, clean['version'], target)
                    if not matches(target, item['bytes'], item['sha256']):
                        raise ValueError('数据完整性校验失败。')
                    check_format(target, item['key'])
                metadata(staging, clean)
                if current.exists():
                    os.replace(current, previous)
                try:
                    os.replace(staging, current)
                except BaseException:
                    if previous.exists():
                        os.replace(previous, current)
                    raise
                if previous.exists():
                    shutil.rmtree(previous)
            finally:
                if staging.exists():
                    shutil.rmtree(staging)
        else:
            for item in clean['files']:
                check_format(current / item['name'], item['key'])
            metadata(current, clean)
    return dict(status='ready', config=str(current / 'data-sources.json'), version=clean['version'], reused=reused)


def accept(project, raw, check_only=False):
    if len(raw) > MAX_JOB_BYTES:
        raise ValueError('文件目录过大。')
    return save(project, json.loads(raw), check_only)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check', 'save', 'receive'))
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--wait-seconds', type=int, default=120, choices=range(15, 241), metavar='15..240')
    args = parser.parse_args()
    try:
        if args.action == 'receive':
            result = receive_job('fund-portfolio-input', args.wait_seconds, lambda raw: accept(args.project, raw))
        else:
            result = accept(args.project, sys.stdin.buffer.read(MAX_JOB_BYTES + 1), args.action == 'check')
        print(json.dumps(result, ensure_ascii=True))
        return 0 if result.get('status') in ('ready', 'download_required') else 2
    except Exception as error:
        print(json.dumps(dict(status='error', message=str(error)), ensure_ascii=True), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
