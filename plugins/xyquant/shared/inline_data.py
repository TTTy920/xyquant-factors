"""Version-pinned MCP rows for local Skills. No network, archive or credentials."""
import argparse
from contextlib import contextmanager
from datetime import date, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time

PLUGIN = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(PLUGIN), str(PLUGIN/'shared')]
from xyquant_data import data_path
from xyquant_download import DownloadError, file_lock as _file_lock

TOOLS = {'query_futures_data': ('futures', 'futures'),
         'query_fund_holdings_data': ('fund-holdings', 'fund-holdings'),
         'query_index_allocation_data': ('index-allocation', 'index'),
         'query_active_equity_data': ('active-equity', 'active-equity')}
TTL = 3600


@contextmanager
def file_lock(path, deadline=None):
    try:
        with _file_lock(path, deadline=deadline):
            yield
    except DownloadError as error:
        raise ValueError('项目中已有同类取数或计算，请稍后重试') from error


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode('utf-8')


def write(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.inline-', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(encoded(value))
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def unwrap(value):
    if isinstance(value, dict) and value.get('isError'):
        raise ValueError('MCP 查询失败，请处理实际错误后重新查询')
    if isinstance(value, dict) and isinstance(value.get('structuredContent'), dict):
        return value['structuredContent']
    if isinstance(value, dict) and 'content' in value:
        texts = [x['text'] for x in value['content'] if x.get('type') == 'text']
        if len(texts) == 1:
            return json.loads(texts[0])
    return value


class NeedData(Exception):
    def __init__(self, payload):
        self.payload = {'ok': False, 'status': 'needs_data', **payload}
        super().__init__('需要 MCP 数据')


class Reader:
    def __init__(self, project, tool):
        self.project, self.tool = Path(project), tool
        kind, self.prefix = TOOLS[tool]
        self.max_rows = 1000 if tool in {'query_active_equity_data','query_fund_holdings_data'} else 200
        self.parts = ('inputs', kind, 'queries')
        self.root = data_path(self.project, self.parts, create=True)
        self.lock = self.root/'.inline.lock'
        self.catalog_path = self.path('catalog.json')
        self.catalog = None
        if self.catalog_path.is_file():
            record = json.loads(self.catalog_path.read_bytes())
            if type(record.get('checked_at')) in (int, float) and 0 <= time.time()-record['checked_at'] < TTL:
                self.catalog = record['catalog']
        self.version = self.catalog['data_version'] if self.catalog else None

    def path(self, name):
        return data_path(self.project, self.parts, self.root/name, directory=False)

    def begin(self, value):
        catalog = unwrap(value)
        if not isinstance(catalog, dict):
            raise ValueError('数据目录响应须为 JSON 对象')
        version = catalog.get('data_version', '')
        if (not re.fullmatch(self.prefix+r'-[a-f0-9]{32}', version)
                or catalog.get('calculation_location') != 'local_skill'):
            raise ValueError('不是当前工具的数据目录响应')
        if self.version != version or self.catalog is None:
            for folder in ('pages', 'pending'):
                path = data_path(self.project, (*self.parts, folder))
                if path.exists():
                    shutil.rmtree(path)
        write(self.catalog_path, {'catalog': catalog, 'checked_at': time.time()})
        self.catalog, self.version = catalog, version
        return {'status': 'ready', 'data_version': version}

    def require_catalog(self):
        if self.catalog is None:
            raise NeedData({'tool': self.tool, 'arguments': {'dataset': 'catalog'},
                            'next_step': '将完整目录响应交给 inline_data.py begin'})

    def normalized(self, arguments):
        self.require_catalog()
        return {**arguments, 'data_version': self.version,
                'limit': arguments.get('limit', self.max_rows), 'offset': arguments.get('offset', 0)}

    def files(self, arguments):
        key = hashlib.sha256(encoded(arguments)).hexdigest()
        pages = data_path(self.project, (*self.parts, 'pages'), create=True)
        pending = data_path(self.project, (*self.parts, 'pending'), create=True)
        def safe(folder, filename):
            return data_path(self.project, (*self.parts, folder.name), folder/filename, directory=False)
        return safe(pages, key+'.json'), safe(pending, key+'.request.json'), safe(pending, key+'.response.json')

    def page(self, arguments):
        request = self.normalized(arguments)
        page, pending, response = self.files(request)
        if not page.is_file():
            envelope = {'tool': self.tool, 'arguments': request}
            write(pending, envelope)
            raise NeedData({**envelope, 'request_file': str(pending), 'response_file': str(response)})
        saved = json.loads(page.read_bytes())
        value = saved['response']
        if saved.get('sha256') != hashlib.sha256(encoded(value)).hexdigest():
            raise ValueError('本地查询缓存损坏，请重新取数')
        self.validate(request, value)
        return value

    def validate(self, request, value):
        if not isinstance(value, dict) or value.get('delivery') != 'inline' or value.get('data_version') != self.version:
            raise ValueError('查询响应或数据版本不匹配，请重新查询目录')
        if value.get('query') != request or value.get('dataset') != request['dataset']:
            raise ValueError('响应筛选条件与请求不匹配')
        rows, columns = value.get('rows'), value.get('columns')
        if (not isinstance(rows, list) or not isinstance(columns, list) or len(set(columns)) != len(columns)
                or any(not isinstance(row, dict) or set(row) != set(columns) for row in rows)):
            raise ValueError('查询行或列不完整')
        offset, limit = request['offset'], request['limit']
        total = value.get('total_rows')
        if (type(total) is not int or total < 0 or not 0 <= len(rows) <= limit <= self.max_rows
                or value.get('offset') != offset or value.get('limit') != limit
                or value.get('returned_rows') != len(rows) or offset+len(rows) > total):
            raise ValueError('分页计数不匹配')
        following = offset+len(rows) if offset+len(rows) < total else None
        expected = {**request, 'offset': following} if following is not None else None
        if (value.get('next_offset') != following or value.get('next_request') != expected
                or (following is not None and not rows)):
            raise ValueError('分页链不完整')

    def ingest(self, request_file, response_file):
        self.require_catalog()
        envelope = json.loads(Path(request_file).read_bytes())
        if envelope.get('tool') != self.tool:
            raise ValueError('MCP 工具不匹配')
        request = self.normalized(envelope['arguments'])
        if request != envelope['arguments']:
            raise ValueError('请求版本已过期')
        page, pending, response = self.files(request)
        if Path(request_file).resolve() != pending.resolve() or Path(response_file).resolve() != response.resolve():
            raise ValueError('请使用脚本返回的交接文件路径')
        max_bytes = (4 if self.tool == 'query_active_equity_data' else 1)*1024*1024
        if response.stat().st_size > max_bytes:
            raise ValueError('单页响应过大')
        value = unwrap(json.loads(response.read_bytes()))
        self.validate(request, value)
        write(page, {'response': value, 'sha256': hashlib.sha256(encoded(value)).hexdigest()})
        pending.unlink(missing_ok=True)
        response.unlink(missing_ok=True)
        return {'status': 'saved', 'rows': len(value['rows']), 'data_version': self.version}

    def query(self, **arguments):
        request = self.normalized(arguments)
        first = self.page(request)
        rows, current = list(first['rows']), first
        while current['next_request'] is not None:
            current = self.page(current['next_request'])
            for key in ('total_rows', 'columns', 'available_range', 'requested_range'):
                if current.get(key) != first.get(key):
                    raise ValueError('分页期间数据或口径发生变化')
            rows.extend(current['rows'])
        if len(rows) != first['total_rows']:
            raise ValueError('数据未完整取回，不能开始计算')
        return {**first, 'rows': rows, 'returned_rows': len(rows), 'next_offset': None, 'next_request': None}

    def history(self, **arguments):
        """Read a required source series in bounded, non-overlapping date ranges."""
        first = self.query(**arguments)
        coverage = first.get('available_range')
        if not coverage or not coverage['start']:
            return first
        start, end = date.fromisoformat(coverage['start']), date.fromisoformat(coverage['end'])
        rows = []
        while start <= end:
            stop = min(end, start+timedelta(days=365))
            part = self.query(**arguments, start=start.isoformat(), end=stop.isoformat())
            if part['available_range'] != coverage or part['columns'] != first['columns']:
                raise ValueError('历史分页覆盖不一致')
            rows.extend(part['rows'])
            start = stop+timedelta(days=1)
        return {**first, 'rows': rows, 'total_rows': len(rows), 'returned_rows': len(rows)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['begin', 'ingest'])
    parser.add_argument('--project', required=True, type=Path)
    parser.add_argument('--tool', required=True, choices=TOOLS)
    parser.add_argument('--catalog', type=Path)
    parser.add_argument('--request', type=Path)
    parser.add_argument('--response', type=Path)
    args = parser.parse_args()
    try:
        reader = Reader(args.project, args.tool)
        with file_lock(reader.lock, deadline=time.time()+30):
            if args.action == 'begin':
                value = json.loads(args.catalog.read_bytes()) if args.catalog else json.load(sys.stdin)
                result = reader.begin(value)
            else:
                result = reader.ingest(args.request, args.response)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({'ok': False, 'error': str(error)}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
