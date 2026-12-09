"""Assemble scoped MCP rows for the original local extractor; no network or credentials."""
import argparse
from contextlib import closing
from datetime import date
import json
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time

PLUGIN = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(PLUGIN/'shared'), str(PLUGIN), str(Path(__file__).resolve().parent)]
from inline_data import Reader, NeedData, file_lock
from extract_fund import extract

TOOL = 'query_active_equity_data'
TABLES = {'fund', 'fund_alias', 'classification', 'daily_nav', 'annual', 'monthly',
          'manager_tenure', 'commentary', 'industry_allocation', 'full_industry_allocation',
          'rotation', 'latest_holding', 'benchmark_daily', 'market_calendar', 'scenario_month',
          'industry_window', 'concept_audit', 'concept_member'}


def initialize(db, catalog):
    """Create only a disposable local query projection, never copy the server database."""
    schemas = catalog['datasets']
    if set(schemas) != TABLES:
        raise ValueError('基金画像数据表不完整或数据契约已改变')
    for name, item in schemas.items():
        columns, types, primary = item['columns'], item['types'], item['primary_key']
        if (not columns or len(columns) != len(types) or len(set(columns)) != len(columns)
                or any(not isinstance(c, str) or not re.fullmatch(r'[a-z][a-z0-9_]*', c) for c in columns)
                or any(t not in ('TEXT','REAL','INTEGER') for t in types) or not set(primary) <= set(columns)):
            raise ValueError('数据字段定义无效')
        definition = ','.join('"'+c+'" '+t for c,t in zip(columns,types))
        if primary:
            definition += ',PRIMARY KEY('+','.join('"'+c+'"' for c in primary)+')'
        db.execute('CREATE TABLE '+name+'('+definition+')')
    db.execute('CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT)')
    db.executemany('INSERT INTO metadata VALUES(?,?)', [(k,json.dumps(v,ensure_ascii=False)) for k,v in catalog['metadata'].items()])


def insert(db, table, records, *, ignore=False):
    if not records:
        return
    columns = list(records[0])
    allowed = {r[1] for r in db.execute('PRAGMA table_info('+table+')')}
    if not set(columns) <= allowed or any(set(r) != set(columns) for r in records):
        raise ValueError('响应字段与本地数据表不一致')
    sql = 'INSERT OR '+('IGNORE' if ignore else 'REPLACE')+' INTO '+table+'('+','.join('"'+c+'"' for c in columns)+') VALUES('+','.join('?' for _ in columns)+')'
    db.executemany(sql, [tuple(r[c] for c in columns) for r in records])


def payload(reader, identifier, start=None, end=None):
    reader.require_catalog()
    meta = reader.catalog['metadata']
    if meta.get('schema_version') != '1':
        raise ValueError('需要 schema_version 为 1 的数据')
    original_start = date.fromisoformat(start).isoformat() if start else meta['start_date']
    original_end = date.fromisoformat(end).isoformat() if end else meta['performance_end']
    if original_start > original_end:
        raise ValueError('起始日须早于或等于结束日')
    resolved = reader.query(dataset='fund', fund=identifier)
    if len(resolved['rows']) != 1:
        raise ValueError('基金未唯一匹配')
    fund = resolved['rows'][0]; code = fund['fund_code']
    lo = max(original_start, meta['start_date'], fund['inception_date'] or meta['start_date'])
    hi = min(original_end, meta['performance_end']); disclosure_end = min(hi, meta['holding_end'])

    with tempfile.TemporaryDirectory(prefix='portrait-', dir=reader.root) as temp:
        local = Path(temp)/'query.sqlite'
        with closing(sqlite3.connect(local)) as db:
            initialize(db, reader.catalog)
            insert(db, 'fund', [fund])

            def load(table, **arguments):
                rows = reader.query(dataset=table, **arguments)['rows']
                insert(db, table, rows)
                return rows

            load('fund_alias', fund=code)
            load('concept_audit')
            if lo <= hi:
                annual = load('annual', fund=code, start=lo, end=hi)
                # A custom endpoint can require the previous trading day of a full
                # annual window even when the target fund was established midyear.
                clipped = []
                if start or end:
                    for row in annual:
                        first = max(lo if start else row['start_date'], row['start_date'])
                        last = min(hi if end else row['end_date'], row['end_date'])
                        if (first,last) != (row['start_date'],row['end_date']):
                            clipped.append((row['year'], first, last))
                calendar_start = min([lo]+[first for _,first,_ in clipped])
                calendar = load('market_calendar', start=calendar_start, end=hi)
                first_date = min([calendar_start]+[r['date'] for r in calendar[:1]]+[r['nav_start_date'] for r in annual if r['nav_start_date']])
                load('daily_nav', fund=code, start=first_date, end=hi)
                load('benchmark_daily', start=first_date, end=hi)
                load('monthly', fund=code, start=lo, end=hi)
                load('scenario_month', start=lo, end=hi)
                for year, first, last in clipped:
                    members = reader.query(dataset='peer_members', fund=code, year=year)['rows']
                    insert(db, 'annual', members, ignore=True)
                    points = reader.query(dataset='peer_nav_endpoints', fund=code, year=year, start=first, end=last)['rows']
                    insert(db, 'daily_nav', points, ignore=True)
                if lo <= disclosure_end:
                    for table in ('industry_allocation','full_industry_allocation','rotation','commentary','latest_holding'):
                        opts = {'limit':5} if table == 'commentary' else {}
                        load(table, fund=code, start=lo, end=disclosure_end, **opts)
                    load('industry_window', start=lo, end=disclosure_end)
                    codes = sorted({r[0] for r in db.execute('SELECT stock_code FROM latest_holding')})
                    for i in range(0,len(codes),10):
                        load('concept_member', stock_codes=codes[i:i+10])
            db.commit()
        # This extractor is the supplied original, unchanged byte for byte.
        result = extract(local, code, start, end)
        result['requested_alias'] = resolved.get('requested_alias')
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True, type=Path)
    parser.add_argument('--fund', required=True)
    parser.add_argument('--start'); parser.add_argument('--end')
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    try:
        reader = Reader(args.project, TOOL)
        with file_lock(reader.lock, deadline=time.time()+30):
            result = payload(reader, args.fund, args.start, args.end)
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
        print(json.dumps({'ok':True,'payload':str(args.output.resolve()),'fund':result['fund']['fund_code']},ensure_ascii=True))
        return 0
    except NeedData as need:
        print(json.dumps(need.payload,ensure_ascii=True)); return 3
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        print(json.dumps({'ok':False,'error':str(error)},ensure_ascii=True)); return 2


if __name__ == '__main__':
    raise SystemExit(main())
