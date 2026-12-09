"""Read lossless MCP data into one reusable project cache; never store credentials."""
import argparse
import gzip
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

PLUGIN = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(PLUGIN), str(PLUGIN / 'shared')]
from xyquant_data import data_path
from xyquant_download import file_lock, regular, matches
from mcp_receive import receive_job, MAX_JOB_BYTES

PARTS = ('inputs', 'industry-capital-flow')
ORIGIN = 'https://47.103.215.251'
DATASET = 'capital_flow_monitor'
FILES = (
    'industry-financing-snapshot.json', 'industry-financing-update.json',
    'stock-financing-snapshot.json', 'beijing-industry-turnover.json',
    'dragon-tiger.json', 'dragon-tiger-update.json', 'dragon-tiger-level1-update.json',
    'dragon-tiger-level2-update.json', 'dragon-tiger-stock-ids.json',
    'super-orders.json', 'super-orders-bank-update.json',
    'super-orders-electronics-level2-update.json', 'super-orders-gross-history.json',
    'super-orders-level1-update.json', 'super-orders-net-history.json',
    'super-orders-secondary-net-history.json',
)
HASH = re.compile('[a-f0-9]{64}')


def manifest(value):
    if not isinstance(value, dict) or value.get('dataset') != DATASET or value.get('schema_version') != 1:
        raise ValueError('需要 capital_flow_monitor 的原始输入目录。')
    files = value.get('files', [])
    if len(files) != len(FILES) or {f.get('name') for f in files} != set(FILES):
        raise ValueError('原始输入目录必须包含完整的 16 个文件。')
    clean = []
    for f in files:
        for k in ('bytes', 'gzip_bytes'):
            if type(f.get(k)) is not int or not 1 <= f[k] <= 128 * 1024 ** 2:
                raise ValueError('输入大小无效。')
        if any(not isinstance(f.get(k), str) or not HASH.fullmatch(f[k]) for k in ('sha256', 'gzip_sha256')):
            raise ValueError('输入校验值无效。')
        clean.append({k: f[k] for k in ('name', 'bytes', 'sha256', 'gzip_bytes', 'gzip_sha256')})
    clean.sort(key=lambda f: f['name'])
    version = hashlib.sha256(json.dumps(clean, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    if value.get('version') != version:
        raise ValueError('输入目录版本校验失败。')
    return dict(schema_version=1, dataset=DATASET, version=version, files=clean)


def verify(folder, value):
    clean = manifest(value)
    for f in clean['files']:
        if not matches(folder / f['name'], f['bytes'], f['sha256']):
            raise ValueError('本地数据缺失或已变化，请重新取数：' + f['name'])
    return clean


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('原始输入不接受重定向。')


def download(item, version):
    grant = item.get('download', {})
    expected = ORIGIN + '/factors/api/market-inputs/' + version + '/' + item['name']
    if grant.get('url') != expected or not isinstance(grant.get('ticket'), str) or not re.fullmatch('[A-Za-z0-9_.-]{1,4096}', grant['ticket']):
        raise ValueError('请重新调用 MCP 获取本次数据读取凭据。')
    if not isinstance(grant.get('expires_at'), (int, float)) or grant['expires_at'] <= time.time():
        raise ValueError('数据读取凭据已到期，请重新取数。')
    request = urllib.request.Request(expected, headers={'Authorization': 'XYQuant-Data ' + grant['ticket']})
    opener = urllib.request.build_opener(NoRedirect())
    for attempt in range(3):
        try:
            with opener.open(request, timeout=60) as response:
                raw = response.read(item['gzip_bytes'] + 1)
            break
        except urllib.error.HTTPError as error:
            if error.code < 500 or attempt == 2:
                raise ValueError('数据读取失败（HTTP ' + str(error.code) + '），请重新查询目录。') from None
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt == 2:
                raise ValueError('数据读取未完成，请重试。已校验的数据可以复用。') from None
        time.sleep(attempt + 1)
    if len(raw) != item['gzip_bytes'] or hashlib.sha256(raw).hexdigest() != item['gzip_sha256']:
        raise ValueError('传输校验失败。')
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
        content = stream.read(item['bytes'] + 1)
    if len(content) != item['bytes'] or hashlib.sha256(content).hexdigest() != item['sha256']:
        raise ValueError('原始 JSON 校验失败。')
    json.loads(content)
    return content


def atomic(path, payload):
    regular(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.input-', delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(payload)
        except BaseException:
            stream.close(); temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def save(project, value):
    clean = manifest(value)
    folder = data_path(project, PARTS, create=True)
    fetched = 0
    with file_lock(folder / '.lock'):
        for item in value['files']:
            path = folder / item['name']
            if matches(path, item['bytes'], item['sha256']):
                continue
            atomic(path, download(item, clean['version']))
            fetched += 1
        verify(folder, clean)
        # Credentials and signed URLs never enter the manifest or result files.
        atomic(folder / 'manifest.json', (json.dumps(clean, indent=2) + '\n').encode())
    return dict(status='ready', path=str(folder), version=clean['version'], fetched=fetched, reused=len(FILES)-fetched)


def accept(project, raw):
    if len(raw) > MAX_JOB_BYTES:
        raise ValueError('输入目录过大。')
    return save(project, json.loads(raw))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('save', 'receive', 'request'))
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--version')
    parser.add_argument('--wait-seconds', type=int, default=120, choices=range(15,241), metavar='15..240')
    args = parser.parse_args()
    try:
        if args.action == 'request':
            result = dict(tool='query_market_observation', arguments=dict(dataset=DATASET, metric='files'))
            if args.version:
                if not HASH.fullmatch(args.version):
                    raise ValueError('版本无效。')
                result['arguments']['version'] = args.version
        elif args.action == 'receive':
            result = receive_job('capital-inputs', args.wait_seconds, lambda raw: accept(args.project, raw))
        else:
            result = accept(args.project, sys.stdin.buffer.read(MAX_JOB_BYTES+1))
        print(json.dumps(result, ensure_ascii=True))
        return 0 if args.action == 'request' or result.get('status') == 'ready' else 2
    except Exception as error:
        print(json.dumps(dict(status='error', message=str(error)), ensure_ascii=True), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
