"""Grouping invariants: exhaustive partitions, timing and honest input boundaries."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from rotation_backtest import run_model


def sample(count=30):
    days = pd.bdate_range('2025-12-29', periods=12)
    codes = [f'I{i:03d}' for i in range(count)]
    prices = pd.DataFrame({code: 100 * (1 + .002 * (i + 1)) ** np.arange(len(days))
                           for i, code in enumerate(codes)}, index=days)
    rows = []
    for shift, day in zip([0, 3, 7], days[[0, 4, 9]]):
        for code, rank in zip(codes, np.roll(np.arange(1, count + 1), shift)):
            rows.append({'调仓日期': day, '行业代码': code, '技术面排名': int(rank),
                         '来源行号': len(rows) + 2})
    return SimpleNamespace(prices=prices, signals=pd.DataFrame(rows),
                           nav=pd.DataFrame({'中证800R': 1.001 ** np.arange(len(days))}, index=days),
                           source={'sha256': 'synthetic'})


def cfg(group=1, **changes):
    result = {'mode': 'custom', 'start': '2025-12-29', 'end': '2026-01-13',
              'factors': [{'source': 'builtin', 'field': '技术面排名', 'direction': 'lower', 'weight': 1}],
              'rebalance': 'workbook', 'allocation': {'method': 'equal'},
              'group_selection': {'groups': 5, 'group': group}}
    result.update(changes)
    return result


class QuantileBacktestTests(unittest.TestCase):
    def test_five_groups_partition_universe_and_keep_provenance(self):
        data = sample()
        first_date = '2025-12-29'
        all_codes = []
        for group in range(1, 6):
            result = run_model(data, cfg(group))
            rows = [h for h in result['holdings'] if h['rebalance_date'] == first_date]
            self.assertEqual(len(rows), 6)
            self.assertEqual([h['rank'] for h in rows], list(range((group - 1) * 6 + 1, group * 6 + 1)))
            self.assertTrue(all(h['group'] == group and h['group_size'] == 6 and h['group_count'] == 5 for h in rows))
            self.assertTrue(all(h['source_rows']['builtin:技术面排名'] >= 2 for h in rows))
            self.assertAlmostEqual(sum(h['target_weight'] for h in rows), 1.)
            self.assertNotIn('top_n', result['model'])
            all_codes.extend(h['industry'] for h in rows)
        self.assertEqual(len(all_codes), len(set(all_codes)))
        self.assertEqual(set(all_codes), set(data.prices))

    def test_g1_equals_top6_with_30_industries(self):
        data = sample()
        grouped = run_model(data, cfg())
        top = cfg()
        top.pop('group_selection')
        top['top_n'] = 6
        ranked = run_model(data, top)
        self.assertEqual(grouped['daily'], ranked['daily'])
        self.assertEqual(grouped['metrics'], ranked['metrics'])
        self.assertEqual([(h['rebalance_date'], h['industry'], h['target_weight']) for h in grouped['holdings']],
                         [(h['rebalance_date'], h['industry'], h['target_weight']) for h in ranked['holdings']])

    def test_uneven_groups_differ_by_at_most_one_and_use_actual_size(self):
        data = sample(12)
        counts = []
        seen = []
        for group in range(1, 6):
            result = run_model(data, cfg(group))
            rows = [h for h in result['holdings'] if h['rebalance_date'] == '2025-12-29']
            counts.append(len(rows))
            seen.extend(h['industry'] for h in rows)
            self.assertTrue(all(abs(h['target_weight'] - 1 / len(rows)) < 1e-12 for h in rows))
            self.assertEqual(result['diagnostics']['group_sizes'][0]['group_sizes'], [3, 3, 2, 2, 2])
        self.assertEqual(counts, [3, 3, 2, 2, 2])
        self.assertEqual(set(seen), set(data.prices))

    def test_boundary_ties_use_code_order_not_input_order(self):
        data = sample(10)
        data.signals['技术面排名'] = 1
        data.signals = data.signals.iloc[::-1].copy()
        result = run_model(data, cfg(3))
        rows = [h for h in result['holdings'] if h['rebalance_date'] == '2025-12-29']
        self.assertEqual([h['industry'] for h in rows], ['I004', 'I005'])
        ties = [t for t in result['diagnostics']['group_boundary_ties'] if t['date'] == '2025-12-29']
        self.assertEqual(len(ties), 4)
        self.assertEqual(ties[0]['between_groups'], [1, 2])
        self.assertEqual((ties[0]['left_rank'], ties[0]['right_rank']), (2, 3))

    def test_customer_higher_direction_and_available_date(self):
        data = sample(10)
        codes = list(data.prices)
        client = pd.DataFrame({'date': ['2025-12-29'] * 10, 'available_date': ['2025-12-31'] * 10,
                               'industry': codes, 'factor': ['x'] * 10, 'value': list(range(10))})
        c = cfg(factors=[{'source': 'client', 'field': 'x', 'direction': 'higher', 'weight': 1}], rebalance='daily')
        with self.assertRaisesRegex(ValueError, '首个可执行信号'):
            run_model(data, c, client)
        c['start'] = '2025-12-31'
        result = run_model(data, c, client)
        self.assertEqual([h['industry'] for h in result['holdings'][:2]], ['I009', 'I008'])
        self.assertEqual(result['first_signal'], '2025-12-31')

    def test_year_boundary_warmup_preserves_drift_and_previous_day_return(self):
        data = sample(10)
        full = run_model(data, cfg())
        period = run_model(data, cfg(start='2026-01-01'))
        self.assertEqual(period['warmup_rebalance_date'], '2025-12-29')
        self.assertEqual(period['baseline_close'], '2025-12-31')
        before = next(r for r in full['daily'] if r['date'] == '2025-12-31')['nav']
        self.assertAlmostEqual(period['metrics']['total_return'], full['daily'][-1]['nav'] / before - 1)
        self.assertEqual([r['return'] for r in period['daily'] if not r['is_baseline']],
                         [r['return'] for r in full['daily'] if r['date'] >= '2026-01-01'])

    def test_fees_and_rebalance_timing_match_top6(self):
        data = sample()
        grouped = run_model(data, cfg(fee_bps=10))
        top = cfg(fee_bps=10)
        top.pop('group_selection')
        top['top_n'] = 6
        other = run_model(data, top)
        self.assertEqual(grouped['daily'], other['daily'])
        self.assertGreater(grouped['daily'][0]['transaction_cost'], 0)
        self.assertGreater(next(r for r in grouped['daily'] if r['date'] == '2026-01-02')['transaction_cost'], 0)

    def test_missing_factor_or_price_does_not_silently_shrink_or_fill(self):
        data = sample(10)
        data.signals.loc[0, '技术面排名'] = np.nan
        with self.assertRaisesRegex(ValueError, '因子缺失'):
            run_model(data, cfg())
        data = sample(10)
        data.prices.loc['2025-12-30', 'I000'] = np.nan
        with self.assertRaisesRegex(ValueError, '持仓行情'):
            run_model(data, cfg())
        with self.assertRaisesRegex(ValueError, '分组数'):
            run_model(sample(4), cfg())

    def test_conflicting_and_invalid_group_configuration_is_rejected(self):
        data = sample()
        for bad in [None, {}, {'groups': 1, 'group': 1}, {'groups': 5, 'group': 0},
                    {'groups': 5, 'group': 6}, {'groups': True, 'group': 1},
                    {'groups': 5, 'group': True}, {'groups': 5, 'group': 1, 'extra': 0}]:
            with self.subTest(group_selection=bad), self.assertRaises(ValueError):
                run_model(data, cfg(group_selection=bad))
        with self.assertRaisesRegex(ValueError, '不能同时指定top_n'):
            run_model(data, cfg(top_n=6))
        with self.assertRaisesRegex(ValueError, '组内等权'):
            run_model(data, cfg(allocation={'method': 'rank_weights', 'weights': [1 / 6] * 6}))
        with self.assertRaisesRegex(ValueError, 'workbook'):
            run_model(data, {'mode': 'original', 'start': '2025-12-29', 'end': '2026-01-13',
                             'group_selection': {'groups': 5, 'group': 1}})


if __name__ == '__main__':
    unittest.main()
