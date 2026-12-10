"""Reject ambiguous user inputs before they can silently change the portfolio."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

import pandas as pd


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "analyze_portfolio.py"
SPEC = importlib.util.spec_from_file_location("input_contract_analysis", SCRIPT)
a = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(a)


class InputContractTests(unittest.TestCase):
    def test_name_is_text_instead_of_silently_stringified_data(self):
        for name in (None, True, 123, {"fund": "1"}, ["name"]):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "name 必须为字符串"):
                a.normalize_portfolio({"name": name, "holdings": [{"code": "1"}]})

    def test_typos_cannot_silently_become_equal_weight_or_snapshot(self):
        for key in ("end_date", "as_of", "date", "data"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "不支持的字段"):
                a.normalize_portfolio({"holdings": [{"code": "1"}], key: "2025-01-01"})
        for key in ("weights", "rebalance_date", "fund_name"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "不支持的字段"):
                a.normalize_portfolio({"holdings": [{"code": "1", key: "40"}]})

    def test_multiple_aliases_are_rejected_even_when_identical_or_empty(self):
        rows = [
            {"code": "1", "基金代码": "1"},
            {"code": "1", "基金代码": ""},
            {"code": "1", "weight": .4, "权重": .6},
            {"code": "1", "date": "2025-01-01", "日期": "2025-01-01"},
        ]
        for row in rows:
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, "只能使用一个名称"):
                a.normalize_portfolio({"holdings": [row]})

    def test_percent_and_numeric_mixture_is_rejected_per_group(self):
        for weights in ((40, "60%"), (.4, "60%"), ("40%", 0)):
            with self.subTest(weights=weights), self.assertRaisesRegex(ValueError, "不能混用"):
                a.normalize_portfolio({"holdings": [
                    {"code": "1", "weight": weights[0]}, {"code": "2", "weight": weights[1]}]})

    def test_distinct_dates_can_use_distinct_weight_scales(self):
        result = a.normalize_portfolio({"holdings": [
            {"date": "2025-01-01", "code": "1", "weight": "40%"},
            {"date": "2025-01-01", "code": "2", "weight": "60%"},
            {"date": "2025-02-01", "code": "1", "weight": 40},
            {"date": "2025-02-01", "code": "2", "weight": 60}]})
        self.assertEqual(result["mode"], "history")
        self.assertEqual(result["groups"][0]["weights"], result["groups"][1]["weights"])
        self.assertEqual(result["groups"][0]["weights"], {"000001.OF": .4, "000002.OF": .6})

    def test_plain_relative_weights_are_not_heuristically_rescaled(self):
        result = a.normalize_portfolio({"holdings": [
            {"code": "1", "weight": .4}, {"code": "2", "weight": 60}]})
        self.assertAlmostEqual(result["groups"][0]["weights"]["000001.OF"], .4/60.4)

    def test_user_dates_are_strict_iso_strings_but_source_timestamps_still_work(self):
        bad_dates = ("20250101", 20250101, "2025/01/01", "2025-1-1", "01-01",
                     "2025-01-01 00:00:00", "2025-01-01T12:00:00", "2025-02-29", True,
                     pd.Timestamp("2025-01-01"))
        for value in bad_dates:
            for location in ("date", "start", "end"):
                payload = {"holdings": [{"code": "1"}]}
                (payload["holdings"][0] if location == "date" else payload)[location] = value
                with self.subTest(value=value, location=location), self.assertRaises(ValueError):
                    a.normalize_portfolio(payload)
        self.assertEqual(a.parse_input_date("2024-02-29"), pd.Timestamp("2024-02-29"))
        self.assertEqual(a.parse_date(pd.Timestamp("2025-01-01")), pd.Timestamp("2025-01-01"))

    def test_explicit_end_preserves_original_snapshot_date_and_checks_range(self):
        result = a.normalize_portfolio({"holdings": [{"code": "1", "date": "2020-01-01"}],
                                        "end": "2026-10-27"})
        self.assertEqual(result["snapshot_date"], pd.Timestamp("2020-01-01"))
        self.assertEqual(result["end"], pd.Timestamp("2026-10-27"))
        with self.assertRaisesRegex(ValueError, "start 不能晚于 end"):
            a.normalize_portfolio({"holdings": [{"code": "1"}], "start": "2026-10-28", "end": "2026-10-27"})

    def test_mode_constraints_are_enforced(self):
        for payload in (
            {"mode": "history", "holdings": [{"code": "1"}]},
            {"mode": "history", "holdings": [{"code": "1", "date": "2025-01-01"}, {"code": "2"}]},
            {"mode": "snapshot", "holdings": [{"code": "1", "date": "2025-01-01"},
                                                 {"code": "1", "date": "2025-02-01"}]},
        ):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                a.normalize_portfolio(payload)

    def test_boolean_and_fractional_codes_cannot_be_truncated_to_funds(self):
        for code in (True, False, 1.2, "1.2", float("inf")):
            with self.subTest(code=code), self.assertRaises(ValueError):
                a.normalize_portfolio({"holdings": [{"code": code}]})
        self.assertEqual(a.normalize_code(1.0), "000001.OF")

    def test_holdings_requires_a_nonempty_array(self):
        for value in ([], {}, {"code": "1"}, "000001.OF", ["000001.OF"]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                a.normalize_portfolio({"holdings": value})

    def test_csv_rejects_duplicate_unknown_alias_and_misaligned_columns(self):
        bad_csv = [
            "code,weight,weight\n1,40,60\n",
            "code,weights\n1,40\n",
            "code,基金代码\n1,1\n",
            "code,weight\n1,40,60\n",
            "code,weight\n1\n",
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"input.csv"
            for text in bad_csv:
                path.write_text(text, encoding="utf-8-sig")
                with self.subTest(text=text), self.assertRaises(ValueError):
                    a.read_portfolio(path)
            path.write_text("基金代码\n000001.OF\n000011.OF\n", encoding="utf-8-sig")
            result = a.normalize_portfolio(a.read_portfolio(path))
            self.assertEqual(result["mode"], "snapshot")
            self.assertTrue(result["groups"][0]["equal_weight"])
            self.assertEqual(result["groups"][0]["weights"], {"000001.OF": .5, "000011.OF": .5})

    def test_json_repeated_keys_do_not_silently_choose_the_last_value(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"input.json"
            path.write_text('{"holdings":[{"code":"1","weight":40,"weight":60}]}', encoding="utf8")
            with self.assertRaisesRegex(ValueError, "重复字段"):
                a.read_portfolio(path)


if __name__ == "__main__":
    unittest.main()
