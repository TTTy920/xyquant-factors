"""Independent arithmetic checks for annual and holding-period factor reports."""
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from rotation_evaluation import evaluate_result


def result_for(days, returns, benchmarks=None, signals=None, baseline=False, initial=False):
    days = list(pd.DatetimeIndex(days))
    benchmarks = benchmarks if benchmarks is not None else [0.] * len(days)
    daily = [{'date': d.strftime('%Y-%m-%d'), 'return': r, 'benchmark_return': b,
              'is_baseline': baseline and i == 0, 'transaction_cost': 0.}
             for i, (d, r, b) in enumerate(zip(days, returns, benchmarks))]
    return {'daily': daily, 'requested_start': days[1 if baseline else 0].strftime('%Y-%m-%d'),
            'requested_end': days[-1].strftime('%Y-%m-%d'),
            'first_signal': days[0].strftime('%Y-%m-%d'),
            'baseline_kind': 'initial_cash' if initial else 'previous_trading_close',
            'holdings': [{'rebalance_date': pd.Timestamp(d).strftime('%Y-%m-%d'), 'industry': 'A', 'target_weight': 1.}
                         for d in (signals if signals is not None else [days[0]])]}


class EvaluationTests(unittest.TestCase):
    def test_cross_year_first_day_and_cumulative_vs_compounded_excess(self):
        days = pd.to_datetime(['2025-12-30', '2025-12-31', '2026-01-02', '2026-01-05'])
        result = result_for(days, [99., .1, -.1, .2], [99., .02, -.03, .01], baseline=True)
        out = evaluate_result(result, days)
        self.assertEqual(out['overall']['portfolio']['return_observations'], 3)
        self.assertAlmostEqual(out['overall']['portfolio']['total_return'], 1.1 * .9 * 1.2 - 1)
        self.assertAlmostEqual(out['overall']['benchmark']['total_return'], 1.02 * .97 * 1.01 - 1)
        self.assertAlmostEqual(out['overall']['arithmetic_total_return_difference'], 1.1 * .9 * 1.2 - 1.02 * .97 * 1.01)
        self.assertAlmostEqual(out['overall']['excess_daily_difference_compounded']['total_return'], 1.08 * .93 * 1.19 - 1)
        by_year = {a['year']: a for a in out['annual']}
        self.assertAlmostEqual(by_year[2025]['portfolio']['total_return'], .1)
        self.assertAlmostEqual(by_year[2026]['portfolio']['total_return'], .08)
        self.assertAlmostEqual(by_year[2026]['portfolio']['max_drawdown'], .1)
        self.assertEqual(by_year[2026]['first_return_date'], '2026-01-02')

    def test_daily_wins_ties_volatility_and_zero_rate_sharpe(self):
        days = pd.bdate_range('2026-01-05', periods=4)
        r = [0., .1, -.1, .0]
        out = evaluate_result(result_for(days, r, [0., .1, -.2, .0], initial=True), days)['overall']
        self.assertEqual(out['portfolio']['return_observations'], 3)
        self.assertAlmostEqual(out['portfolio']['daily_win_rate'], 1 / 3)
        self.assertAlmostEqual(out['excess_daily_win_rate'], 1 / 3)
        self.assertAlmostEqual(out['portfolio']['annualized_volatility_252'], .1 * np.sqrt(252))
        self.assertAlmostEqual(out['portfolio']['sharpe_rf0'], 0.)
        self.assertAlmostEqual(out['portfolio']['max_drawdown'], .1)
        self.assertAlmostEqual(out['portfolio']['total_return'], -.01)

    def test_initial_fee_is_counted_but_zero_initialization_is_not(self):
        days = pd.bdate_range('2026-01-05', periods=2)
        result = result_for(days, [-.001, .1], initial=True)
        result['daily'][0]['transaction_cost'] = .001
        out = evaluate_result(result, days)['overall']
        self.assertEqual(out['portfolio']['return_observations'], 2)
        self.assertAlmostEqual(out['portfolio']['total_return'], .999 * 1.1 - 1)
        self.assertEqual(out['portfolio']['daily_win_rate'], .5)
        result['daily'][0].update({'transaction_cost': 0., 'return': 0.})
        out = evaluate_result(result, days)['overall']
        self.assertEqual(out['portfolio']['return_observations'], 1)
        self.assertAlmostEqual(out['portfolio']['total_return'], .1)

    def test_missing_benchmark_retains_portfolio_and_returns_no_excess(self):
        days = pd.bdate_range('2026-01-05', periods=3)
        result = result_for(days, [0., .1, -.05], [0., None, .02], initial=True)
        out = evaluate_result(result, days)['overall']
        self.assertAlmostEqual(out['portfolio']['total_return'], .045)
        self.assertIsNone(out['benchmark'])
        self.assertIsNone(out['excess_daily_difference_compounded'])
        self.assertIsNone(out['arithmetic_total_return_difference'])
        self.assertIsNone(out['excess_daily_win_rate'])
        self.assertTrue(out['benchmark_unavailable_reason'])

    def test_complete_holding_periods_and_unfinished_last_period(self):
        days = pd.bdate_range('2026-01-05', periods=6)
        result = result_for(days, [0., .1, -.1, 0., .2, .1],
                            [0., 0., 0., 0., .1, .1], signals=[days[0], days[2], days[4]], initial=True)
        out = evaluate_result(result, days)
        periods = out['holding_periods']
        self.assertEqual([p['complete'] for p in periods], [True, True, False])
        self.assertAlmostEqual(periods[0]['portfolio_return'], -.01)
        self.assertAlmostEqual(periods[1]['portfolio_return'], .2)
        self.assertEqual(periods[0]['last_return_date'], days[2].strftime('%Y-%m-%d'))
        self.assertEqual(out['overall']['complete_holding_periods'], 2)
        self.assertEqual(out['overall']['holding_period_win_rate'], .5)
        self.assertEqual(out['overall']['holding_period_excess_win_rate'], .5)
        self.assertEqual(out['overall']['relative_holding_period_observations'], 2)

    def test_left_truncated_period_never_counts_as_complete(self):
        calendar = pd.bdate_range('2026-01-05', periods=6)
        result = result_for(calendar[2:], [0., .1, .2, -.1],
                            signals=[calendar[0], calendar[4]], baseline=True)
        out = evaluate_result(result, calendar)
        self.assertEqual(out['overall']['complete_holding_periods'], 0)
        self.assertFalse(out['holding_periods'][0]['complete'])
        self.assertIn('报告起点截断持有期', out['holding_periods'][0]['incomplete_reasons'])

    def test_cross_year_holding_counts_only_in_overall(self):
        days = pd.to_datetime(['2025-12-30', '2025-12-31', '2026-01-02', '2026-01-05'])
        result = result_for(days, [0., .01, .01, .01], signals=[days[0], days[2]], initial=True)
        out = evaluate_result(result, days)
        self.assertEqual(out['overall']['complete_holding_periods'], 1)
        self.assertEqual([a['complete_holding_periods'] for a in out['annual']], [0, 0])

    def test_full_year_and_calendar_tail_partial_year(self):
        calendar = pd.bdate_range('2024-12-30', '2026-11-30')
        observed = calendar[(calendar >= '2024-12-31')]
        result = result_for(observed, [0.] * len(observed), baseline=True)
        out = evaluate_result(result, calendar)
        by_year = {a['year']: a for a in out['annual']}
        self.assertFalse(by_year[2025]['partial_year'])
        self.assertTrue(by_year[2026]['partial_year'])
        self.assertIsNone(by_year[2025]['portfolio']['sharpe_rf0'])
        result['requested_start'] = '2025-06-01'
        self.assertTrue(evaluate_result(result, calendar)['annual'][0]['partial_year'])

    def test_invalid_returns_and_missing_day_are_rejected(self):
        days = pd.bdate_range('2026-01-05', periods=3)
        for r in [-1., float('nan'), float('inf')]:
            with self.subTest(r=r):
                with self.assertRaises(ValueError):
                    evaluate_result(result_for(days, [0., r, .1], initial=True), days)
        result = result_for(days, [0., -.9, .1], [0., .2, .01], initial=True)
        with self.assertRaises(ValueError):
            evaluate_result(result, days)
        result = result_for(days, [0., .1, .1], initial=True)
        del result['daily'][1]
        with self.assertRaisesRegex(ValueError, '缺少区间内交易日'):
            evaluate_result(result, days)

    def test_no_market_return_observation_is_explicit(self):
        days = pd.to_datetime(['2026-01-05'])
        out = evaluate_result(result_for(days, [0.], initial=True), days)
        self.assertEqual(out['overall']['portfolio']['return_observations'], 0)
        self.assertIsNone(out['overall']['portfolio']['daily_win_rate'])
        self.assertEqual(out['annual'], [])
        self.assertFalse(out['holding_periods'][0]['complete'])


if __name__ == '__main__':
    unittest.main()
