"""Independent return arithmetic and complete-month denominator checks."""
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from rotation_evaluation import evaluate_result


def result_for(days, returns=None, benchmarks=None):
    days = pd.DatetimeIndex(days)
    returns = np.zeros(len(days)) if returns is None else returns
    benchmarks = np.zeros(len(days)) if benchmarks is None else benchmarks
    return {'daily': [{'date': d, 'return': r, 'benchmark_return': b}
                      for d, r, b in zip(days, returns, benchmarks)],
            'requested_start': days.min(), 'requested_end': days.max(),
            'baseline_kind': 'previous_trading_close'}


class MonthlyMetricsTests(unittest.TestCase):
    def test_month_boundary_preserves_first_return_and_continuous_compounding(self):
        calendar = pd.bdate_range('2025-12-01', '2026-03-02')
        days = calendar[(calendar >= '2025-12-31') & (calendar < '2026-03-01')]
        returns = np.zeros(len(days))
        returns[days.get_loc('2026-01-01')] = .1
        returns[days.get_loc('2026-02-02')] = -.1
        result = result_for(days, returns)
        result['daily'][0]['is_baseline'] = True
        result['requested_start'] = pd.Timestamp('2026-01-01')
        out = evaluate_result(result, calendar)
        self.assertEqual(out['evaluation_version'], 'monthly-metrics-v1')
        self.assertEqual([m['month'] for m in out['monthly']], ['2026-01', '2026-02'])
        self.assertEqual([m['complete'] for m in out['monthly']], [True, True])
        self.assertEqual(out['monthly'][0]['first_return_date'], '2026-01-01')
        self.assertAlmostEqual(out['monthly'][0]['portfolio_return'], .1)
        self.assertAlmostEqual(out['monthly'][1]['portfolio_return'], -.1)
        self.assertAlmostEqual(out['overall']['portfolio']['total_return'], -.01)
        self.assertEqual(out['overall']['complete_months'], 2)
        self.assertEqual(out['overall']['portfolio_monthly_win_rate'], .5)
        self.assertEqual(out['holding_periods'], [])

    def test_partial_first_and_last_months_do_not_enter_win_denominator(self):
        calendar = pd.bdate_range('2025-12-31', '2026-04-01')
        days = calendar[(calendar >= '2026-01-15') & (calendar <= '2026-03-13')]
        out = evaluate_result(result_for(days, [.001] * len(days)), calendar)
        self.assertEqual([m['complete'] for m in out['monthly']], [False, True, False])
        self.assertEqual([m['absolute_win'] for m in out['monthly']], [None, True, None])
        self.assertEqual(out['monthly'][0]['first_return_date'], '2026-01-15')
        self.assertEqual(out['monthly'][-1]['last_return_date'], '2026-03-13')
        self.assertTrue(out['monthly'][0]['incomplete_reasons'])
        self.assertEqual(out['overall']['complete_months'], 1)
        self.assertEqual(out['overall']['portfolio_monthly_win_rate'], 1.)

    def test_visible_calendar_start_does_not_guess_missing_holiday(self):
        calendar = pd.bdate_range('2026-01-02', '2026-01-30')
        out = evaluate_result(result_for(calendar), calendar)
        self.assertFalse(out['monthly'][0]['complete'])
        self.assertIn('行情日历未确认月初边界', out['monthly'][0]['incomplete_reasons'])
        self.assertEqual(out['overall']['complete_months'], 0)
        self.assertIsNone(out['overall']['portfolio_monthly_win_rate'])
        calendar = pd.bdate_range('2026-01-01', '2026-01-29')
        out = evaluate_result(result_for(calendar), calendar)
        self.assertIn('行情日历未确认月末边界', out['monthly'][0]['incomplete_reasons'])

    def test_initial_month_and_year_stay_partial_with_or_without_initial_fee(self):
        calendar = pd.bdate_range('2025-12-31', '2027-01-04')
        days = calendar[calendar.year == 2026]
        january_days = sum(days.month == 1)
        result = result_for(days)
        result.update(baseline_kind='initial_cash', first_signal=days[0])
        out = evaluate_result(result, calendar)
        self.assertFalse(out['monthly'][0]['complete'])
        self.assertEqual(out['monthly'][0]['return_observations'], january_days - 1)
        self.assertTrue(out['annual'][0]['partial_year'])
        self.assertEqual(out['overall']['complete_months'], 11)
        result['daily'][0].update({'return': -.001, 'transaction_cost': .001})
        out = evaluate_result(result, calendar)
        self.assertFalse(out['monthly'][0]['complete'])
        self.assertTrue(out['monthly'][1]['complete'])
        self.assertEqual(out['monthly'][0]['return_observations'], january_days)
        self.assertAlmostEqual(out['monthly'][0]['portfolio_return'], -.001)
        self.assertAlmostEqual(out['annual'][0]['portfolio']['total_return'], -.001)
        self.assertAlmostEqual(out['overall']['portfolio']['total_return'], -.001)
        self.assertIsNone(out['monthly'][0]['absolute_win'])
        self.assertIsNone(out['monthly'][0]['relative_win'])
        self.assertTrue(out['annual'][0]['partial_year'])
        self.assertEqual(out['overall']['complete_months'], 11)
        self.assertEqual(out['overall']['relative_month_observations'], 11)
        self.assertEqual(out['overall']['portfolio_monthly_win_rate'], 0.)

    def test_relative_month_winner_uses_actual_month_returns_not_daily_difference_path(self):
        calendar = pd.bdate_range('2025-12-31', '2026-02-02')
        days = calendar[calendar.month == 1]
        returns, benchmarks = np.zeros(len(days)), np.zeros(len(days))
        returns[:2], benchmarks[:2] = [.7, -.15], [.5, 0.]
        out = evaluate_result(result_for(days, returns, benchmarks), calendar)
        month = out['monthly'][0]
        self.assertAlmostEqual(month['portfolio_return'], .445)
        self.assertAlmostEqual(month['benchmark_return'], .5)
        self.assertAlmostEqual(month['arithmetic_total_return_difference'], -.055)
        self.assertAlmostEqual(month['daily_difference_compounded_return'], .02)
        self.assertFalse(month['relative_win'])
        self.assertEqual(out['overall']['monthly_excess_win_rate'], 0.)
        self.assertEqual(out['overall']['relative_month_observations'], 1)

    def test_zero_and_relative_ties_are_not_wins(self):
        calendar = pd.bdate_range('2025-12-31', '2026-02-02')
        days = calendar[calendar.month == 1]
        out = evaluate_result(result_for(days), calendar)
        month = out['monthly'][0]
        self.assertFalse(month['absolute_win'])
        self.assertFalse(month['benchmark_win'])
        self.assertFalse(month['relative_win'])
        for key in ['portfolio_monthly_win_rate', 'benchmark_monthly_win_rate', 'monthly_excess_win_rate']:
            self.assertEqual(out['overall'][key], 0.)

    def test_both_ratios_use_compound_annualized_return_for_all_three_paths(self):
        days = pd.bdate_range('2026-01-05', periods=4)
        returns = np.array([.02, -.01, .03, -.02])
        benchmarks = np.array([.003, -.004, .005, -.006])
        out = evaluate_result(result_for(days, returns, benchmarks), days)
        for scope in [out['overall'], out['annual'][0]]:
            for key, r in [('portfolio', returns), ('benchmark', benchmarks),
                           ('excess_daily_difference_compounded', returns - benchmarks)]:
                with self.subTest(key=key):
                    annualized = np.prod(1 + r) ** (252 / len(r)) - 1
                    volatility = np.std(r, ddof=1) * np.sqrt(252)
                    path = np.r_[1., np.cumprod(1 + r)]
                    drawdown = 1 - min(path / np.maximum.accumulate(path))
                    self.assertAlmostEqual(scope[key]['return_risk_ratio'], annualized / volatility)
                    self.assertAlmostEqual(scope[key]['return_drawdown_ratio'], annualized / drawdown)
                    self.assertNotAlmostEqual(scope[key]['return_risk_ratio'], scope[key]['sharpe_rf0'])

    def test_zero_denominators_single_observation_and_negative_returns(self):
        days = pd.bdate_range('2026-01-05', periods=3)
        out = evaluate_result(result_for(days, [.001] * 3), days)['overall']['portfolio']
        self.assertIsNone(out['return_risk_ratio'])
        self.assertIsNone(out['return_drawdown_ratio'])
        out = evaluate_result(result_for(days, [-.001] * 3), days)['overall']['portfolio']
        self.assertIsNone(out['return_risk_ratio'])
        self.assertLess(out['return_drawdown_ratio'], 0)
        out = evaluate_result(result_for(days[:1], [-.01]), days)['overall']['portfolio']
        self.assertIsNone(out['return_risk_ratio'])
        self.assertAlmostEqual(out['return_drawdown_ratio'], (.99 ** 252 - 1) / .01)
        out = evaluate_result(result_for(days[:2], [.1, -.2]), days)['overall']['portfolio']
        self.assertLess(out['return_risk_ratio'], 0)
        self.assertLess(out['return_drawdown_ratio'], 0)

    def test_annual_monthly_denominators_use_only_months_in_that_year(self):
        calendar = pd.bdate_range('2025-11-28', '2026-03-02')
        days = calendar[(calendar >= '2025-12-01') & (calendar <= '2026-02-13')]
        returns = [.001 if d.month != 1 else -.001 for d in days]
        out = evaluate_result(result_for(days, returns), calendar)
        years = {row['year']: row for row in out['annual']}
        self.assertEqual(out['overall']['complete_months'], 2)
        self.assertEqual(out['overall']['portfolio_monthly_win_rate'], .5)
        self.assertEqual(years[2025]['complete_months'], 1)
        self.assertEqual(years[2025]['relative_month_observations'], 1)
        self.assertEqual(years[2025]['portfolio_monthly_win_rate'], 1.)
        self.assertEqual(years[2026]['complete_months'], 1)
        self.assertEqual(years[2026]['relative_month_observations'], 1)
        self.assertEqual(years[2026]['portfolio_monthly_win_rate'], 0.)

    def test_missing_benchmark_retains_absolute_months_and_relative_denominator(self):
        calendar = pd.bdate_range('2025-12-31', '2026-03-02')
        days = calendar[(calendar >= '2026-01-01') & (calendar < '2026-03-01')]
        benchmarks = np.full(len(days), .001)
        benchmarks[0] = np.nan
        out = evaluate_result(result_for(days, [.002] * len(days), benchmarks), calendar)
        self.assertIsNone(out['overall']['benchmark'])
        self.assertEqual(out['overall']['complete_months'], 2)
        self.assertEqual(out['overall']['benchmark_month_observations'], 1)
        self.assertEqual(out['overall']['relative_month_observations'], 1)
        self.assertEqual(out['overall']['portfolio_monthly_win_rate'], 1.)
        self.assertEqual(out['overall']['benchmark_monthly_win_rate'], 1.)
        self.assertEqual(out['overall']['monthly_excess_win_rate'], 1.)
        first, second = out['monthly']
        self.assertTrue(first['complete'])
        self.assertGreater(first['portfolio_return'], 0)
        self.assertIsNone(first['benchmark_return'])
        self.assertIsNone(first['daily_difference_compounded_return'])
        self.assertIsNone(first['relative_win'])
        self.assertTrue(first['benchmark_unavailable_reason'])
        self.assertTrue(second['relative_win'])


if __name__ == '__main__':
    unittest.main()
