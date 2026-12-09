"""Save the authorized, unmodified workbook for the original fund contribution entry point."""
import argparse
import hashlib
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
sys.path[:0] = [str(PLUGIN), str(PLUGIN / 'shared'), str(Path(__file__).resolve().parent)]
from xyquant_data import data_path
from xyquant_download import file_lock, regular, matches
from mcp_receive import receive_job, MAX_JOB_BYTES
import zipfile

DATASET = 'fixed_income_plus'
NAME = '固收+收益拆分-mcp.xlsx'
ORIGIN = 'https://47.103.215.251'
HASH = re.compile('[a-f0-9]{64}')
PARTS = ('inputs', 'fund-return')


def check_xlsx(path):
    if not zipfile.is_zipfile(path):
        raise ValueError('下载内容不是完整 Excel 工作簿。')
    with zipfile.ZipFile(path) as book:
        if 'xl/workbook.xml' not in book.namelist() or sum(i.file_size for i in book.infolist()) > 1024 ** 3:
            raise ValueError('工作簿结构或解压大小无效。')


def manifest(value):
    if not isinstance(value, dict) or value.get('dataset') != DATASET or value.get('schema_version') != 1:
        raise ValueError('需要 fixed_income_plus 工作簿目录。')
    files = value.get('files')
    if not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict):
        raise ValueError('需要唯一的原始工作簿。')
    item = files[0]
    if item.get('name') != NAME or type(item.get('bytes')) is not int or not 1 <= item['bytes'] <= 100 * 1024 ** 2:
        raise ValueError('工作簿名称或大小无效。')
    if not isinstance(item.get('sha256'), str) or not HASH.fullmatch(item['sha256']) or value.get('version') != item['sha256']:
        raise ValueError('工作簿版本校验失败。')
    return dict(schema_version=1, dataset=DATASET, version=value['version'],
                files=[{k: item[k] for k in ('name', 'bytes', 'sha256')}])


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('工作簿下载不接受重定向。')


def download(item, version):
    grant = item.get('download', {})
    expected = ORIGIN + '/factors/api/fund-return-inputs/' + version + '/workbook.xlsx'
    if grant.get('url') != expected or not isinstance(grant.get('ticket'), str) or not re.fullmatch('[A-Za-z0-9_.-]{1,4096}', grant['ticket']):
        raise ValueError('请通过 MCP 获取当前工作簿下载凭据。')
    if type(grant.get('expires_at')) not in (int, float) or grant['expires_at'] <= time.time():
        raise ValueError('下载凭据已过期，请重新调用 MCP。')
    request = urllib.request.Request(expected, headers={'Authorization': 'XYQuant-Data ' + grant['ticket']})
    opener = urllib.request.build_opener(NoRedirect())
    for attempt in range(3):
        try:
            with opener.open(request, timeout=60) as response:
                raw = response.read(item['bytes'] + 1)
            break
        except urllib.error.HTTPError as error:
            if error.code < 500 or attempt == 2:
                raise ValueError('工作簿下载失败（HTTP ' + str(error.code) + '），请重新查询目录。') from None
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt == 2:
                raise ValueError('工作簿下载未完成，请重试。') from None
        time.sleep(attempt + 1)
    if len(raw) != item['bytes'] or hashlib.sha256(raw).hexdigest() != item['sha256']:
        raise ValueError('工作簿下载不完整或校验失败。')
    return raw


def atomic(path, payload, workbook=False):
    regular(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.fund-return-', delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(payload)
        except BaseException:
            stream.close(); temp.unlink(missing_ok=True)
            raise
    try:
        if workbook:
            check_xlsx(temp)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def save(project, value):
    clean = manifest(value)
    folder = data_path(project, PARTS, create=True)
    item = value['files'][0]
    path = folder / NAME
    with file_lock(folder / '.lock'):
        reused = matches(path, item['bytes'], item['sha256'])
        if not reused:
            raw = download(item, clean['version'])
            if len(raw) != item['bytes'] or hashlib.sha256(raw).hexdigest() != item['sha256']:
                raise ValueError('工作簿完整性校验失败。')
            atomic(path, raw, workbook=True)
        check_xlsx(path)
        atomic(folder / 'manifest.json', (json.dumps(clean, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
    return dict(status='ready', path=str(path), version=clean['version'], reused=reused)


def accept(project, raw):
    if len(raw) > MAX_JOB_BYTES:
        raise ValueError('工作簿目录过大。')
    return save(project, json.loads(raw))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('save', 'receive', 'request'))
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--version')
    parser.add_argument('--wait-seconds', type=int, default=120, choices=range(15, 241), metavar='15..240')
    args = parser.parse_args()
    try:
        if args.action == 'request':
            result = dict(tool='query_fund_return_data', arguments=dict(dataset='workbook'))
            if args.version:
                if not HASH.fullmatch(args.version):
                    raise ValueError('版本无效。')
                result['arguments']['version'] = args.version
        elif args.action == 'receive':
            result = receive_job('fund-return-input', args.wait_seconds, lambda raw: accept(args.project, raw))
        else:
            result = accept(args.project, sys.stdin.buffer.read(MAX_JOB_BYTES + 1))
        print(json.dumps(result, ensure_ascii=True))
        return 0 if args.action == 'request' or result.get('status') == 'ready' else 2
    except Exception as error:
        print(json.dumps(dict(status='error', message=str(error)), ensure_ascii=True), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
