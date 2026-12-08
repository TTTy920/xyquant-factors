import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import pandas as pd
from inline_fixtures import ROOT,PLUGIN,initialize,response,finish
from queried_allocation import QueriedAllocation
from test_index_allocation import engine


class IndexQueryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.project=Path(self.tmp.name);self.reader=initialize(self.project,'query_index_allocation_data')
        self.original=engine()
        codes={'A':'000001.SZ','B':'000002.SZ','C':'000003.SZ','D':'000004.SZ'}
        for frame in (self.original._members,self.original._industry_input):frame['wind_code']=frame['wind_code'].map(codes)
        copy=self.original._members.copy();copy['index']='000905.SH'
        self.original._members=pd.concat([self.original._members,copy],ignore_index=True)
        self.original.mapping['indices']=[{'index_code':'000905.SH','index_name':'中证500'}]

    def provider(self,q):
        e=self.original;dataset=q['dataset'];meta={};date_column=None
        if dataset=='indices':
            rows=[{'index_code':k,'index_names':e.names(k),'snapshot_count':len(v),
                   'first_snapshot':str(v[0].date()),'last_snapshot':str(v[-1].date())} for k,v in e.coverage().items()]
            cols=list(rows[0])
        elif dataset=='etf_mapping':
            rows=e.mapping['etfs'];cols=list(rows[0]);meta={'mapping_evidence_date':None}
        elif dataset=='index_dates':rows=[{'date':str(v.date())} for v in e.coverage()[q['index_code']]];cols=['date']
        elif dataset=='industry_dates':
            d=e.industry();rows=[{'date':str(v.date())} for v in sorted(d['date'].unique())];cols=['date']
            meta={'sw1_values':list(d['sw1'].dropna().unique())}
        elif dataset=='constituents':
            rows=e._members.loc[e._members['index']==q['index_code']].to_dict('records');cols=list(e._members.columns);date_column='date'
        elif dataset=='industry':
            d=e._industry_input;e.industry();d=d[d['wind_code'].isin(q['codes'])]
            rows=d.to_dict('records');cols=list(d.columns);date_column='date'
        else:raise AssertionError(dataset)
        return response(q,rows,cols,date_column=date_column,**meta)

    def test_every_action_matches_original_with_month_gaps_and_contributions(self):
        cases=[('search',{'query':'沪深300'}),('status',{}),('status',{'index':'000300.SH'}),
               ('snapshot',{'index':'000300.SH','date':'2026-01'}),
               ('compare',{'index':'000300.SH','start':'2026-01','end':'2026-02','sector':'电子'}),
               ('compare_indices',{'base':'000300.SH','comparison':'000905.SH'}),
               ('history',{'index':'000300.SH','sector':'电子','start':'2026-01','end':'2026-05'}),
               ('snapshot',{'index':'000300.SH','date':'2026-02','classification_mode':'previous_month'})]
        for action,args in cases:
            actual,requests=finish(lambda:getattr(QueriedAllocation(self.reader),action)(**args),self.reader,self.provider)
            self.assertEqual(actual,getattr(self.original,action)(**args),(action,args))
            self.assertNotIn('bundle',{r['dataset'] for r in requests})
            for q in requests:
                if q['dataset']=='constituents':self.assertIn('date',q)
                if q['dataset']=='industry':self.assertIn('codes',q)

    def test_cli_delivers_original_plot_and_json(self):
        args={'index':'000300.SH'}
        finish(lambda:QueriedAllocation(self.reader).snapshot(**args),self.reader,self.provider)
        result=subprocess.run([sys.executable,'-B','-X','utf8',str(PLUGIN/'skills/etf-index-allocation-research/scripts/analyze.py'),
             'snapshot','--project',str(self.project),'--params',json.dumps(args)],capture_output=True,encoding='utf-8',timeout=90)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        value=json.loads(result.stdout);self.assertTrue(value['ok'])
        self.assertEqual(value['result'],self.original.snapshot(**args))
        self.assertEqual(Path(value['images'][0]).read_bytes()[:8],b'\x89PNG\r\n\x1a\n')
        self.assertEqual(json.loads(Path(value['json_path']).read_bytes()),value['result'])

    def test_absent_industry_is_valid_zero_and_missing_month_is_not_filled(self):
        self.original._industry_input.loc[len(self.original._industry_input)]=['2026-01-31','999999.SZ','煤炭']
        result,_=finish(lambda:QueriedAllocation(self.reader).history('000300.SH','煤炭',start='2026-01',end='2026-04'),self.reader,self.provider)
        self.assertEqual([r['weight'] for r in result['points']],[0.,0.,None,0.])
