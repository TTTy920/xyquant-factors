"""Materialize an authorized, single-version subset for the unchanged local analyzer."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import pyarrow as pa
import pyarrow.parquet as pq

import analyze
from contract import contract
from fund_data import DataError
from history import _half, _date
from product_scope import guard_report

JOB = 'fund-allocation-inputs'
LIMIT = 24 * 1024**2


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('取数地址不接受重定向。')


def receive(mode):
    shared = Path(__file__).resolve().parents[3] / 'shared'
    sys.path.insert(0, str(shared))
    try:
        from mcp_receive import MAX_JOB_BYTES, receive_job
        from xyquant_download import ORIGIN
    finally:
        sys.path.pop(0)
    if mode == 'receive':
        raw = receive_job(JOB, 180, lambda data: data)
    else:
        raw = sys.stdin.buffer.read(MAX_JOB_BYTES + 1)
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_JOB_BYTES:
        raise ValueError('请传入完整的 allocation_inputs 结果。')
    return Source(analyze_job(json.loads(raw)), ORIGIN)


def analyze_job(obj):
    from mcp_analyze import unwrap
    job = unwrap(obj)
    if (job.get('id') != JOB or job.get('status') != 'ready' or job.get('dataset') != 'allocation_inputs'
            or job.get('calculation_location') != 'local_skill' or job.get('schema_version') != 1):
        raise ValueError('请重新获取 allocation_inputs 数据。')
    return job


class Source:
    def __init__(self, job, origin):
        self.job = job
        self.version = job['data_version']
        self.grant = job['download']
        self.base = origin + '/factors/api/fund-inputs/' + self.version + '/values'
        if (not re.fullmatch('allocation-[0-9a-f]{32}', self.version) or self.grant['url'] != self.base
                or not re.fullmatch(r'[A-Za-z0-9._-]{1,4096}', self.grant['ticket'])
                or not self.grant['expires_at'] > time.time()):
            raise ValueError('请重新获取当次基金数据读取凭据。')

    def tables(self, names, **args):
        url = self.base + '?' + urllib.parse.urlencode(args)
        request = urllib.request.Request(url, headers={'Authorization':'XYQuant-Data '+self.grant['ticket']})
        try:
            with urllib.request.build_opener(NoRedirect()).open(request, timeout=90) as response:
                body = response.read(LIMIT + 1)
                if (len(body) > LIMIT or response.headers.get('X-Data-Version') != self.version
                        or response.headers.get('X-Content-SHA256') != hashlib.sha256(body).hexdigest()):
                    raise ValueError('基金数据批次或内容校验失败。')
        except urllib.error.HTTPError as exc:
            raise ValueError(f'基金数据读取失败（HTTP {exc.code}），请重新获取 allocation_inputs。') from None
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            if (sorted(archive.namelist()) != sorted(n+'.parquet' for n in names)
                    or any(m.compress_type != zipfile.ZIP_STORED for m in archive.infolist())
                    or sum(m.file_size for m in archive.infolist()) > LIMIT):
                raise ValueError('基金数据不完整。')
            return {n:pq.ParquetFile(pa.BufferReader(archive.read(n+'.parquet'))).read() for n in names}


def prepare(root, job, query):
    if job['query'].strip().casefold() != query.strip().casefold():
        raise ValueError('取数凭据与本次基金查询不一致。')
    (root/'release.json').write_text(json.dumps(job['release']),encoding='utf-8')
    (root/'funds.json').write_text(json.dumps({s+'_holdings':s+'_holdings.parquet' for s in ('full','heavy')}),encoding='utf-8')
    schema = pa.schema([('code',pa.string()),('catalog',pa.string()),('master',pa.string()),('conflict',pa.bool_())])
    pq.write_table(pa.Table.from_pylist(job['metadata'],schema=schema),root/'fund_meta.parquet')
    return analyze.identity(root,query)


def periods(args, store, code, scope):
    """Request only the report months that can be read from this fund's raw disclosures."""
    def pick(day, before=None):
        try:
            return store.holdings(code,scope,date=day,as_of=args.as_of,before=before)['period']
        except DataError:
            # The original analyzer handles missing/invalid periods, including partial histories.
            return None
    if args.action == 'history':
        end = args.date or pick(None)
        if not end:
            return []
        right = _half(end)
        left = _half(args.start) if args.start else max(2,right-5)
        return [p for h in range(left,right+1) if (p := pick(_date(h)))]
    day = pick(args.date)
    if not day:
        return []
    dates = [day]
    if args.action == 'changes':
        previous = pick(args.start,day)
        if previous:
            dates.append(previous)
    return dates


def projected(table, labels):
    # Extra label rows are never members or contracts. Their join key stays null.
    missing = [pa.nulls(len(labels),type=f.type) if f.name not in labels.column_names
               else labels[f.name] for f in table.schema]
    return pa.concat_tables([table,pa.Table.from_arrays(missing,schema=table.schema)])


def load_market(root, source, args, code, dates):
    chunks = []
    for start in range(0,len(dates),6):
        window = dates[start:start+6]
        months = sorted({p[:7].replace('-','') for p in window})
        indices = set()
        if args.action in ('compare','changes','history'):
            for day in window:
                try:
                    selected = contract(root,code,day,args.benchmark)
                except DataError:
                    continue
                indices.update(selected['ratios'])
        selectors = dict(part='market',months=','.join(months))
        if indices:
            selectors['indices'] = ','.join(sorted(indices))
        batch = source.tables(['industry','index_months','index_weights','stock_names'],**selectors)
        batch['index_weights'] = projected(batch['index_weights'],batch.pop('stock_names'))
        chunks.append(batch)
    if chunks:
        for key in chunks[0]:
            pq.write_table(pa.concat_tables([c[key] for c in chunks]),root/(key+'.parquet'))


def run(args, source):
    with TemporaryDirectory(prefix='xyquant-fund-') as directory:
        root = Path(directory)
        store, identity = prepare(root,source.job,args.fund)
        def original():
            return analyze.run(root,args.action,args.fund,args.date,args.start,args.scope,args.benchmark,args.as_of)
        if guard_report(dict(action=args.action,fund_identity=identity)).get('status')=='lookthrough_required':
            return original()
        scope = args.scope or ('heavy' if args.action=='holdings' else 'full')
        if args.action=='resolve' and args.date and len(args.date)==10:
            scope = 'none'
        names = ['benchmarks']
        if scope!='none':
            names.append(scope+'_holdings')
        code = identity['initial_code']
        selectors = dict(part='fund',fund=code,scope=scope)
        if args.benchmark:
            selectors['index_code'] = args.benchmark.strip().upper()
            names.append('index_names')
        tables = source.tables(names,**selectors)
        if 'index_names' in tables:
            tables['benchmarks'] = projected(tables['benchmarks'],tables.pop('index_names'))
        for key, value in tables.items():
            pq.write_table(value,root/(key+'.parquet'))
        if args.action!='resolve':
            load_market(root,source,args,code,periods(args,store,code,scope))
        return original()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=analyze.ACTIONS)
    p.add_argument('--mcp-input',choices=('stdin','receive'),required=True)
    p.add_argument('--fund',required=True)
    for arg in ('date','start','as-of','benchmark'):
        p.add_argument('--'+arg)
    p.add_argument('--scope',choices=('full','heavy'))
    p.add_argument('--out-dir',type=Path)
    p.add_argument('--no-plot',action='store_true')
    args = p.parse_args()
    try:
        result = run(args,receive(args.mcp_input))
        analyze.output(result,args.out_dir,args.no_plot)
        return 0
    except DataError as exc:
        error = {'status':exc.code,'reason':str(exc)}
    except (ValueError,KeyError,TypeError,AttributeError,OSError,zipfile.BadZipFile,pa.ArrowException) as exc:
        message = str(exc) if type(exc) is ValueError and str(exc).startswith(('基金','请','取数')) else '无法读取完整基金数据，请检查授权、版本和参数。'
        error = {'status':'error','reason':message}
    print(json.dumps(error,ensure_ascii=False))
    return 2


if __name__ == '__main__':
    sys.exit(main())
