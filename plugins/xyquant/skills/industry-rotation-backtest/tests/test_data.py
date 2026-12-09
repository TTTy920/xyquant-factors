"""Workbook query invariants, including timing and refusal on inconsistent evidence."""
import copy
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import openpyxl
import numpy as np
import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from rotation_data import WorkbookData, DIMS, SUBFACTORS


def fixture(path, corrupt=False, duplicate=False, early_missing=False, count=8):
    wb=openpyxl.Workbook()
    wb.remove(wb.active)
    signal=wb.create_sheet('底层信号')
    cols=['调仓日期','行业代码','行业名称','综合排名','持仓权重',*DIMS,
          *[c for c in SUBFACTORS if c not in DIMS],'基本面分组']
    signal.append(cols)
    codes=[f'801{i:03d}.SI' for i in range(count)]
    names=[f'行业{i}' for i in range(count)]
    for day in [datetime(2026,1,2),datetime(2026,1,9)]:
        for i in range(count):
            row={'调仓日期':day,'行业代码':codes[i],'行业名称':names[i],
                 '综合排名':i+1,'持仓权重':1/6 if i<6 else 0,'基本面分组':'有迹可循'}
            row.update({c:i+1 for c in DIMS+SUBFACTORS})
            if early_missing and day.day==2:
                for c in ['资金流排名','窄基ETF资金流排名','机构资金流向排名']:
                    row[c]=None
            if corrupt and day.day==9 and i==0:
                row['持仓权重']=0.9
            signal.append([row[c] for c in cols])
    if duplicate:
        signal.append([cell.value for cell in signal[2]])
    nav=wb.create_sheet('策略净值')
    nav.append(['date','行业轮动策略','中证800R','轮动策略超额'])
    dates=[datetime(2026,1,d) for d in [2,5,6,7,8,9,12]]
    for i,day in enumerate(dates):
        nav.append([day,1.1**i,1.02**i,1.08**i])
    prices=wb.create_sheet('附_行业指数走势')
    prices.append(['date',*codes,'801230.SI'])
    for i,day in enumerate(dates):
        prices.append([day,*([100*1.1**i]*(count+1))])
    holding=wb.create_sheet('历史持仓')
    holding.append(['调仓日期',*names])
    for day in [dates[0],dates[-2]]:
        holding.append([day,*([1/6]*6),*([0]*(count-6))])
    wb.save(path)


class DataTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/'test.xlsx'
        fixture(self.path)
        self.data=WorkbookData(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def test_audit_and_metadata(self):
        self.assertTrue(self.data.audit()['passed'])
        metadata=self.data.metadata()
        self.assertEqual(metadata['price_only_industries'],['801230.SI'])
        self.assertEqual(metadata['factor_availability']['资金流排名']['direction'],'lower')
        self.assertFalse(metadata['supports']['raw_factor_values'])

    def test_signal_and_return_timing(self):
        signal=self.data.views('2026-01-09')
        ret=self.data.views('2026-01-09',basis='return')
        self.assertEqual(signal['items'][0]['signal_date'],'2026-01-09')
        self.assertEqual(ret['items'][0]['signal_date'],'2026-01-02')
        period=self.data.views('2026-01-05','2026-01-09')
        self.assertEqual([x['signal_date'] for x in period['items']],['2026-01-02','2026-01-09'])
        self.assertTrue(period['items'][0]['carried_into_period'])

    def test_outside_coverage_and_year_required(self):
        with self.assertRaises(ValueError):
            self.data.views('01-09')
        with self.assertRaises(ValueError):
            self.data.views('2026-01-01')
        with self.assertRaises(ValueError):
            self.data.views('2026-01-13')
        with self.assertRaises(ValueError):
            self.data.views('2026-01-02',basis='return')

    def test_price_only_comprehensive_not_fabricated(self):
        self.assertEqual(self.data.resolve('综合',allow_prices=True),'801230.SI')
        with self.assertRaises(ValueError):
            self.data.history('综合')

    def test_history_includes_initial_state_and_unheld(self):
        h=self.data.history('行业7','2026-01-05','2026-01-09')
        self.assertEqual(h['count'],2)
        self.assertEqual(h['held_signal_count'],0)
        self.assertTrue(h['items'][0]['沿用至期间起点'])
        self.assertEqual(self.data.history('行业7',held_only=True)['count'],0)

    def test_explanation_is_mechanism_and_relative_evidence(self):
        e=self.data.explain('2026-01-09','行业7')
        self.assertTrue(e['validation']['passed'])
        r=e['items'][0]
        self.assertFalse(r['selected'])
        self.assertGreater(r['cutoff_comparison']['primary_mean_gap_positive_is_weaker'],0)
        self.assertEqual(r['cutoff_comparison']['first_different_sort_key'],'三维均值')
        self.assertEqual(r['record']['来源行号'],17)
        self.assertTrue(r['mechanisms_and_evidence'][0]['mechanism'])
        self.assertEqual(e['explanation_guidance']['version'],'logic-first-v1')
        self.assertTrue(all(row['model_logic_if_favorable'] for row in r['mechanisms_and_evidence'] if row['rank'] is not None))

    def test_inconsistent_workbook_returns_records_but_refuses_reason(self):
        fixture(self.path,corrupt=True)
        d=WorkbookData(self.path)
        self.assertFalse(d.audit()['passed'])
        self.assertFalse(d.views('2026-01-09')['items'][0]['validation']['passed'])
        with self.assertRaises(ValueError):
            d.explain('2026-01-09')

    def _edit_latest(self, changes, history_changes=None):
        wb=openpyxl.load_workbook(self.path)
        ws=wb['底层信号']
        headers={c.value:c.column for c in ws[1]}
        for industry, values in changes.items():
            for field,value in values.items():
                ws.cell((ws.max_row-1)//2+2+industry,headers[field],value)
        for industry,weight in (history_changes or {}).items():
            wb['历史持仓'].cell(3,industry+2,weight)
        wb.save(self.path)
        return WorkbookData(self.path)

    def test_tail_order_failure_preserves_verified_configuration_explanation(self):
        fixture(self.path,count=10)
        d=self._edit_latest({8:{'综合排名':10},9:{'综合排名':9}})
        e=d.explain('2026-01-09')
        a=e['validation']
        self.assertFalse(a['passed'])
        self.assertFalse(a['full_order_passed'])
        self.assertTrue(a['portfolio_passed'])
        self.assertTrue(a['explanation_allowed'])
        self.assertTrue(a['boundary_order_passed'])
        self.assertEqual({r['行业名称'] for r in a['rank_mismatches']},{'行业8','行业9'})
        self.assertTrue(d.audit()['portfolio_passed'])
        self.assertEqual(len([r for r in e['items'] if r['selected']]),6)
        self.assertGreater(e['items'][-1]['cutoff_comparison']['primary_mean_gap_positive_is_weaker'],0)

    def test_forged_boundary_and_consistent_holdings_still_blocked(self):
        d=self._edit_latest({5:{'综合排名':7,'持仓权重':0},6:{'综合排名':6,'持仓权重':1/6,'宏观效应排名':6}},
                            {5:0,6:1/6})
        a=d.views('2026-01-09')['items'][0]['validation']
        self.assertFalse(a['selection_passed'])
        self.assertTrue(a['holdings_passed'])
        self.assertTrue(a['weights_passed'])
        with self.assertRaisesRegex(ValueError,'配置决策校验失败'):
            d.explain('2026-01-09')

    def test_wrong_weights_even_when_history_agrees_are_blocked(self):
        d=self._edit_latest({0:{'持仓权重':.2},1:{'持仓权重':1/3-.2}},
                            {0:.2,1:1/3-.2})
        a=d.views('2026-01-09')['items'][0]['validation']
        self.assertTrue(a['selection_passed'])
        self.assertTrue(a['holdings_passed'])
        self.assertFalse(a['weights_passed'])
        with self.assertRaises(ValueError):
            d.explain('2026-01-09')

    def test_history_mismatch_alone_blocks_configuration_explanation(self):
        d=self._edit_latest({}, {0:.2})
        a=d.views('2026-01-09')['items'][0]['validation']
        self.assertTrue(a['selection_passed'])
        self.assertTrue(a['weights_passed'])
        self.assertFalse(a['holdings_passed'])
        with self.assertRaises(ValueError):
            d.explain('2026-01-09')

    def test_unique_but_invalid_rank_permutation_is_blocked(self):
        for invalid in [8.5,9]:
            with self.subTest(invalid=invalid):
                d=self._edit_latest({7:{'综合排名':invalid}})
                self.assertFalse(d.views('2026-01-09')['items'][0]['validation']['structure_passed'])
                with self.assertRaises(ValueError):
                    d.explain('2026-01-09')

    def test_internal_selection_order_does_not_certify_wrong_boundary(self):
        d=self._edit_latest({0:{'综合排名':6},5:{'综合排名':1}})
        e=d.explain('2026-01-09')
        self.assertTrue(e['validation']['portfolio_passed'])
        self.assertFalse(e['validation']['boundary_order_passed'])
        self.assertFalse(e['selection_boundary']['boundary_order_verified'])
        self.assertTrue(all(not r['cutoff_comparison']['boundary_order_verified'] for r in e['items']))

    def test_numerical_tie_is_not_narrated_as_economic_advantage(self):
        a=pd.Series({'三维均值':.3,'四维均值':.5,'二维均值':.3,'基本面排名':3,'资金流排名':3,'综合排名':5})
        b=pd.Series({'三维均值':.3+1e-16,'四维均值':.4,'二维均值':.3,'基本面排名':3,'资金流排名':3,'综合排名':6})
        comparison=WorkbookData._compare_sort_keys(a,b)
        self.assertEqual(comparison['first_different_sort_key'],'四维均值')
        self.assertTrue(comparison['numerical_tie_at_earlier_key'])
        self.assertFalse(comparison['pair_order_verified'])

    def test_numerical_tie_can_have_verified_later_key(self):
        a=pd.Series({'三维均值':.3,'四维均值':.4,'二维均值':.3,'基本面排名':3,'资金流排名':3,'综合排名':5})
        b=pd.Series({'三维均值':.3+1e-16,'四维均值':.5,'二维均值':.3,'基本面排名':3,'资金流排名':3,'综合排名':6})
        comparison=WorkbookData._compare_sort_keys(a,b)
        self.assertEqual(comparison['first_different_sort_key'],'四维均值')
        self.assertTrue(comparison['pair_order_verified'])

    def test_duplicate_signal_rejected(self):
        fixture(self.path,duplicate=True)
        with self.assertRaises(ValueError):
            WorkbookData(self.path)

    def test_early_missing_dimension_is_not_zero(self):
        fixture(self.path,early_missing=True)
        d=WorkbookData(self.path)
        self.assertTrue(d.audit()['passed'])
        self.assertEqual(d.metadata()['factor_availability']['资金流排名']['first'],'2026-01-09')
        r=d.explain('2026-01-02','行业0')['items'][0]
        self.assertEqual(r['available_primary_dimensions'],2)
        self.assertIsNone(r['record']['资金流排名'])
        flow=next(row for row in r['mechanisms_and_evidence'] if row['field']=='资金流排名')
        self.assertIsNone(flow['model_logic_if_favorable'])

    def test_period_performance_includes_first_day_return(self):
        p=self.data.strategy_performance('2026-01-05','2026-01-06')
        self.assertEqual(p['baseline_close'],'2026-01-02')
        self.assertAlmostEqual(p['strategy']['total_return'],0.21)
        self.assertAlmostEqual(p['daily_compounded_excess']['total_return'],1.08**2-1)
        self.assertAlmostEqual(p['arithmetic_excess'],1.1**2-1.02**2)
        self.assertEqual(p['strategy']['return_observations'],2)
        self.assertTrue(p['exported_excess_validation']['passed'])
        self.assertTrue(p['daily'][0]['is_baseline'])
        self.assertEqual(p['daily'][0]['period_nav'],1.)
        self.assertAlmostEqual(p['daily'][-1]['period_nav']-1,p['strategy']['total_return'])
        self.assertAlmostEqual(p['daily'][-1]['benchmark_nav']-1,p['benchmark']['total_return'])


if __name__=='__main__':
    unittest.main()
