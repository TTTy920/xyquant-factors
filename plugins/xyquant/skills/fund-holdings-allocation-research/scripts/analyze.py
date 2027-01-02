"""Dated fund-industry analysis. Data are selected by report month, never by the current benchmark."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import re
import sys

import pandas as pd
import pyarrow.parquet as pq
from allocation import profile, compare, changes
from contract import contract, weights, key, release, UNVERIFIED
from fund_data import DataStore, DataError, _period_filter, _exact_date
from history import run_history
from output import output
from product_scope import guard_report, no_direct_holdings

ACTIONS=('resolve','holdings','profile','compare','changes','history')

DEFAULT = Path(__file__).resolve().parents[2]/'data'

def identity(root, query):
    cfg=json.loads((root/'funds.json').read_text('utf-8'))
    # Published snapshots never follow absolute paths from another machine.
    config={}
    for k in ('full_holdings','heavy_holdings'):
        p=(root/cfg[k]).resolve()
        if not p.is_relative_to(root.resolve()):raise DataError('持仓路径超出数据批次目录。','missing_data_source')
        config[k]=p
    store=DataStore(config)
    meta=pq.read_table(root/'fund_meta.parquet').to_pylist()
    store.catalog={r['code']:json.loads(r['catalog']) for r in meta if r['catalog']!='null'}
    store.master={r['code']:json.loads(r['master']) for r in meta if r['master']!='null'}
    store.metadata_conflicts={r['code'] for r in meta if r['conflict']}
    token=query.strip().upper()
    # Exchange tickers refer to a single ETF share class only if the fund catalogue confirms it.
    if re.fullmatch(r'(15\d{4}\.SZ|5\d{5}\.SH)',token) and token not in store.catalog and token not in store.master:
        of=token[:6]+'.OF'
        if 'ETF' in (store.catalog.get(of,{}).get('name') or '').upper():
            token=of
    fund=store.resolve_fund(token)
    fund['user_query']=query
    fund.pop('performance_benchmark',None)
    return store,fund

def taxonomy(root,period):
    mon=period[:7].replace('-','')
    tab=pq.read_table(root/'industry.parquet', filters=[('month','=',mon)]).to_pandas()
    tab=tab[tab.date.astype(str)<=period]
    if tab.empty:return None
    if tab.code.duplicated().any():raise DataError('行业快照含证券冲突，请核实。')
    labels=tab.set_index('code').sw1.dropna().to_dict()
    # Two historical temporary HK codes with inconsistent identities between vendors.
    for m,c in UNVERIFIED:
        if mon==m:labels.pop(c,None)
    return {'labels':labels,'date':str(tab.date.max())}

def limited_contract(root,code,when):
    import datetime
    day=datetime.date.fromisoformat(when)
    if day>release(root)[1]:return None
    t=pq.read_table(root/'benchmarks.parquet',columns=['开始日','结束日','基准原文','核定版行号','分期状态'],
        filters=[('基金代码','=',code),('是否初始','=','是')]).to_pandas()
    t=t[t.开始日.le(day)&(t.结束日.isna()|t.结束日.ge(day))]
    if (t.empty or t.核定版行号.nunique()!=1 or not t.分期状态.isin(['历史','现行']).all()
            or t.基准原文.nunique(dropna=False)!=1 or pd.isna(t.基准原文.iloc[0])
            or not str(t.基准原文.iloc[0]).strip()):return None
    return {'raw':t.基准原文.iloc[0],'effective_from':str(t.开始日.iloc[0]),
            'effective_to':str(t.结束日.iloc[0]) if pd.notna(t.结束日.iloc[0]) else None}

def resolve(root,code,period,override):
    try:
        return dict(status='ok',period=period,benchmark_selection=contract(root,code,period,override))
    except DataError as exc:
        return dict(status=exc.code,period=period,reason=str(exc),contract_context=limited_contract(root,code,period))

def observation(root, fund, holding, override, action):
    period=holding['period']
    if action=='resolve':
        return resolve(root,fund['initial_code'],period,override)
    cls=taxonomy(root,period)
    mon=period[:7].replace('-','')
    # Only accept unique names observed for the same security in this month.
    wanted=set(holding['rows'].code)
    frame=pq.read_table(root/'index_weights.parquet',columns=['wind_code','sec_name','date'],
                        filters=[('month','=',mon)]).to_pandas()
    frame=frame[frame.date.astype(str)<=period].dropna().drop_duplicates(['wind_code','sec_name'])
    frame['k']=frame.wind_code.map(key)
    frame=frame[frame.k.isin(wanted)&frame.sec_name.str.strip().ne('')].drop_duplicates(['k','sec_name'])
    names_at_date=frame.loc[~frame.k.duplicated(keep=False)].set_index('k').sec_name.to_dict()
    for m,bad in UNVERIFIED:
        if m==mon:names_at_date.pop(bad,None)
    if action in ('holdings','profile'):
        report=profile(holding,cls,names_at_date)
        return {'status':report['status'],'fund':report,'reason':report.get('reason')}
    picked=None
    try:
        picked=contract(root,fund['initial_code'],period,override)
        # A client-specified comparison stays fixed. Keep any verified contract purely as background.
        if override and (root/'benchmarks.parquet').is_file():
            picked['display_contract']=limited_contract(root,fund['initial_code'],period)
            if override == fund.get('tracking_index_code') and fund.get('tracking_index_name'):
                picked['components'][0].setdefault('weight_index_name', fund['tracking_index_name'])
        rows,names,meta=weights(root,period,picked,(cls or {}).get('labels'))
        for c in wanted:
            if c not in names_at_date:names.pop(c,None)
        names.update(names_at_date)
        if rows is None:
            return dict(status='benchmark_unavailable',reason='，'.join(meta['warnings']),
                        fund=profile(holding,cls,names_at_date),benchmark_selection=picked,quality=meta)
    except DataError as exc:
        return dict(status=exc.code,reason=str(exc),benchmark_selection=picked,fund=profile(holding,cls,names_at_date),
                    contract_context=limited_contract(root,fund['initial_code'],period) if not picked and not override else None)
    for mon,c in UNVERIFIED:
        if period[:7].replace('-','')==mon:names.pop(c,None)
    if meta['warnings']:
        for row in rows:row['has_nulls']=True
    report=compare(holding,cls,rows,names)
    report.update(quality=meta,benchmark_selection=picked)
    if report['benchmark']:
        report['benchmark'].update(index=override or '业绩基准权益组合',components=picked['ratios'],
                                   snapshot_dates=meta['dates'])
    return report

def run(root,action,query,when=None,start=None,scope=None,override=None,as_of=None):
    root=Path(root)
    if action not in ACTIONS:raise DataError('不支持的查询动作。','invalid_action')
    if start and action not in ('changes','history'):raise DataError('只有两期或多期比较使用起始日期。')
    if override is not None and (not override.strip() or action in ('holdings','profile')):
        raise DataError('请在相对基准比较中指定有效的指数代码。','invalid_benchmark')
    scope=scope or ('heavy' if action=='holdings' else 'full')
    if scope not in ('heavy','full') or (action in ('changes','history') and scope!='full'):
        raise DataError('跨期偏离变化使用半年报或年报完整持仓。','invalid_scope')
    for v in (when,start):
        if v is not None:_period_filter(v)
    if as_of:_exact_date(as_of,'披露截至日')
    if override:
        override=override.strip().upper()
        if not re.fullmatch(r'[A-Z0-9_-]+\.[A-Z0-9]+',override):
            raise DataError('请使用含市场后缀的完整指数代码。','invalid_benchmark')
    manifest,_=release(root)
    store,fund=identity(root,query)
    base={'action':action,'fund_identity':fund,'data_version':manifest['version'],'as_of':as_of,
          'analysis_version':'2.0.4'}
    base=guard_report(base,period=when,start=start)
    if base.get('status')=='lookthrough_required':return base
    code=fund['initial_code']
    if action=='history':
        return {**base,**run_history(root,store,fund,when,start,override,as_of,observation)}
    if action=='resolve' and when and len(when)==10:
        if as_of and as_of<when:raise DataError('所选基准日期晚于查询截至日。','invalid_date')
        return {**base,**resolve(root,code,when,override)}
    try:
        h=store.holdings(code,scope,date=when,as_of=as_of)
    except DataError as exc:
        if action not in ('holdings','profile'):raise
        return no_direct_holdings(base,when,scope,exc)
    curr=observation(root,fund,h,override,action)
    if action!='changes':
        return {**base,**curr}
    try:
        h0=store.holdings(code,scope,date=start,as_of=as_of,before=h['period'])
    except DataError as exc:
        return {**base,'status':'unavailable','reason':str(exc),
                'before':{'period':start,'status':exc.code,'reason':str(exc)},'after':curr}
    prev=observation(root,fund,h0,override,action)
    if prev['status']!='ok' or curr['status']!='ok':
        return {**base,'status':'unavailable','reason':'至少一期无法完成比较，详见两期状态。','before':prev,'after':curr}
    result=changes(prev,curr)
    for k,row in [('before',prev),('after',curr)]:
        result[k]['benchmark_selection']=row['benchmark_selection']
        result[k]['quality']=row['quality']
    result['contract_changed']=prev['benchmark_selection'].get('raw')!=curr['benchmark_selection'].get('raw')
    result['equity_mix_changed']=prev['benchmark_selection']['ratios']!=curr['benchmark_selection']['ratios']
    return {**base,**result}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=ACTIONS)
    p.add_argument('--fund',required=True)
    for arg in ('date','start','as-of','benchmark'):p.add_argument('--'+arg)
    p.add_argument('--scope',choices=['full','heavy'])
    p.add_argument('--data',type=Path,default=DEFAULT)
    p.add_argument('--out-dir',type=Path)
    p.add_argument('--no-plot',action='store_true')
    args=p.parse_args()
    try:
        report=run(args.data,args.action,args.fund,args.date,args.start,args.scope,args.benchmark,args.as_of)
        output(report,args.out_dir,args.no_plot)
    except (DataError,ValueError,OSError,KeyError) as e:
        print(json.dumps({'status':getattr(e,'code','error'),'reason':str(e)},ensure_ascii=False))
        return 2
    return 0

if __name__=='__main__':sys.exit(main())
