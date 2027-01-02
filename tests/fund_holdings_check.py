"""Run the shipped v2.0.4 analyzer against a full fixture and equivalent selected MCP rows."""
import argparse
from datetime import date
import json
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT/'plugins/xyquant/skills/fund-holdings-allocation-research'
sys.path.insert(0,str(SKILL/'scripts'))
import analyze
import xyquant_inputs as adapter
from xyquant_reader import select_period

FUND = '000001.OF'
SHARE = '000002.OF'
DAYS = ['2025-12-31','2026-06-30','2026-09-30']
STOCKS = ['600001.SH','00700.HK']
INDICES = ['000300.SH','000905.SH']


def build(root):
    records = []
    for code, flag in [(FUND,'是'),(SHARE,'否')]:
        records.append(dict(code=code,catalog=json.dumps(dict(name=code,initial_flag=flag)),
                            master=json.dumps(dict(initial_code=FUND)), conflict=False))
    release = dict(schema='fund-benchmark-v2',version='sample',valid_through='2026-12-31')
    job = dict(query=SHARE,metadata=records,release=release)
    adapter.prepare(root,job,SHARE)
    holdings, contracts, industry, stats, weights = [], [], [], [], []
    for n, (day, disclosed, pct) in enumerate(zip(DAYS,['20260330','20260828','20261028'],
                                                 [[.4,.6],[.6,.4],[.2,.1]])):
        stamp = date.fromisoformat(day)
        month = day[:7].replace('-','')
        index = INDICES[min(n,1)]
        if n < 2:
            contracts.append(dict(基金代码=FUND,开始日=date(2025+n,1,1),结束日=date(2025+n,12,31),
                是否初始='是',核定版行号=n,分期状态='历史',分项序号=1,基准原文=index,拆分状态='标准',
                类别='股票指数',原权重小数=1.,mapping_status='可定位',needs_review=False,resolved_code=index,
                分项原文=index,业绩基准代码=index,weight_name=index,明示币种=None,折算说明=None))
        for rank,(code,weight) in enumerate(zip(STOCKS,pct),1):
            holdings.append({'基金代码':FUND,'报告期':day.replace('-',''),'信息发布日期':disclosed,'股票代码':code,
                '序号':rank,'占股票总市值比例':weight,'占资产净值比例':weight*.9,'股票总仓位':.9,
                '持股数量(股)':100.,'市值(元)':200.})
            industry.append(dict(month=month,code=code,date=stamp,sw1=['银行','传媒'][rank-1]))
        for code in INDICES:
            stats.append(dict(index_code=code,date=stamp,month=month,n=2,weight_sum=100.,null_count=0,
                              source='sample',flagged=False))
            for stock in STOCKS:
                weights.append(dict(index_code=code,month=month,date=stamp,wind_code=stock,sec_name=stock,i_weight=50.))
    rows = dict(benchmarks=contracts,industry=industry,index_months=stats,index_weights=weights,
                full_holdings=holdings[:4],heavy_holdings=holdings)
    for name, items in rows.items():
        pq.write_table(pa.Table.from_pylist(items),root/(name+'.parquet'))

    class Fixture:
        def tables(self, names, **args):
            tables = {}
            if args['part']=='fund':
                assert args['fund']==FUND
                tables['benchmarks'] = pa.Table.from_pylist(contracts)
                scope = args['scope']
                if scope!='none':
                    tables[scope+'_holdings'] = pa.Table.from_pylist(rows[scope+'_holdings'])
                if args.get('index_code'):
                    tables['index_names'] = tables['benchmarks'].select(
                        ['resolved_code','mapping_status','needs_review','weight_name'])
            else:
                months = args['months'].split(',')
                codes = args.get('indices','').split(',')
                for key in ('industry','index_months','index_weights'):
                    table = pa.Table.from_pylist(rows[key])
                    selected = table.filter(pa.compute.is_in(table['month'],value_set=pa.array(months)))
                    if key=='index_weights':
                        tables['stock_names'] = selected.select(['month','date','wind_code','sec_name'])
                    if key!='industry':
                        selected = selected.filter(pa.compute.is_in(selected['index_code'],value_set=pa.array(codes)))
                    tables[key] = selected
            assert set(tables)==set(names)
            return tables
    fixture = Fixture()
    fixture.job = job
    return fixture


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = build(root)
        scenarios = [('resolve',{}), ('resolve',{'date':'2026-06-30'}), ('holdings',{}), ('profile',{}),
            ('compare',{}), ('compare',{'scope':'heavy'}), ('changes',{}), ('compare',{'date':'2025-12'}),
            ('compare',{'as_of':'2026-08-01'}), ('changes',{'start':'2025-12-31','date':'2026-06-30'}),
            ('history',{'start':'2025-12','date':'2026-12'}), ('history',{}), ('compare',{'benchmark':INDICES[0]})]
        for action, fields in scenarios:
            args = argparse.Namespace(**dict(dict(action=action,fund=SHARE,scope=None,start=None,date=None,
                                                   as_of=None,benchmark=None),**fields))
            expected = analyze.run(root,action,SHARE,args.date,args.start,args.scope,args.benchmark,args.as_of)
            with patch.object(adapter,'TemporaryDirectory',side_effect=lambda **kw:tempfile.TemporaryDirectory(dir=root,**kw)):
                result = adapter.run(args,source)
            assert result==expected, (action,fields)
            assert not list(root.glob('xyquant-fund-*'))
            assert result['status']=='ok'
            if action=='changes':
                assert result['equity_mix_changed'] and result['contract_changed']
            if action=='history':
                assert result['valid_count']==2
        dates = [{'报告期':'20260630','信息发布日期':'20260801'},{'报告期':'20260630','信息发布日期':'20260828'},
                 {'报告期':'20251231','信息发布日期':'20260330'}]
        assert select_period(dates,'full',as_of='2026-08-15')=='2025-12-31'
        assert select_period(dates,'full',as_of='2026-08-28')=='2026-06-30'
        for url,expiry in [('https://other.invalid',time.time()+60),('https://example.invalid',0)]:
            try:
                version = 'allocation-'+'a'*32
                grant = dict(url=url+'/factors/api/fund-inputs/'+version+'/values',ticket='x',expires_at=expiry)
                adapter.Source(dict(data_version=version,download=grant),'https://example.invalid')
            except ValueError:
                pass
            else:
                raise AssertionError('untrusted destination or expired grant')
        print(json.dumps(dict(passed=True,scenarios=len(scenarios))))


if __name__=='__main__':
    main()
