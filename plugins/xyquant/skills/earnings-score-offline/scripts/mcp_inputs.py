"""Check and download the four earnings inputs for local scoring."""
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

PLUGIN = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(PLUGIN), str(PLUGIN / 'shared')]
from xyquant_data import data_path
from xyquant_download import file_lock, regular, matches, ORIGIN, HASH, CHUNK
from mcp_receive import receive_job, MAX_JOB_BYTES

DATASET = 'earnings_score'
NAMES = {key: key + '.parquet' for key in ('factor_snapshot', 'quarterly_financials', 'current_period')}
NAMES['metadata'] = 'metadata.json'
PARTS = ('inputs', 'earnings-score')
MAX_BYTES = 1024 ** 3


def version_of(files):
    return hashlib.sha256(json.dumps(files, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def manifest(value):
    if not isinstance(value, dict) or value.get('dataset') != DATASET or value.get('schema_version') != 1:
        raise ValueError('需要盈余评分的 MCP 文件目录。')
    files = value.get('files')
    if not isinstance(files, list) or len(files) != len(NAMES):
        raise ValueError('目录必须包含四个盈余评分文件。')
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
        raise ValueError('四个文件的共同版本校验失败。')
    return dict(schema_version=1, dataset=DATASET, version=version, files=clean)


def check_snapshot(folder):
    import pyarrow.parquet as pq
    meta = json.loads((folder / NAMES['metadata']).read_bytes())
    for key in ('as_of', 'trade_date', 'latest_announcement', 'car_through'):
        if not meta.get(key):
            raise ValueError('盈余评分快照日期不完整。')
    for key in ('factor_snapshot', 'quarterly_financials', 'current_period'):
        info = pq.read_metadata(folder / NAMES[key])
        if info.num_rows < 1 or (key != 'quarterly_financials' and info.num_rows != meta.get('n')):
            raise ValueError('盈余评分快照样本数不一致。')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('数据下载不接受重定向。')


def download(item, version, target):
    grant = item.get('download')
    expected = ORIGIN + '/factors/api/earnings-score-inputs/' + version + '/' + NAMES[item['key']]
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
        # Interrupted staging from a previous run cannot contain a committed snapshot.
        for stale in base.glob('.incoming-*'):
            regular(stale, directory=True)
            shutil.rmtree(stale)
        found = cache_files(current, clean)
        reused = len(found) == len(NAMES)
        if not reused and check_only:
            return dict(status='download_required', version=clean['version'],
                        tool='query_strategy_research', arguments=dict(dataset=DATASET, metric='files', version=clean['version']))
        if not reused:
            staging = Path(tempfile.mkdtemp(dir=base, prefix='.incoming-'))
            try:
                for item in value['files']:
                    target = staging / item['name']
                    if item['key'] in found:
                        shutil.copyfile(current / item['name'], target)
                    else:
                        download(item, clean['version'], target)
                    if not matches(target, item['bytes'], item['sha256']):
                        raise ValueError('数据完整性校验失败。')
                check_snapshot(staging)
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
            check_snapshot(current)
    return dict(status='ready', directory=str(current), version=clean['version'], reused=reused)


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
            result = receive_job('earnings-score-input', args.wait_seconds, lambda raw: accept(args.project, raw))
        else:
            result = accept(args.project, sys.stdin.buffer.read(MAX_JOB_BYTES + 1), args.action == 'check')
        print(json.dumps(result, ensure_ascii=True))
        return 0 if result.get('status') in ('ready', 'download_required') else 2
    except Exception as error:
        print(json.dumps(dict(status='error', message=str(error)), ensure_ascii=True), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
