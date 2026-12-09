"""Universe isolation, client-only sources, and unchanged close execution timing."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from rotation_backtest import run_model
from rotation_factor_report import evaluation_rows, performance_rows, run_factor_study
from rotation_study import run_portfolio_study, study_rows


LABELS = {'sw_l1': '申万一级', 'sw_l2': '申万二级',
          'citic_l1': '中信一级', 'citic_l2': '中信二级'}
EXTERNAL = ['sw_l2', 'citic_l1', 'citic_l2']


def sample(universe):
    days = pd.bdate_range('2026-01-05', '2026-01-16')
    prefix = {'sw_l1': '801', 'sw_l2': '802', 'citic_l1': 'CI005', 'citic_l2': 'CI006'}[universe]
    suffix = '.SI' if universe.startswith('sw') else '.WI'
    codes = [f'{prefix}{i:03d}{suffix}' for i in range(1, 7)]
    prices = pd.DataFrame(100., index=days, columns=codes)
    prices[codes[0]] = [100, 110, 121, 133.1] + [133.1] * 6
    prices.loc['2026-01-09':, codes[1]] = 200.
    data = SimpleNamespace(prices=prices, signals=pd.DataFrame(),
                           nav=pd.DataFrame({'中证800R': 1.}, index=days),
                           universe_id=universe, universe_label=LABELS[universe],
                           builtin_factors_available=universe == 'sw_l1',
                           source={'sha256': 'synthetic', 'universe': universe})
    client = pd.DataFrame({'date': ['2026-01-05'] * 6,
                           'available_date': ['2026-01-05'] * 6,
                           'industry': codes, 'factor': ['x'] * 6,
                           'value': [6, 5, 4, 3, 2, 1]})
    return data, client


def config(**changes):
    result = {'mode': 'custom', 'start': '2026-01-05', 'end': '2026-01-16',
              'factors': [{'source': 'client', 'field': 'x', 'direction': 'higher', 'weight': 1}],
              'top_n': 1, 'rebalance': 'signal_dates'}
    result.update(changes)
    return result


class UniverseEngineTests(unittest.TestCase):
    def test_all_four_universes_simulate_and_preserve_reproducible_metadata(self):
        for universe in LABELS:
            with self.subTest(universe=universe):
                data, client = sample(universe)
                result = run_portfolio_study(data, config(), client)
                self.assertAlmostEqual(result['metrics']['total_return'], .331)
                self.assertEqual(result['model']['universe'], universe)
                self.assertEqual(len(result['groups']), 5)
                for portfolio in [result, *result['groups'], result['equal_weight']]:
                    self.assertEqual(portfolio['universe'], universe)
                    self.assertEqual(portfolio['universe_label'], LABELS[universe])
                    self.assertEqual(portfolio['model']['universe'], universe)
                    self.assertEqual(portfolio['source']['universe'], universe)
                    self.assertTrue(all(row['universe'] == universe for row in portfolio['holdings']))
                    self.assertTrue(all(row['universe'] == universe for row in portfolio['daily']))
                self.assertEqual({row['industry'] for row in result['equal_weight']['holdings']}, set(data.prices))
                for rows in study_rows(result):
                    self.assertTrue(all(row['universe'] == universe for row in rows))
                for rows in performance_rows(result):
                    self.assertTrue(all(row['universe'] == universe for row in rows))

    def test_external_requires_client_data_and_nonempty_factors(self):
        for universe in EXTERNAL:
            with self.subTest(universe=universe):
                data, client = sample(universe)
                with self.assertRaisesRegex(ValueError, '非空factors'):
                    run_model(data, config(factors=[]), client)
                with self.assertRaisesRegex(ValueError, '用户数据需要'):
                    run_model(data, config())
                with self.assertRaisesRegex(ValueError, '用户数据没有因子'):
                    run_model(data, config(), client.assign(factor='other'))

    def test_external_rejects_workbook_and_builtin_even_if_signals_exist(self):
        for universe in EXTERNAL:
            with self.subTest(universe=universe):
                data, client = sample(universe)
                data.signals = pd.DataFrame({'调仓日期': ['2026-01-05'], '技术面排名': [1]})
                with self.assertRaisesRegex(ValueError, '仅支持用户因子'):
                    run_model(data, {'mode': 'workbook', 'start': '2026-01-05', 'end': '2026-01-16'})
                with self.assertRaisesRegex(ValueError, 'source=client'):
                    run_model(data, config(factors=[{'source': 'builtin', 'field': '技术面排名',
                                                     'direction': 'lower', 'weight': 1}]), client)

    def test_external_requires_explicit_schedule(self):
        for universe in EXTERNAL:
            data, client = sample(universe)
            for missing in [False, True]:
                with self.subTest(universe=universe, missing=missing):
                    cfg = config(rebalance='workbook')
                    if missing:
                        cfg.pop('rebalance')
                    with self.assertRaisesRegex(ValueError, '必须明确rebalance'):
                        run_model(data, cfg, client)

    def test_all_explicit_schedule_choices_are_available(self):
        data, client = sample('citic_l2')
        days = pd.bdate_range('2025-12-29', '2026-02-02')
        data.prices = pd.DataFrame(100., index=days, columns=data.prices.columns)
        data.nav = pd.DataFrame({'中证800R': 1.}, index=days)
        client[['date', 'available_date']] = '2025-12-29'
        for rebalance, start in [('signal_dates', '2025-12-29'), ('daily', '2025-12-29'),
                                  ('weekly', '2026-01-02'), ('monthly', '2025-12-31')]:
            with self.subTest(rebalance=rebalance):
                result = run_model(data, config(rebalance=rebalance, start=start, end='2026-02-02'), client)
                self.assertEqual(result['metrics']['total_return'], 0.)
                self.assertEqual(result['holdings'][0]['rebalance_date'], start)

    def test_wrong_universe_and_foreign_codes_fail_before_selection(self):
        data, client = sample('citic_l1')
        with self.assertRaisesRegex(ValueError, '行业体系.*不一致'):
            run_model(data, config(universe='sw_l1'), client)
        with self.assertRaisesRegex(ValueError, '没有.*行情'):
            run_model(data, config(industries=['801010.SI']), client)
        foreign = client.copy()
        foreign.loc[5, 'industry'] = '801010.SI'
        # An explicit valid pool must not conceal factor data from another universe.
        with self.assertRaisesRegex(ValueError, '没有.*行情'):
            run_model(data, config(industries=list(data.prices)[:2]), foreign)

    def test_available_dates_and_next_close_timing_apply_to_every_external_universe(self):
        for universe in EXTERNAL:
            with self.subTest(universe=universe):
                data, client = sample(universe)
                client['available_date'] = '2026-01-07'
                second = client.assign(date='2026-01-06', available_date='2026-01-08')
                second['value'] = [1, 9, 3, 2, 2, 2]
                client = pd.concat([client, second], ignore_index=True)
                with self.assertRaisesRegex(ValueError, '首个可执行信号'):
                    run_model(data, config(), client)
                result = run_model(data, config(start='2026-01-07', end='2026-01-09'), client)
                self.assertEqual(result['first_signal'], '2026-01-07')
                self.assertAlmostEqual(result['daily'][0]['return'], 0.)
                self.assertAlmostEqual(result['daily'][1]['return'], .1)
                self.assertAlmostEqual(result['daily'][2]['return'], 1.)
                self.assertAlmostEqual(result['metrics']['total_return'], 1.2)

    def test_external_does_not_apply_sw_comprehensive_code_filter(self):
        # Synthetic collision isolates the conditional; names are never exclusion rules.
        data, client = sample('citic_l1')
        original = data.prices.columns[0]
        data.prices = data.prices.rename(columns={original: '801230.SI'})
        client['industry'] = client['industry'].replace(original, '801230.SI')
        result = run_model(data, config(industries=client['industry'].tolist()), client)
        self.assertEqual(result['holdings'][0]['industry'], '801230.SI')

    def test_factor_study_propagates_universe_and_rejects_builtin_default(self):
        data, client = sample('sw_l2')
        with self.assertRaisesRegex(ValueError, 'source=client'):
            run_factor_study(data, '技术面排名', '2026-01-05', '2026-01-16')
        result = run_factor_study(data, 'x', '2026-01-05', '2026-01-16',
                                  source='client', direction='higher', rebalance='signal_dates',
                                  client_factors=client, universe='sw_l2')
        for rows in evaluation_rows([result]):
            self.assertTrue(all(row['universe'] == 'sw_l2' for row in rows))


if __name__ == '__main__':
    unittest.main()
