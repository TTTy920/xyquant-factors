"""Whole-pool benchmark and dual-comparison study invariants."""
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from rotation_backtest import run_model
from rotation_study import run_portfolio_study, study_rows
from rotation_factor_report import run_factor_study, evaluation_rows
from rotation_data import WorkbookData
from test_data import fixture
from test_quantile_backtest import sample, cfg


def top_config(**changes):
    config = cfg()
    config.pop('group_selection')
    config['top_n'] = 5
    config.update(changes)
    return config


class FullStudyTests(unittest.TestCase):
    def test_top_unchanged_groups_partition_equal_uses_all_and_dual_comparisons(self):
        data = sample()
        config = top_config()
        original = run_model(data, config)
        result = run_portfolio_study(data, config)
        self.assertEqual(result['daily'], original['daily'])
        self.assertEqual(result['holdings'], original['holdings'])
        self.assertEqual(len(result['groups']), 5)
        equal = result['equal_weight']
        for day in {h['rebalance_date'] for h in equal['holdings']}:
            rows = [h for h in equal['holdings'] if h['rebalance_date'] == day]
            self.assertEqual(len(rows), 30)
            self.assertTrue(all(abs(h['target_weight'] - 1/30) < 1e-15 for h in rows))
            grouped = [h['industry'] for g in result['groups'] for h in g['holdings'] if h['rebalance_date'] == day]
            self.assertEqual(set(grouped), {h['industry'] for h in rows})
            self.assertEqual(len(grouped), len(set(grouped)))
        ret = np.array([r['return'] for r in result['daily']])[1:]
        eret = np.array([r['return'] for r in equal['daily']])[1:]
        expected = np.prod(1 + ret - eret) - 1
        actual = result['evaluation_equal_weight']['overall']['excess_daily_difference_compounded']['total_return']
        self.assertAlmostEqual(actual, expected)
        summary, annual, monthly = study_rows(result)
        self.assertEqual(len(summary), 10)
        self.assertEqual(len(annual), 20)
        self.assertEqual(len(monthly), 20)
        self.assertEqual({r['series_key'] for r in summary},
                         {'G1','G2','G3','G4','G5','top','equal_weight','benchmark_800r','excess_equal_weight','excess_800r'})
        self.assertTrue(all('return_drawdown_ratio' in r and 'monthly_win_rate' in r for r in summary))

    def test_equal_nav_is_segment_equal_holdings_then_reset_and_costs_are_consistent(self):
        data = sample(10)
        result = run_portfolio_study(data, top_config(top_n=3))
        equal = result['equal_weight']
        days = sorted(pd.Timestamp(x) for x in {h['rebalance_date'] for h in equal['holdings']})
        expected = pd.Series(index=data.prices.index, dtype=float)
        capital = 1.
        for i, day in enumerate(days):
            end = days[i+1] if i+1 < len(days) else data.prices.index[-1]
            segment = data.prices.loc[day:end].div(data.prices.loc[day]).mean(axis=1) * capital
            expected.loc[segment.index] = segment
            capital = segment.iloc[-1]
        np.testing.assert_allclose(expected, [r['period_nav'] for r in equal['daily']], rtol=1e-13)
        with_cost = run_portfolio_study(data, top_config(top_n=3, fee_bps=10))['equal_weight']
        self.assertTrue(all('turnover' not in row for row in with_cost['daily']))
        self.assertAlmostEqual(with_cost['daily'][0]['return'], -.001)
        second = days[1]
        drift = data.prices.loc[second] / data.prices.loc[days[0]]
        traded_fraction = (drift / drift.sum() - .1).abs().sum()
        observed = next(r for r in with_cost['daily'] if r['date'] == str(second.date()))
        nav_before = .999 * drift.mean()
        self.assertAlmostEqual(observed['transaction_cost'], nav_before * traded_fraction * .001)
        self.assertLess(with_cost['daily'][-1]['period_nav'], equal['daily'][-1]['period_nav'])

    def test_dynamic_pool_never_uses_future_or_price_only_candidates(self):
        data = sample(10)
        first = data.signals['调仓日期'].min()
        data.signals = data.signals[~((data.signals['调仓日期'] == first) & (data.signals['行业代码'] == 'I009'))]
        data.prices['PRICE_ONLY'] = 100.
        result = run_portfolio_study(data, top_config(top_n=3))
        for day, rows in pd.DataFrame(result['equal_weight']['holdings']).groupby('rebalance_date'):
            size = 9 if day == str(first.date()) else 10
            self.assertEqual(len(rows), size)
            self.assertNotIn('PRICE_ONLY', rows['industry'].tolist())
            self.assertTrue(np.allclose(rows['target_weight'], 1/size))
            if size == 9:
                self.assertNotIn('I009', rows['industry'].tolist())

    def test_period_start_preserves_equal_weight_drift_and_excludes_prior_initial_cost(self):
        data = sample(10)
        result = run_portfolio_study(data, top_config(top_n=3, start='2026-01-06', fee_bps=10))
        equal = result['equal_weight']
        self.assertEqual(equal['baseline_close'], '2026-01-05')
        self.assertEqual(equal['baseline_kind'], 'previous_trading_close')
        expected = ((data.prices.loc['2026-01-06']/data.prices.loc['2026-01-02']).mean() /
                    (data.prices.loc['2026-01-05']/data.prices.loc['2026-01-02']).mean()-1)
        first = next(r for r in equal['daily'] if r['date']=='2026-01-06')
        self.assertAlmostEqual(first['return'], expected)
        self.assertEqual(first['transaction_cost'], 0.)
        self.assertAlmostEqual(equal['daily'][0]['period_nav'], 1.)

    def test_monthly_win_comparisons_use_their_own_benchmarks(self):
        data = sample(10)
        days = pd.bdate_range('2025-12-29', '2026-03-02')
        data.prices = pd.DataFrame({code:100*(1+.002*(i+1))**np.arange(len(days))
                                    for i,code in enumerate(data.prices)},index=days)
        data.nav = pd.DataFrame({'中证800R':1.001**np.arange(len(days))},index=days)
        data.signals['技术面排名'] = data.signals['行业代码'].map(lambda c:int(c[1:])+1)
        result = run_portfolio_study(data, top_config(top_n=3,end='2026-03-02'))
        summary = {r['series_key']:r for r in study_rows(result)[0]}
        self.assertEqual(summary['top']['monthly_win_rate'], 1.)
        self.assertEqual(summary['excess_800r']['monthly_win_rate'], 1.)
        self.assertEqual(summary['excess_equal_weight']['monthly_win_rate'], 0.)
        self.assertEqual(summary['excess_equal_weight']['complete_months'], 2)
        monthly = [r for r in study_rows(result)[2] if r['series_key']=='excess_equal_weight' and r['complete']]
        self.assertEqual(len(monthly),2)
        self.assertTrue(all(not r['win'] for r in monthly))

    def test_small_pool_keeps_valid_top_equal_and_honest_group_unavailability(self):
        result = run_portfolio_study(sample(3), top_config(top_n=2))
        self.assertEqual(result['grouping_status'], 'unavailable')
        self.assertIn('不足5', result['grouping_unavailable_reason'])
        self.assertEqual(result['groups'], [])
        self.assertTrue(result['equal_weight']['daily'])
        self.assertEqual(len(study_rows(result)[0]), 5)

    def test_missing_800_keeps_equal_comparison_and_marks_800_unavailable(self):
        data = sample(10)
        data.nav = pd.DataFrame(index=data.nav.index)
        result = run_portfolio_study(data, top_config(top_n=3))
        summary = {row['series_key']: row for row in study_rows(result)[0]}
        self.assertEqual(summary['excess_equal_weight']['status'], 'ok')
        self.assertEqual(summary['benchmark_800r']['status'], 'unavailable')
        self.assertIsNone(summary['excess_800r']['annualized_return_252'])
        self.assertNotIn('中证800R', str(result['evaluation_equal_weight']['definitions']))

    def test_original_top_preserved_and_derived_groups_use_composite_rank(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'source.xlsx'
            fixture(path, count=30)
            data = WorkbookData(path)
            config = {'mode':'original','start':'2026-01-05','end':'2026-01-12'}
            result = run_portfolio_study(data, config)
            self.assertEqual(result['daily'], run_model(data, config)['daily'])
            self.assertEqual(result['top_label'], '行业轮动策略')
            self.assertEqual(result['groups'][0]['model']['factors'][0]['field'], '综合排名')
            self.assertEqual(result['equal_weight']['baseline_close'], result['baseline_close'])

    def test_factor_study_preserves_six_portfolio_legacy_tables_and_new_components(self):
        result = run_factor_study(sample(), '技术面排名', '2025-12-29', '2026-01-13')
        self.assertEqual(result['top_label'], 'TOP6')
        self.assertEqual(len(evaluation_rows([result])[0]), 6)
        self.assertTrue(result['equal_weight'])
        self.assertEqual(len(study_rows(result)[0]), 10)


if __name__ == '__main__':
    unittest.main()
