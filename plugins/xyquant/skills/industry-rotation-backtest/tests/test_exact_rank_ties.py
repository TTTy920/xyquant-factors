"""Exact selection ties, without rounding away genuinely different scores."""
import sys
import unittest
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from rotation_backtest import run_model


FIELDS = ['技术面排名', '资金流排名', '基本面排名']


def fixture(rows, weights, **changes):
    days = pd.to_datetime(['2020-02-07', '2020-02-10'])
    signals = pd.DataFrame([{'调仓日期': days[0], '行业代码': row[0],
                             **dict(zip(FIELDS, row[1:]))} for row in rows])
    data = SimpleNamespace(signals=signals,
                           prices=pd.DataFrame(100., index=days, columns=signals['行业代码']),
                           nav=pd.DataFrame({'中证800R': [1., 1.]}, index=days),
                           source={'sha256': 'synthetic'})
    model = {'mode': 'custom', 'start': '2020-02-07', 'end': '2020-02-10',
             'factors': [{'source': 'builtin', 'field': field, 'direction': 'lower', 'weight': weight}
                         for field, weight in zip(FIELDS, weights)],
             'top_n': 1, 'allocation': {'method': 'equal'}, 'rebalance': 'signal_dates'}
    model.update(changes)
    return data, model


class ExactRankTieTests(unittest.TestCase):
    def test_real_top5_cutoff_resolves_mathematical_tie_by_code(self):
        # Workbook snapshot 2020-02-07: the two candidates sum to 18, but
        # (1/30 + 17/30)/2 is slightly below (6/30 + 12/30)/2 in float.
        rows = [
            ('801980.SI', 5, 19), ('801750.SI', 4, 4), ('801080.SI', 13, 3),
            ('801150.SI', 6, 12), ('801950.SI', 24, 2), ('801010.SI', 2, 25),
            ('801770.SI', 3, 14), ('801050.SI', 23, 10), ('801740.SI', 8, 5),
            ('801730.SI', 1, 17), ('801780.SI', 19, 6), ('801790.SI', 27, 8),
            ('801710.SI', 20, 18), ('801160.SI', 11, 28), ('801040.SI', 30, 1),
            ('801890.SI', 21, 23), ('801180.SI', 28, 7), ('801760.SI', 10, 11),
            ('801970.SI', 9, 21), ('801880.SI', 14, 16), ('801210.SI', 18, 26),
            ('801960.SI', 7, 30), ('801030.SI', 15, 15), ('801140.SI', 16, 20),
            ('801110.SI', 22, 13), ('801130.SI', 12, 24), ('801720.SI', 26, 27),
            ('801120.SI', 25, 9), ('801200.SI', 29, 22), ('801170.SI', 17, 29)]
        data, model = fixture(rows, [.5, .5], top_n=5)
        result = run_model(data, model)
        self.assertEqual([h['industry'] for h in result['holdings']],
                         ['801750.SI', '801740.SI', '801080.SI', '801770.SI', '801150.SI'])
        self.assertTrue(all(h['target_weight'] == .2 for h in result['holdings']))
        self.assertEqual(result['diagnostics']['cutoff_ties'], ['2020-02-07'])
        self.assertEqual(result['diagnostics']['ranking_version'], 'exact-weighted-ranks-v1')
        self.assertIsInstance(result['holdings'][-1]['composite_score'], float)
        self.assertEqual(result['holdings'][-1]['composite_score'], .3)

    def test_near_but_distinct_scores_are_not_rounded_into_a_tie(self):
        data, model = fixture([('A', 1, 2), ('B', 2, 1)], [1, 1.000000000001])
        result = run_model(data, model)
        self.assertEqual(result['holdings'][0]['industry'], 'B')
        self.assertEqual(result['diagnostics']['cutoff_ties'], [])

    def test_integer_weight_ratios_survive_float_normalization(self):
        data, model = fixture([('A', 1, 1, 2), ('B', 2, 2, 1)], [1, 2, 3])
        result = run_model(data, model)
        self.assertEqual(result['holdings'][0]['industry'], 'A')
        self.assertEqual(result['holdings'][0]['composite_score'], .75)
        self.assertEqual(result['diagnostics']['cutoff_ties'], ['2020-02-07'])
        self.assertEqual(result['diagnostics']['exact_factor_weights'],
                         {'builtin:技术面排名': '1', 'builtin:资金流排名': '2', 'builtin:基本面排名': '3'})

    def test_available_factors_use_their_own_rank_counts_and_weight_sum(self):
        data, model = fixture([('A', 1, np.nan), ('B', 2, 1), ('C', 3, 2)],
                              [1, 3], top_n=3, missing_policy='available')
        result = run_model(data, model)
        scores = {h['industry']: h['composite_score'] for h in result['holdings']}
        self.assertEqual(scores, {'A': float(Fraction(1, 3)), 'B': float(Fraction(13, 24)), 'C': 1.})

    def test_average_ranks_preserve_half_integer_ties(self):
        data, model = fixture([('A', 1, 3), ('B', 1, 1), ('C', 2, 2)], [1, 1], top_n=3)
        result = run_model(data, model)
        self.assertEqual([h['industry'] for h in result['holdings']], ['B', 'A', 'C'])
        scores = {h['industry']: h['composite_score'] for h in result['holdings']}
        self.assertEqual(scores, {'A': .75, 'B': float(Fraction(5, 12)), 'C': float(Fraction(5, 6))})


if __name__ == '__main__':
    unittest.main()
