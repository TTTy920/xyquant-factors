"""Provide authorized source rows to the unchanged original analysis and output code."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

PLUGIN=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(Path(__file__).resolve().parent),str(PLUGIN),str(PLUGIN/'shared')]
from inline_data import Reader,NeedData,file_lock
from xyquant_data import data_path
from openpyxl import Workbook
import pyarrow as pa
import pyarrow.parquet as pq
import analyze as original
from benchmarks import Benchmarks
from fund_data import DataStore,DataError,_calendar_date,_exact_date,_period_filter,_REPORT_ENDS,_industry_labels,security_key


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
        for kind,sheet in [('fund_catalog','全部基金'),('fund_master','Sheet1')]:
            values=[json.loads(r['values_json']) for r in result['rows'] if r['source']==kind]
            columns=self.reader.catalog['metadata_columns'][kind]
            path=self.work/(kind+'.xlsx');book=Workbook();ws=book.active;ws.title=sheet
            ws.append(columns)
            for row in values:
                ws.append([row.get(c) for c in columns])
                # Metadata strings are literal source cells, including strings beginning with '='.
                for cell in ws[ws.max_row]:
                    if isinstance(cell.value,str):cell.data_type='s'
            book.save(path);book.close();self.config[kind]=path
        super()._read_metadata()

    def holdings(self,initial_code,scope,date=None,as_of=None,before=None):
        if scope not in _REPORT_ENDS:raise DataError('披露范围应为 full 或 heavy。','invalid_scope')
        dates=self.reader.query(dataset=scope+'_dates',fund=initial_code)['rows']
        chosen=select_period(dates,scope,date,as_of,before)
        result=self.reader.query(dataset=scope+'_holdings',fund=initial_code,date=chosen)
        if not result['rows']:raise DataError('所选报告期的持仓记录缺失。','no_holdings')
        path=self.work/(scope+'.parquet');pq.write_table(pa.Table.from_pylist(result['rows']),path)
        self.config[scope+'_holdings']=path
        holding=super().holdings(initial_code,scope,date,as_of,before)
        if holding['period']!=chosen:raise DataError('报告期目录与持仓数据不一致。')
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


class QueriedBenchmarks(Benchmarks):
    def __init__(self,reader,store):
        super().__init__({})
        self.reader,self.store=reader,store
        self.online_supplied=True
        directory=reader.query(dataset='indices')['rows']
        self.covered={r['index_code'] for r in directory}
        for row in directory:
            for name in row['index_names']:self.register(row['index_code'],name,(),'equity')

    def snapshot(self,code,period):
        if code not in self.covered:return None
        dates=self.reader.query(dataset='index_dates',index_code=code)['rows']
        chosen=max((r['date'] for r in dates if r['date'][:7]==period[:7] and r['date']<=period),default=None)
        if chosen is None:return None
        value=self.reader.query(dataset='constituents',index_code=code,date=chosen)
        if not value['rows']:return None
        if any(r['date']!=chosen or r['index']!=code for r in value['rows']):raise DataError('指数成分快照不一致。')
        self.store.codes.update(r['wind_code'] for r in value['rows'])
        return {'date':chosen,'rows':value['rows'],'source':'xyquant','data_version':self.reader.version}

    def stock_names(self,period,codes,snapshot=None):
        return self.unique_names(snapshot['rows'],set(codes)) if snapshot else {}


def run(args):
    funds=Reader(args.project,'query_fund_holdings_data')
    indices=Reader(args.project,'query_index_allocation_data')
    funds.require_catalog();indices.require_catalog()
    root=data_path(args.project,('inputs','fund-holdings'),create=True)
    with file_lock(root/'.analysis.lock'),tempfile.TemporaryDirectory(prefix='.selected-',dir=root) as temporary:
        store=QueriedStore(funds,indices,args.fund,Path(temporary))
        # Original run/output and all five supplied scripts remain byte-for-byte unchanged.
        with patch.object(original,'read_config',return_value={}),patch.object(original,'DataStore',return_value=store),patch.object(original,'Benchmarks',side_effect=lambda *_:QueriedBenchmarks(indices,store)):
            return original.run(args)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=original.ACTIONS)
    parser.add_argument('--project',required=True,type=Path)
    parser.add_argument('--fund',required=True)
    parser.add_argument('--scope',choices=('full','heavy'))
    for option in ('date','start','as-of','benchmark'):parser.add_argument('--'+option)
    parser.add_argument('--out-dir',type=Path);parser.add_argument('--no-plot',action='store_true')
    args=parser.parse_args();args.config=None;args.index_pages=None
    if args.start and args.action!='changes':parser.error('--start 仅适用于 changes')
    try:
        result=run(args);original.output(args,result);return 0
    except NeedData as error:
        print(json.dumps(error.payload,ensure_ascii=False));return 3
    except (OSError,ValueError,KeyError,TypeError) as error:
        print(json.dumps({'status':'error','code':getattr(error,'code','data_error'),'message':str(error)},ensure_ascii=False));return 2

if __name__=='__main__':raise SystemExit(main())
