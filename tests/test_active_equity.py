"""Scoped query materialization preserves the original portrait calculations."""
import importlib.util
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from active_equity_fixtures import create

ROOT=Path(__file__).resolve().parents[1]
SCRIPTS=ROOT/'plugins/xyquant/skills/active-equity-fund-visuals/scripts'
spec=importlib.util.spec_from_file_location('portrait_query_fixture',SCRIPTS/'query_payload.py')
qp=importlib.util.module_from_spec(spec);spec.loader.exec_module(qp)
from extract_fund import lookup,extract


class LocalSource:
    """Test-only raw records, independent of the remote query implementation."""
    def __init__(self,path,root):
        self.path,self.root=path,root;self.calls=[]
        with closing(sqlite3.connect(path)) as db:
            datasets={}
            for table in qp.TABLES:
                cols=list(db.execute('pragma table_info('+table+')'))
                datasets[table]=dict(columns=[r[1] for r in cols],types=[r[2] for r in cols],
                                    primary_key=[r[1] for r in sorted(cols,key=lambda r:r[5]) if r[5]])
            self.catalog=dict(datasets=datasets,metadata={k:json.loads(v) for k,v in db.execute('select key,value from metadata') if k!='classification_path'})
    def require_catalog(self):pass
    def query(self,dataset,**args):
        self.calls.append((dataset,args))
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory=sqlite3.Row
            fund,alias=lookup(db,args['fund']) if 'fund' in args else (None,None)
            code=fund['fund_code'] if fund else None
            if dataset=='fund':return dict(rows=[fund],resolved_fund=code,requested_alias=alias)
            if dataset in ('peer_members','peer_nav_endpoints'):
                group=db.execute('select peer_group from annual where fund_code=? and year=?',(code,args['year'])).fetchone()[0]
                members=[dict(r) for r in db.execute('select fund_code,year,peer_group from annual where year=? and peer_group=?',(args['year'],group))]
                if dataset=='peer_members':return dict(rows=members)
                base=db.execute('select max(date) from market_calendar where date<?',(args['start'],)).fetchone()[0]
                points={}
                for row in members:
                    for first,order in ((base or args['start'],'ASC'),(args['start'],'DESC')):
                        r=db.execute('select * from daily_nav where fund_code=? and date between ? and ? order by date '+order+' limit 1',(row['fund_code'],first,args['end'])).fetchone()
                        if r:points[(r['fund_code'],r['date'])]=dict(r)
                return dict(rows=list(points.values()))
            rows=[dict(r) for r in db.execute('select * from '+dataset)]
            if code:rows=[r for r in rows if r.get('fund_code')==code]
            if args.get('stock_codes'):rows=[r for r in rows if r['stock_code'] in args['stock_codes']]
            if args.get('start') or args.get('end'):
                column={'annual':'year','monthly':'month','scenario_month':'month','daily_nav':'date','market_calendar':'date','benchmark_daily':'date'}.get(dataset,'report_date')
                lower=args.get('start','0001-01-01');upper=args.get('end','9999-12-31')
                if column=='year':lower,upper=int(lower[:4]),int(upper[:4])
                elif column=='month':lower,upper=lower[:7],upper[:7]
                if dataset=='market_calendar':lower=max((r['date'] for r in rows if r['date']<lower),default=lower)
                rows=[r for r in rows if lower<=r[column]<=upper]
            if dataset=='market_calendar':rows.sort(key=lambda r:r['date'])
            return dict(rows=rows)


class PortraitTests(unittest.TestCase):
    def test_original_results_alias_custom_ranks_and_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'source.sqlite';create(source)
            reader=LocalSource(source,root)
            for identifier,start,end in [('900009',None,None),('900001','2026-01-03','2026-01-05'),
                                         ('900001',None,'2026-01-05'),('900001','2028-01-01','2028-12-31')]:
                with self.subTest(identifier=identifier,start=start,end=end):
                    wanted=extract(source,identifier,start,end)
                    actual=qp.payload(reader,identifier,start,end)
                    self.assertEqual(actual,wanted)
                    self.assertFalse(list(root.glob('portrait-*')))
            result=qp.payload(reader,'900009','2026-01-01','2026-01-05')
            self.assertEqual(result['requested_alias'],'900009.OF')
            self.assertEqual(result['annual'][0]['peer_rank'],2)
            self.assertEqual(result['annual'][0]['peer_count'],3)
            self.assertAlmostEqual(result['annual'][0]['peer_median'],.2)
            self.assertIsNone(result['rotation'][0]['stock_score'])
            self.assertIn(('peer_members',{'fund':'900001.OF','year':2026}),reader.calls)

    def test_missing_query_never_leaves_partial_database_or_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'source.sqlite';create(source);reader=LocalSource(source,root)
            original=reader.query
            def missing(dataset,**args):
                if dataset=='monthly':raise qp.NeedData({'tool':qp.TOOL,'arguments':dict(dataset=dataset,**args)})
                return original(dataset,**args)
            reader.query=missing
            with self.assertRaises(qp.NeedData):qp.payload(reader,'900001')
            self.assertFalse(list(root.glob('portrait-*')))
            with self.assertRaises(ValueError):qp.payload(reader,'900001','2026-02-01','2026-01-01')


if __name__=='__main__':unittest.main()
