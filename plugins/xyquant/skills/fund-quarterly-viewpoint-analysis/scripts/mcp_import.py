"""Validate inline MCP source pages and store them in the original local schema."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

from common import digest, dumps
from data_access import LocalData, add_roster
from manager_names import parse_managers
from text_cleaning import clean


def unwrap(value):
    if isinstance(value, str): value = json.loads(value)
    if isinstance(value, dict) and value.get('isError'): raise ValueError('MCP 返回错误，不能导入')
    if isinstance(value, dict) and 'structuredContent' in value: value = value['structuredContent']
    if isinstance(value, dict) and 'content' in value:
        texts = [x['text'] for x in value['content'] if x.get('type') == 'text']
        if len(texts) != 1: raise ValueError('MCP 响应不唯一')
        value = json.loads(texts[0])
    return value


def import_page(target, value):
    value = unwrap(value)
    if not isinstance(value, dict) or value.get('delivery') != 'inline' or value.get('dataset') not in ('catalog', 'funds', 'records'):
        raise ValueError('需要基金季报工具的直接取数响应')
    catalog = value.get('catalog', {}); version = value.get('version')
    if catalog.get('contract') != 'fund-quarterly-v1' or catalog.get('version') != version or not isinstance(version, str) or not re.fullmatch(r'fund-quarterly-[a-f0-9]{32}', version):
        raise ValueError('数据契约或版本不符')
    periods = catalog.get('periods')
    if not isinstance(periods, list) or not periods or any(not isinstance(p, str) or not re.fullmatch(r'[0-9]{4}-(03-31|06-30|09-30|12-31)', p) for p in periods) or sorted(set(periods)) != periods or catalog.get('latest_period') != periods[-1]:
        raise ValueError('报告期目录无效')
    rows = value.get('rows', [])
    checked = []
    if value['dataset'] != 'catalog':
        offset, total, returned = (value.get(k) for k in ('offset', 'total', 'returned_rows'))
        if any(type(x) is not int or x < 0 for x in (offset, total, returned)) or not isinstance(rows, list) or returned != len(rows):
            raise ValueError('分页数量无效')
        expected_next = offset + returned if offset + returned < total else None
        if value.get('next_offset') != expected_next or (expected_next is not None and returned == 0):
            raise ValueError('分页不连续')
        selection = value.get('selection')
        qid = hashlib.sha256(json.dumps(selection, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        if value.get('query_id') != qid: raise ValueError('查询范围校验失败')
    for row in rows:
        if not isinstance(row, dict) or any(k not in row for k in ('code', 'name', 'established', 'investment_type', 'manager_original', 'fund_type')):
            raise ValueError('基金基础字段不完整')
        if value['dataset'] == 'records':
            text, status, note = clean(row.get('raw_text'))
            th = digest(text) if text else None
            if row.get('entire_text') is not True or row.get('clean_text') != text or row.get('text_hash') != th or row.get('data_status') != status or row.get('cleaning_note') != note:
                raise ValueError('原文完整性、清洗结果或哈希不符')
            if row.get('period') not in periods or row.get('record_id') != row['code'] + '_' + row['period'] or row.get('data_version') != version:
                raise ValueError('记录ID、报告期或版本不符')
            names = parse_managers(row.get('period_manager_list'))
            if row.get('period_managers') != names or row.get('manager_count') != len(names):
                raise ValueError('季度经理名单不符')
            if row.get('source_file') != catalog.get('source_file') or row.get('source_sheet') != catalog.get('source_sheet') or any(not isinstance(row.get(k), str) or not re.fullmatch(r'[A-Z]+[1-9][0-9]*', row[k]) for k in ('source_cell', 'manager_source_cell')):
                raise ValueError('来源坐标不符')
            raw = json.dumps(row['raw_text'], ensure_ascii=False)
            checked.append((row, text, th, raw, digest(raw)))
    target = Path(target)
    data = LocalData(target, create=not target.exists())
    try:
        existing = data.meta('data_version')
        if existing not in (None, version): raise ValueError('本地库为其他数据版本；请使用新版本的数据目录，保留已有研究结果')
        if existing is None and data.db.execute('SELECT count(*) FROM records').fetchone()[0]:
            raise ValueError('不能把 MCP 数据混入已有离线库')
        data.db.execute('CREATE TABLE IF NOT EXISTS mcp_pages(query_id TEXT, offset INTEGER, returned INTEGER, total INTEGER, payload_hash TEXT, selection TEXT, PRIMARY KEY(query_id,offset))')
        data.db.execute('CREATE TABLE IF NOT EXISTS mcp_nearest(code TEXT,period TEXT,nearest TEXT,PRIMARY KEY(code,period))')
        with data.db:
            data.setmeta('data_version', version); data.setmeta('dataset_id', version); data.setmeta('test_only', '0')
            data.setmeta('mcp_catalog', json.dumps(catalog, ensure_ascii=False))
            data.setmeta('mcp_periods', json.dumps(periods)); data.setmeta('mcp_total_funds', catalog['funds'])
            for row in rows:
                values = tuple(row[k] for k in ('code', 'name', 'established', 'investment_type', 'manager_original', 'fund_type'))
                previous = data.db.execute('SELECT * FROM funds WHERE code=?', (row['code'],)).fetchone()
                if previous and tuple(previous) != values: raise ValueError('同一版本的基金信息不一致')
                data.db.execute('INSERT OR IGNORE INTO funds VALUES(?,?,?,?,?,?)', values)
            for row, text, th, raw, rh in checked:
                previous = data.db.execute('SELECT text_hash,raw_hash FROM records WHERE record_id=?', (row['record_id'],)).fetchone()
                if previous:
                    if tuple(previous) != (th, rh): raise ValueError('同一版本的原文不一致')
                    continue
                if text: data.db.execute('INSERT OR IGNORE INTO texts VALUES(?,?)', (th, text))
                data.db.execute('INSERT OR IGNORE INTO raw_values VALUES(?,?)', (rh, raw))
                data.db.execute('INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?,?)',
                    (row['record_id'], row['code'], row['period'], th, rh, row['data_status'],
                     row['source_file'], row['source_sheet'], row['source_cell'], row['cleaning_note']))
                add_roster(data, row['record_id'], row['code'], row['period'], row['period_manager_list'],
                           row['source_file'], row['source_sheet'], row['manager_source_cell'], version)
                if 'nearest_valid_period' in row:
                    data.db.execute('INSERT OR REPLACE INTO mcp_nearest VALUES(?,?,?)', (row['code'], row['period'], row['nearest_valid_period']))
            for item in value.get('nearest_valid_periods', []):
                data.db.execute('INSERT OR REPLACE INTO mcp_nearest VALUES(?,?,?)', (item['code'], item['period'], item['nearest_valid_period']))
            if value['dataset'] != 'catalog':
                ph = digest(rows)
                previous = data.db.execute('SELECT returned,total,payload_hash FROM mcp_pages WHERE query_id=? AND offset=?', (qid, offset)).fetchone()
                if previous and tuple(previous) != (returned, total, ph): raise ValueError('已导入页面与本次响应不一致')
                data.db.execute('INSERT OR IGNORE INTO mcp_pages VALUES(?,?,?,?,?,?)', (qid, offset, returned, total, ph, json.dumps(selection, ensure_ascii=False)))
        return dict(status='imported', version=version, imported_rows=len(rows), database=str(target.resolve()),
                    query_id=value.get('query_id'), next_request=value.get('next_request'))
    finally:
        data.close()


def check_scope(target, query_id):
    data = LocalData(target)
    try:
        rows = data.db.execute('SELECT * FROM mcp_pages WHERE query_id=? ORDER BY offset', (query_id,)).fetchall()
        if not rows: raise ValueError('尚未导入该查询范围')
        expected = 0; total = rows[0]['total']
        for row in rows:
            if row['total'] != total or row['offset'] != expected: raise ValueError('分页尚未连续取全')
            expected += row['returned']
        if expected != total: raise ValueError('分页尚未取全，请继续 next_request')
        return dict(status='complete', query_id=query_id, total=total, selection=json.loads(rows[0]['selection']))
    finally:
        data.close()


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db', required=True); p.add_argument('--input', help='MCP response JSON, or - for stdin')
    p.add_argument('--check', metavar='QUERY_ID')
    a = p.parse_args()
    try:
        if bool(a.input) == bool(a.check): raise ValueError('请选择 --input 或 --check')
        result = check_scope(a.db, a.check) if a.check else import_page(a.db, json.load(sys.stdin) if a.input == '-' else json.loads(Path(a.input).read_text(encoding='utf-8')))
        print(dumps(result))
    except (ValueError, KeyError, TypeError) as error:
        print(str(error), file=sys.stderr); sys.exit(1)
