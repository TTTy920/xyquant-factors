"""End-to-end factor report contracts through the portable CLI."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from rotation import arguments,execute,export_result,normalize
from rotation_data import WorkbookData
from rotation_backtest import run_model
from test_data import fixture


class FactorReportTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.path=self.root/'source.xlsx'
        fixture(self.path,count=30)
        self.data=WorkbookData(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def args(self,*extra):
        return arguments(['factors','--start','2026-01-05','--end','2026-01-12',*extra])

    def test_five_groups_top6_annual_and_all_exported_evidence(self):
        r=normalize(execute(self.args('--fields','技术面排名'),self.data))
        factor=r['results'][0]
        self.assertEqual(factor['status'],'ok')
        self.assertEqual(len(factor['groups']),5)
        self.assertEqual(factor['top_label'],'TOP6')
        self.assertEqual(len(r['factor_summary']),6)
        self.assertEqual(len(r['factor_annual']),6)
        self.assertEqual(len(r['factor_monthly']),6)
        for row in r['factor_summary']:
            self.assertIn('portfolio_return_risk_ratio',row)
            self.assertIn('excess_daily_difference_compounded_return_drawdown_ratio',row)
            self.assertEqual(row['complete_months'],0)
            self.assertIsNone(row['monthly_excess_win_rate'])
        self.assertEqual([x['nav'] for x in factor['daily']],
                         [x['nav'] for x in factor['groups'][0]['daily']])
        for group in factor['groups']:
            self.assertTrue(all(h.get('industry_name') for h in group['holdings']))
            self.assertTrue(all(h.get('source_rows') for h in group['holdings']))
        self.assertTrue(all(h.get('industry_name') for h in factor['equal_weight']['holdings']))
        # A cached result from the prior delivery version must not leak removed data.
        for portfolio in [factor,factor['groups'][0],factor['equal_weight']]:
            portfolio['daily'][0]['turnover']=.123
        out=export_result(r,self.root/'results')
        self.assertEqual(len(pd.read_csv(out/'factor_summary.csv')),6)
        self.assertEqual(len(pd.read_csv(out/'factor_annual.csv')),6)
        self.assertEqual(len(pd.read_csv(out/'factor_monthly.csv')),6)
        for g in range(1,6):
            self.assertTrue((out/f'factor-01-G{g}-daily.csv').exists())
            self.assertTrue((out/f'factor-01-G{g}-holdings.csv').exists())
        loaded=json.loads((out/'result.json').read_text(encoding='utf-8'))
        exported=loaded['results'][0]
        for portfolio in [exported,*exported['groups'],exported['equal_weight']]:
            self.assertTrue(all('turnover' not in row for row in portfolio['daily']))
        daily_files=list(out.glob('*daily.csv'))
        self.assertGreaterEqual(len(daily_files),7)
        for path in daily_files:self.assertNotIn('turnover',pd.read_csv(path,nrows=1).columns)
        self.assertEqual(loaded['report_version'],'factor-study-v1')
        self.assertEqual(len(loaded['charts']),3)
        self.assertEqual(len(list(out.glob('*.png'))),3)
        self.assertEqual(len(list(out.glob('*.svg'))),3)
        self.assertEqual(len(pd.read_csv(out/'study_summary.csv')),10)
        self.assertEqual(len(pd.read_csv(out/'study_annual.csv')),10)
        self.assertTrue(Path(loaded['delivery']['report']).is_file())
        self.assertTrue(Path(loaded['delivery']['workbook']).is_file())

    def test_cli_custom_and_original_queries_include_full_comparisons(self):
        model={'mode':'custom','start':'2026-01-05','end':'2026-01-12',
               'factors':[{'source':'builtin','field':'技术面排名','direction':'lower','weight':1}],
               'top_n':5,'allocation':{'method':'equal'},'rebalance':'signal_dates'}
        config=self.root/'model.json'
        config.write_text(json.dumps(model),encoding='utf-8')
        for argv in [['backtest','--model',str(config)],
                     ['performance','--start','2026-01-05','--end','2026-01-12']]:
            result=execute(arguments(argv),self.data)
            self.assertEqual(len(result['groups']),5)
            self.assertTrue(result['evaluation_equal_weight'])
            self.assertTrue(result['study_version'])
            self.assertTrue(all(h.get('industry_name') for h in result['equal_weight']['holdings']))

    def test_all_model_paths_and_stored_performance_share_metric_exports(self):
        custom={'mode':'custom','start':'2026-01-05','end':'2026-01-12',
                'factors':[{'source':'builtin','field':'技术面排名','direction':'lower','weight':1}],
                'top_n':3,'allocation':{'method':'equal'},'rebalance':'workbook'}
        original={'mode':'original','start':custom['start'],'end':custom['end']}
        runs=[run_model(self.data,custom),run_model(self.data,original),
              self.data.strategy_performance(custom['start'],custom['end'])]
        for i,result in enumerate(runs):
            self.assertEqual(result['evaluation']['evaluation_version'],'monthly-metrics-v1')
            out=export_result(normalize(result),self.root/f'model-{i}')
            summary=pd.read_csv(out/'performance_summary.csv')
            self.assertEqual(list(summary['series']),['portfolio','benchmark','excess_daily_difference_compounded'])
            for key in ['annualized_return_252','annualized_volatility_252','max_drawdown',
                        'return_risk_ratio','return_drawdown_ratio','monthly_win_rate']:
                self.assertIn(key,summary.columns)
            self.assertTrue(summary['monthly_win_rate'].isna().all())
            self.assertEqual(len(pd.read_csv(out/'performance_annual.csv')),3)
            monthly=pd.read_csv(out/'performance_monthly.csv')
            self.assertEqual(list(monthly['month']),['2026-01'])
            self.assertFalse(monthly['complete'].iloc[0])
            loaded=json.loads((out/'result.json').read_text(encoding='utf-8'))
            self.assertEqual(len(loaded['charts']),2)

    def test_unexported_raw_factor_is_not_substituted(self):
        with self.assertRaisesRegex(ValueError,'未导出'):
            execute(self.args('--fields','SUE'),self.data)

    def test_reused_output_does_not_publish_stale_performance(self):
        first=export_result({'factor_summary':[{'factor':'old','portfolio':'G1','return':.5}]},self.root/'reports')
        second=export_result({'results':[{'field':'new','status':'unavailable','reason':'missing'}]},self.root/'reports')
        self.assertNotEqual(first,second)
        self.assertTrue((first/'factor_summary.csv').exists())
        self.assertFalse((second/'factor_summary.csv').exists())
        self.assertEqual(json.loads((second/'result.json').read_text(encoding='utf-8'))['results'][0]['status'],'unavailable')

    def test_customer_requires_direction_frequency_then_preserves_direction(self):
        rows=[]
        for day,g in self.data.signals.groupby('调仓日期'):
            for _,row in g.iterrows():
                rows.append({'date':str(day.date()),'available_date':str(day.date()),
                             'industry':row['行业代码'],'factor':'client_score','value':row['技术面排名']})
        path=self.root/'customer.csv'
        pd.DataFrame(rows).to_csv(path,index=False,encoding='utf-8-sig')
        extra=['--client-factors',str(path),'--fields','client_score']
        with self.assertRaisesRegex(ValueError,'方向和调仓频率'):
            execute(self.args(*extra),self.data)
        r=execute(self.args(*extra,'--direction','higher','--rebalance','workbook'),self.data)
        self.assertEqual(r['results'][0]['status'],'ok')
        first=[h for h in r['results'][0]['holdings'] if h['rebalance_date']=='2026-01-02']
        self.assertEqual([h['industry'] for h in first],[f'801{i:03d}.SI' for i in range(29,23,-1)])
        self.assertTrue(r['client_source']['sha256'])


if __name__=='__main__':
    unittest.main()
