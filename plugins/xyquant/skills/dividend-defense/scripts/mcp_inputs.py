"""Fetch only the requested original month-end files into the project."""
import argparse
from datetime import date
import hashlib
import http.client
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
from xyquant_download import file_lock, regular, matches, ORIGIN, HASH
from mcp_receive import MAX_JOB_BYTES, receive_job

PARTS = ('inputs', 'dividend-defense')
PREFIX = ORIGIN + '/factors/api/dividend-defense-inputs/'
MONTH = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}[.]csv[.]gz')
MAX_SIZE = 64 * 1024 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('下载不接受重定向。')


def fetch(url, ticket, limit):
    if not isinstance(ticket, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,4096}', ticket):
        raise ValueError('请重新取得有效的下载凭据。')
    req = urllib.request.Request(url, headers={'Authorization': 'XYQuant-Data ' + ticket})
    opener = urllib.request.build_opener(NoRedirect())
    for i in range(3):
        try:
            with opener.open(req, timeout=60) as response:
                raw = response.read(limit + 1)
                if len(raw) > limit:
                    raise ValueError('文件长度异常。')
                return raw
        except urllib.error.HTTPError as exc:
            if exc.code < 500 or i == 2:
                raise ValueError(f'下载失败（HTTP {exc.code}），请重新查询目录和凭据。') from None
        except (OSError, http.client.HTTPException):
            if i == 2:
                raise ValueError('文件下载未完成，请重试。') from None
        time.sleep(i + 1)


def validate(files, version):
    clean = []
    if not isinstance(files, list) or not files:
        raise ValueError('月末文件目录为空。')
    for row in files:
        name, size, sha = row['name'], row['bytes'], row['sha256']
        if (not MONTH.fullmatch(name) or not HASH.fullmatch(sha)
                or type(size) is not int or not 1 <= size <= MAX_SIZE):
            raise ValueError('月末文件条目无效。')
        date.fromisoformat(name[:10])
        if clean and name[:7] <= clean[-1]['name'][:7]:
            raise ValueError('月份重复或顺序错误。')
        clean.append(dict(name=name, bytes=size, sha256=sha))
    raw = json.dumps(clean, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    if hashlib.sha256(raw).hexdigest() != version:
        raise ValueError('目录版本不一致，请重新取数。')
    return clean


def select(files, args):
    freq = json.loads(args.rules.read_text(encoding='utf-8-sig'))['换仓']
    if freq not in ('月度', '季度') or args.date and (args.start or args.end or args.all):
        raise ValueError('请核实换仓频率或日期。')
    selected = []
    for row in files:
        dt = row['name'][:10]
        if ((not args.date or dt == args.date) and (args.start or '') <= dt <= (args.end or '9999')
                and (freq == '月度' or int(dt[5:7]) % 3 == 0)):
            selected.append(row)
    if not selected:
        raise ValueError('缓存无匹配信号日，请核实日期和换仓频率')
    return selected if args.start or args.end or args.all or args.date else selected[-1:]


def put(path, data):
    regular(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def prepare(args, raw=None):
    v = args.version
    if not HASH.fullmatch(v):
        raise ValueError('请提供目录返回的版本。')
    base = data_path(args.project, (*PARTS, v), create=True)
    folder = data_path(args.project, (*PARTS, v, 'cache'), create=True)
    manifest = base / 'manifest.json'
    url = PREFIX + v + '/'
    with file_lock(base / '.lock'):
        if raw is None:
            need = dict(status='download_required', version=v)
            if not regular(manifest):
                return need
            files = validate(json.loads(manifest.read_bytes()), v)
        else:
            if len(raw) > MAX_JOB_BYTES:
                raise ValueError('凭据过大。')
            job = json.loads(raw)
            if (job.get('status') != 'ready' or job.get('id') != 'dividend-defense-input'
                    or job.get('dataset') != 'dividend_defense' or job.get('version') != v):
                raise ValueError('需要同版本红利抗跌下载凭据。')
            d = job['download']
            if d['url'] != url + 'manifest.json' or not d['expires_at'] > time.time():
                raise ValueError('请重新取得本版本的下载凭据。')
            remote = json.loads(fetch(url + 'manifest.json', d['ticket'], 4 * 1024 * 1024))
            files = validate(remote['files'], v)
            tickets = {r['name']: r['ticket'] for r in remote['files']}
        selected = select(files, args)
        if any(p.name not in {row['name'] for row in files} for p in folder.glob('*.csv.gz')):
            raise ValueError('缓存包含非本版本的月末文件。')
        downloaded = 0
        for row in selected:
            path = folder / row['name']
            if matches(path, row['bytes'], row['sha256']):
                continue
            if raw is None:
                return need
            content = fetch(url + path.name, tickets[path.name], row['bytes'])
            if len(content) != row['bytes'] or hashlib.sha256(content).hexdigest() != row['sha256']:
                raise ValueError('月末数据校验失败，未写入该文件。')
            put(path, content)
            downloaded += 1
        if raw is not None:
            put(manifest, json.dumps(files).encode())
        return dict(status='ready', directory=str(folder), version=v, downloaded=downloaded,
                    dates=[r['name'][:10] for r in selected])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=('check','save','receive'))
    p.add_argument('--project', type=Path, default=Path.cwd())
    p.add_argument('--version', required=True)
    p.add_argument('--rules', type=Path, default=Path(__file__).resolve().parents[1]/'assets/抗跌.json')
    for key in ('date','start','end'):
        p.add_argument('--' + key)
    p.add_argument('--all', action='store_true')
    args = p.parse_args()
    try:
        if args.action == 'receive':
            result = receive_job('dividend-defense-input', 120, lambda raw: prepare(args, raw))
        else:
            result = prepare(args, None if args.action == 'check' else sys.stdin.buffer.read(MAX_JOB_BYTES+1))
        print(json.dumps(result))
        return 0 if result.get('status') in ('ready','download_required') else 2
    except (KeyError, TypeError, AttributeError, json.JSONDecodeError):
        print('请检查规则文件、目录和下载凭据的格式。', file=sys.stderr)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
