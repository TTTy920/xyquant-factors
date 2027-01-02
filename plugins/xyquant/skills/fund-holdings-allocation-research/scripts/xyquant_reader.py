"""Compatibility with XYQuant raw queries. Never infer a historical mix from today's metadata."""
import json,re,sys,tempfile
from pathlib import Path
from collections import defaultdict
import pyarrow as pa
import pyarrow.parquet as pq
from fund_data import (DataStore,DataError,_calendar_date,_exact_date,_period_filter,_REPORT_ENDS,
                       _industry_labels,security_key,_text,_fund_key,_MASTER,_CATALOG)
from history import run_history
from allocation import profile,compare,changes
from basket import combine
from product_scope import guard_report, no_direct_holdings
from quality_controls import legacy_issue

def select_period(rows,scope,requested=None,as_of=None,before=None):
    """Select the required raw partition using the original disclosure/date conditions."""
    wanted=_period_filter(requested)
    cutoff=_exact_date(as_of,'披露截至日') if as_of else None
    previous=_exact_date(before,'比较期') if before else None
    groups=defaultdict(list)
    for row in rows:
        period=_calendar_date(row['报告期'])
        if period is None or (period.month,period.day) not in _REPORT_ENDS[scope]:continue
        if isinstance(wanted,tuple) and (period.year,period.month)!=wanted:continue
        if wanted is not None and not isinstance(wanted,tuple) and period!=wanted:continue
        if previous is not None and period>=previous:continue
        if cutoff is not None and period>cutoff:continue
        groups[period].append(_calendar_date(row['信息发布日期']))
    if cutoff is not None:
        groups={p:days for p,days in groups.items() if all(d is not None for d in days) and min(days)>=p and max(days)<=cutoff}
    if not groups:raise DataError('未找到符合报告期、披露时点和范围的持仓。','no_holdings')
    return max(groups).isoformat()


class QueriedStore(DataStore):
    def __init__(self,funds,indices,query,work):
        super().__init__({})
        self.reader,self.indices,self.query,self.work=funds,indices,query,work
        self.codes=set()

    def _read_metadata(self):
        if self.catalog is not None:return
        result=self.reader.query(dataset='funds',query=self.query)
        self.catalog,self.master={},{}
        for entry in result['rows']:
            kind=entry['source']
            if kind=='fund_catalog':
                target,primary,schema=self.catalog,'证券代码',_CATALOG
            elif kind=='fund_master':
                target,primary,schema=self.master,'基金代码',_MASTER
            else:continue
            raw=json.loads(entry['values_json'])
            key=_fund_key(raw.get(primary))
            if not key:continue
            row={k:_text(raw.get(col)) for k,col in schema.items()}
            if key in target and row!=target[key]:self.metadata_conflicts.add(key)
            else:target[key]=row

    def holdings(self,initial_code,scope,date=None,as_of=None,before=None):
        if scope not in _REPORT_ENDS:raise DataError('披露范围应为 full 或 heavy。','invalid_scope')
        dates=self.reader.query(dataset=scope+'_dates',fund=initial_code)['rows']
        chosen=select_period(dates,scope,date,as_of,before)
        result=self.reader.query(dataset=scope+'_holdings',fund=initial_code,date=chosen)
        if not result['rows']:raise DataError('所选报告期的持仓记录缺失。','no_holdings')
        if any(str(r['基金代码']).upper()!=initial_code or _calendar_date(r['报告期'])!=_calendar_date(chosen) for r in result['rows']):
            raise DataError('持仓明细与所选基金或报告期不一致。')
        path=self.work/(scope+chosen+'.parquet');pq.write_table(pa.Table.from_pylist(result['rows']),path)
        self.config[scope+'_holdings']=path
        holding=super().holdings(initial_code,scope,date,as_of,before)
        if holding['period']!=chosen:raise DataError('报告期目录与持仓数据不一致。')
        self.codes.clear()
        self.codes.update(holding['rows']['original_code'])
        self.codes.update(holding['rows']['code'])
        return holding

    def classifications(self,periods):
        available=self.indices.query(dataset='industry_dates')['rows']
        all_dates=[r['date'] for r in available]
        codes=set(self.codes)
        for code in list(codes):
            if code.endswith('.HK') and code[:-3].isdigit():
                stem=str(int(code[:-3]));codes.update(stem.zfill(n)+'.HK' for n in range(len(stem),6))
        codes=sorted(codes)
        result={}
        for period in periods:
            _exact_date(period,'行业快照日期')
            chosen=max((d for d in all_dates if d[:7]==period[:7] and d<=period),default=None)
            rows=[]
            if chosen:
                for start in range(0,len(codes),1000):
                    rows.extend(self.indices.query(dataset='industry',date=chosen,codes=codes[start:start+1000])['rows'])
            result[period]={'date':chosen,'labels':_industry_labels((r['wind_code'],r['sw1']) for r in rows)}
        return result



def online(args,funds,indices,folder):
    scope=args.scope or ('heavy' if args.action=='holdings' else 'full')
    if args.start and args.action not in ('changes','history'):raise DataError('起始日期只用于跨期。')
    if args.action in ('history','changes') and scope!='full':raise DataError('跨期分析使用完整持仓。')
    query=args.fund.strip()
    exchange=re.fullmatch(r'(15\d{4}\.SZ|5\d{5}\.SH)',query.upper())
    store=QueriedStore(funds,indices,query[:6]+'.OF' if exchange else query,folder)
    identity=store.resolve_fund(store.query)
    if exchange and 'ETF' not in identity['requested_name'].upper():raise DataError('无法核实该交易所代码对应的 ETF。')
    identity.pop('performance_benchmark',None)
    identity['user_query']=query
    code=identity['initial_code']
    c=args.benchmark.strip().upper() if args.benchmark else None
    if c and not re.fullmatch(r'[A-Z0-9_-]+\.[A-Z0-9]+',c):raise DataError('请提供完整指数代码。')
    if c and args.action in ('profile','holdings'):raise DataError('基金持仓和配置查询不使用比较指数。')
    common=dict(action=args.action,fund_identity=identity,source='XYQuant',analysis_version='2.0.4',
                data_version={'funds':funds.version,'indices':indices.version})
    common=guard_report(common,period=args.date,start=args.start)
    if common.get('status')=='lookthrough_required':return common
    why='当前在线数据未提供逐期基准及已核映射，无法确认该期权益组合。可指定比较指数。'
    selected={'source':'指定指数','ratios':{c:1.0},'components':[{'code':c,'equity_weight':1.0}]} if c else None
    if selected and c==identity.get('tracking_index_code') and identity.get('tracking_index_name'):
        selected['components'][0]['weight_index_name']=identity['tracking_index_name']
    if args.action=='resolve':
        if args.date:_period_filter(args.date)
        return dict(**common,status='ok' if c else 'needs_benchmark',reason=None if c else why,
                    period=args.date,benchmark_selection=selected)
    if args.action=='history' and not c:return dict(**common,status='needs_benchmark',reason=why)
    def calc(root,fund,h,override,action):
        period=h['period']
        rows=[]
        ref=None
        problem=legacy_issue(period,c) if c else None
        names={}
        if c and not problem:
            available=indices.query(dataset='index_dates',index_code=c)['rows']
            ref=max((r['date'] for r in available if r['date'][:7]==period[:7] and r['date']<=period),default=None)
            if ref:
                entries=indices.query(dataset='constituents',index_code=c,date=ref)['rows']
                if any(r['date']!=ref or r['index']!=c for r in entries):raise DataError('指数快照与请求不同。')
                members=[]
                for r in entries:
                    key=security_key(r['wind_code'])
                    if r.get('sec_name'):names[key]=r['sec_name']
                    members.append((key,r['i_weight']))
                comp=combine([(c,1)],{c:members},component_unit='fraction',snapshot_unit='percent')
                if comp['status']=='complete':
                    store.codes.update(comp['weights'])
                    rows=[dict(index=c,wind_code=k,sec_name=names.get(k),date=ref,i_weight=w*100,
                               has_nulls=bool(comp['warnings'])) for k,w in comp['weights'].items()]
                else:problem='，'.join(comp['warnings'])
            else:problem='指定指数缺少当月快照。'
        cls=store.classifications([period])[period]
        if not rows:
            fr=profile(h,cls,names)
            if action in ('holdings','profile'):return dict(status=fr['status'],fund=fr,reason=fr.get('reason'))
            return dict(status='benchmark_unavailable' if c else 'needs_benchmark',
                        reason=problem or why,fund=fr,benchmark_selection=selected)
        r=compare(h,cls,rows,names)
        r.update(benchmark_selection=selected,quality={'dates':{c:ref},'warnings':comp['warnings']})
        if r.get('benchmark'):r['benchmark'].update(index=c,components={c:1.0},snapshot_dates={c:ref})
        return r
    if args.action=='history':
        return {**common,**run_history(folder,store,identity,args.date,args.start,c,args.as_of,calc)}
    try:
        h=store.holdings(code,scope,args.date,args.as_of)
    except DataError as exc:
        if args.action not in ('holdings','profile'):raise
        return no_direct_holdings(common,args.date,scope,exc)
    now=calc(folder,identity,h,c,args.action)
    if args.action!='changes' or not c:return {**common,**now}
    old=calc(folder,identity,store.holdings(code,scope,args.start,args.as_of,h['period']),c,'compare')
    if old['status']!='ok' or now['status']!='ok':
        return dict(**common,status='unavailable',reason='至少一期缺少可比数据。',before=old,after=now)
    diff=changes(old,now)
    for k,v in (('before',old),('after',now)):
        diff[k].update(benchmark_selection=selected,quality=v['quality'])
    return {**common,**diff,'equity_mix_changed':False,'contract_changed':False}

def request(args):
    plugin=Path(__file__).resolve().parents[3]
    if not (plugin/'shared'/'inline_data.py').is_file():
        raise DataError('此接口需在 XYQuant 插件内运行。独立环境请使用已连接的基金分析服务。')
    sys.path[:0]=[str(plugin),str(plugin/'shared')]
    from inline_data import Reader,NeedData,file_lock
    from xyquant_data import data_path
    try:
        funds=Reader(args.project,'query_fund_holdings_data')
        indices=Reader(args.project,'query_index_allocation_data')
        funds.require_catalog();indices.require_catalog()
        root=data_path(args.project,('inputs','fund-holdings'),create=True)
        with file_lock(root/'.analysis.lock'),tempfile.TemporaryDirectory(prefix='.selected-',dir=root) as work:
            return online(args,funds,indices,Path(work))
    except NeedData as missing:
        return missing.payload
