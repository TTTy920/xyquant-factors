"""Universe identity, sparse coverage, and snapshot validation regressions."""
import hashlib
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from rotation_universe import UniverseData, inventory, normalize_universe, resolve_sw1_price_sheet, universe_label


def universe_fixture(path, wrong_level=False, duplicate_name=False, legacy=False):
    book = openpyxl.Workbook()
    book.remove(book.active)
    dates = [datetime(2026, 1, day) for day in [2, 5, 6]]
    for prefix, codes in [('申万', ['801010.SI', '801016.SI', '801015.SI']),
                          ('中信', ['CI005001.WI', 'CI005101.WI', 'CI005102.WI'])]:
        table = book.create_sheet('附_' + prefix + '行业信息')
        table.append([None, '一级行业', '一级行业代码', '二级行业', '二级行业代码', '三级行业', '三级行业代码'])
        table.append([0, '同名一级', codes[0], '子行业甲', codes[1], '子类甲', 'THIRD_A.' + prefix])
        table.append([1, '同名一级', codes[0], '子行业甲' if duplicate_name else '子行业乙', codes[2], '子类乙', 'THIRD_B.' + prefix])
        for level, price_codes in [('一级', [codes[0]]), ('二级', codes[1:])]:
            name = '附_' + prefix + level + '行业指数走势'
            if prefix == '申万' and level == '一级' and legacy:
                name = '附_行业指数走势'
            if prefix == '中信' and level == '二级' and wrong_level:
                price_codes = [codes[0]]
            if prefix == '申万' and level == '二级':
                price_codes = [*price_codes, 'UNMAPPED.SI']
            sheet = book.create_sheet(name)
            sheet.append(['date', *price_codes])
            for i, date in enumerate(dates):
                sheet.append([date, *[None if c == 'UNMAPPED.SI' and i == 2 else 100 + 10*i for c in price_codes]])
    nav = book.create_sheet('策略净值')
    nav.append(['date', '中证800R'])
    for i, date in enumerate(dates):
        nav.append([date, 1 + i * .01])
    book.save(path)
    book.close()


class UniverseDataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'source.xlsx'
        universe_fixture(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def change(self, edit):
        book = openpyxl.load_workbook(self.path)
        edit(book)
        book.save(self.path)
        book.close()

    def test_aliases_and_universe_scoping(self):
        self.assertEqual(normalize_universe('中信二级行业'), 'citic_l2')
        self.assertEqual(universe_label('SW_L2'), '申万二级')
        self.assertEqual(normalize_universe(None), 'sw_l1')
        with self.assertRaises(ValueError):
            normalize_universe('中信')
        sw = UniverseData(self.path, 'sw_l1')
        citic = UniverseData(self.path, 'citic_l1')
        self.assertEqual(sw.resolve('同名一级'), '801010.SI')
        self.assertEqual(citic.resolve('同名一级'), 'CI005001.WI')
        self.assertEqual(citic.resolve('CI005001'), 'CI005001.WI')
        with self.assertRaisesRegex(ValueError, '无精确匹配'):
            citic.resolve('801010.SI')

    def test_unknown_name_preserves_code_and_sparse_history(self):
        data = UniverseData(self.path, 'sw_l2')
        meta = data.metadata()
        self.assertEqual(meta['industry_count'], 3)
        self.assertEqual(meta['mapping_count'], 2)
        self.assertEqual(meta['mapped_price_count'], 2)
        self.assertFalse(meta['mapping_complete'])
        self.assertEqual(meta['unmapped_price_codes'], ['UNMAPPED.SI'])
        self.assertNotIn('UNMAPPED.SI', data.industry_names)
        self.assertEqual(data.resolve('UNMAPPED'), 'UNMAPPED.SI')
        self.assertEqual(meta['price_availability']['UNMAPPED.SI']['last'], '2026-01-05')
        self.assertEqual(meta['price_availability']['UNMAPPED.SI']['missing_rows'], 1)
        self.assertTrue(data.prices['UNMAPPED.SI'].isna().iloc[-1])
        self.assertTrue(data.signals.empty)
        self.assertFalse(data.builtin_factors_available)
        self.assertTrue(meta['user_factors_required'])
        with self.assertRaisesRegex(ValueError, '用户因子'):
            data.resolve('UNMAPPED', allow_prices=False)

    def test_wrong_level_rejected_but_inventory_remains_available(self):
        universe_fixture(self.path, wrong_level=True)
        summaries = inventory(self.path)
        self.assertEqual(set(summaries), {'sw_l1', 'sw_l2', 'citic_l1', 'citic_l2'})
        self.assertTrue(all(summaries[key]['available'] for key in ['sw_l1', 'sw_l2', 'citic_l1']))
        bad = summaries['citic_l2']
        self.assertFalse(bad['available'])
        self.assertEqual(bad['industry_count'], 1)
        self.assertEqual(bad['mapping_count'], 2)
        self.assertEqual(bad['wrong_level_price_codes'], ['CI005001.WI'])
        self.assertEqual(bad['mapped_price_count'], 0)
        with self.assertRaisesRegex(ValueError, '其他层级'):
            UniverseData(self.path, 'citic_l2')

    def test_duplicate_names_require_full_code(self):
        universe_fixture(self.path, duplicate_name=True)
        data = UniverseData(self.path, 'citic_l2')
        with self.assertRaisesRegex(ValueError, '不唯一'):
            data.resolve('子行业甲')
        self.assertEqual(data.resolve('CI005101.WI'), 'CI005101.WI')

    def test_conflicting_code_mapping_rejected(self):
        self.change(lambda book: book['附_中信行业信息'].append([2, '另一个名字', 'CI005001.WI', '子行业丙', 'CI005103.WI']))
        with self.assertRaisesRegex(ValueError, '多个名称'):
            UniverseData(self.path, 'citic_l1')

    def test_foreign_classification_code_rejected_from_mapping_evidence(self):
        self.change(lambda book: setattr(book['附_申万二级行业指数走势']['D1'], 'value', 'CI005001.WI'))
        with self.assertRaisesRegex(ValueError, '其他层级或体系'):
            UniverseData(self.path, 'sw_l2')

    def test_broken_foreign_mapping_does_not_disable_valid_universe(self):
        self.change(lambda book: setattr(book['附_中信行业信息']['C1'], 'value', '一级行业'))
        self.assertTrue(UniverseData(self.path, 'sw_l1').metadata()['available'])
        partial = UniverseData(self.path, 'sw_l2').metadata()
        self.assertTrue(partial['available'])
        self.assertTrue(any('跨体系核验未完成' in warning for warning in partial['warnings']))
        summaries = inventory(self.path)
        self.assertTrue(summaries['sw_l1']['available'])
        self.assertFalse(summaries['citic_l1']['available'])

    def test_legacy_model_without_hierarchy_still_available(self):
        from test_data import fixture
        fixture(self.path)
        summaries = inventory(self.path)
        self.assertTrue(summaries['sw_l1']['available'])
        self.assertTrue(summaries['sw_l1']['builtin_factors_available'])
        self.assertTrue(summaries['sw_l1']['supports']['builtin_factor_backtests'])
        self.assertFalse(summaries['sw_l1']['user_factors_required'])
        self.assertEqual(summaries['sw_l1']['unmapped_price_codes'], ['801230.SI'])
        self.assertFalse(any(summaries[key]['available'] for key in ['sw_l2', 'citic_l1', 'citic_l2']))

    def test_legacy_historical_rename_uses_latest_date_and_rejects_same_day_conflict(self):
        from test_data import fixture
        fixture(self.path)
        def rename(book):
            sheet = book['底层信号']
            for row in sheet.iter_rows(min_row=2):
                if row[1].value == '801000.SI' and row[0].value == datetime(2026, 1, 9):
                    row[2].value = '行业新名'
            old_row = [cell.value for cell in sheet[2]]
            old_row[0], old_row[2] = datetime(2025, 12, 26), '行业旧名'
            sheet.append(old_row)  # Last physical row is deliberately the oldest.
        self.change(rename)
        self.assertEqual(inventory(self.path)['sw_l1']['industry_names']['801000.SI'], '行业新名')
        data = UniverseData(self.path, 'sw_l1')
        self.assertEqual(data.resolve('行业新名'), '801000.SI')
        with self.assertRaisesRegex(ValueError, '无精确匹配'):
            data.resolve('行业旧名')
        def conflict(book):
            row = [cell.value for cell in book['底层信号'][2]]
            row[0], row[2] = datetime(2026, 1, 9), '同日冲突名称'
            book['底层信号'].append(row)
        self.change(conflict)
        with self.assertRaisesRegex(ValueError, '同一调仓日期'):
            UniverseData(self.path, 'sw_l1')

    def test_legacy_single_name_can_omit_signal_dates(self):
        from test_data import fixture
        fixture(self.path)
        self.change(lambda book: book['底层信号'].delete_cols(1))
        self.assertEqual(UniverseData(self.path, 'sw_l1').resolve('行业0'), '801000.SI')

    def test_duplicate_price_headers_not_silently_mangled(self):
        self.change(lambda book: setattr(book['附_中信二级行业指数走势']['C1'], 'value', 'CI005101.WI'))
        with self.assertRaisesRegex(ValueError, '重复列名'):
            UniverseData(self.path, 'citic_l2')

    def test_invalid_dates_rejected(self):
        self.change(lambda book: setattr(book['附_中信二级行业指数走势']['A3'], 'value', datetime(2026, 1, 2)))
        with self.assertRaisesRegex(ValueError, '重复'):
            UniverseData(self.path, 'citic_l2')

    def test_nonpositive_prices_rejected(self):
        self.change(lambda book: setattr(book['附_中信二级行业指数走势']['B3'], 'value', 0))
        with self.assertRaisesRegex(ValueError, '非正'):
            UniverseData(self.path, 'citic_l2')

    def test_missing_benchmark_retains_absolute_backtests(self):
        self.change(lambda book: setattr(book['策略净值']['B1'], 'value', '其他指数'))
        data = UniverseData(self.path, 'citic_l1')
        meta = data.metadata()
        self.assertTrue(meta['available'])
        self.assertFalse(meta['benchmark_available'])
        self.assertTrue(data.nav.empty)
        self.assertEqual(data.nav.index.name, 'date')
        self.assertTrue(meta['supports']['custom_backtests'])
        self.assertFalse(meta['supports']['benchmark_comparisons'])
        self.assertIn('中证800R', meta['benchmark_unavailable_reason'])

    def test_missing_nav_sheet_does_not_block_industry_data(self):
        self.change(lambda book: book.remove(book['策略净值']))
        self.assertTrue(all(value['available'] for value in inventory(self.path).values()))
        self.assertTrue(UniverseData(self.path, 'sw_l2').nav.empty)

    def test_invalid_benchmark_is_not_used(self):
        self.change(lambda book: setattr(book['策略净值']['B3'], 'value', -1))
        data = UniverseData(self.path, 'sw_l2')
        self.assertTrue(data.metadata()['available'])
        self.assertFalse(data.metadata()['benchmark_available'])
        self.assertIn('非正', data.metadata()['benchmark_unavailable_reason'])
        self.assertTrue(data.nav.empty)

    def test_nonoverlapping_benchmark_is_unavailable(self):
        def move_dates(book):
            for row in range(2, 5):
                book['策略净值'].cell(row, 1).value = datetime(2025, 1, row)
        self.change(move_dates)
        data = UniverseData(self.path, 'sw_l2')
        self.assertFalse(data.metadata()['benchmark_available'])
        self.assertTrue(data.nav.empty)

    def test_legacy_sheet_resolution_and_missing_universe(self):
        universe_fixture(self.path, legacy=True)
        self.assertEqual(resolve_sw1_price_sheet(['附_行业指数走势']), '附_行业指数走势')
        self.assertEqual(UniverseData(self.path, 'sw_l1').source['price_sheet'], '附_行业指数走势')
        self.change(lambda book: book.remove(book['附_中信二级行业指数走势']))
        summaries = inventory(self.path)
        self.assertFalse(summaries['citic_l2']['available'])
        self.assertTrue(summaries['sw_l1']['available'])
        with self.assertRaisesRegex(ValueError, '同时存在'):
            resolve_sw1_price_sheet(['附_行业指数走势', '附_申万一级行业指数走势'])

    def test_source_hash_and_read_only(self):
        before = hashlib.sha256(self.path.read_bytes()).hexdigest()
        data = UniverseData(self.path, 'sw_l2', expected_sha256=before)
        self.assertEqual(data.source['sha256'], before)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), before)
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            inventory(self.path, expected_sha256='0' * 64)

    def test_snapshot_mutation_rejected(self):
        with patch('rotation_universe._stamp', side_effect=[(1, 1), (1, 1), (2, 2)]):
            with self.assertRaisesRegex(ValueError, '读取期间更新'):
                UniverseData(self.path, 'sw_l2')


if __name__ == '__main__':
    unittest.main()
