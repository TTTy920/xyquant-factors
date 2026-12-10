"""Behavior checks using synthetic input, without a proprietary data dependency."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "analyze_portfolio.py"
SPEC = importlib.util.spec_from_file_location("analysis", SCRIPT)
a = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(a)


def fixtures():
    # The 2024-12 report does not become available until 2025-04-01.
    frame = pd.DataFrame([
        ["2024-06-30", "2024-08-01", "000001.OF", 80.0, 20.0],
        ["2024-12-31", "2025-04-01", "000001.OF", 0.0, 100.0],
        ["2024-06-30", "2024-08-01", "000002.OF", 1000.0, 9000.0],
    ], columns=["报告期", "date", "基金代码", "A", "B"]).set_index(["报告期", "date", "基金代码"])
    hold = a.prepare_holdings(frame)
    benchmark = a.prepare_benchmark(pd.DataFrame([
        ["2024-09-01", .5, .5], ["2025-04-01", .2, .8],
    ], columns=["date", "A", "B"]))
    return ({key: hold for key in a.HDF_KEYS}, {key: benchmark for key in a.HDF_KEYS})


def run_analysis(payload, holdings=None, benchmarks=None):
    h, b = fixtures()
    return a.analyze(a.normalize_portfolio(payload), holdings or h, benchmarks or b)


def point(result, index=-1):
    return result["views"]["all"]["dimensions"]["sector"]["points"][index]


class AnalysisTests(unittest.TestCase):
    def test_asof_uses_availability_not_report_date(self):
        result = run_analysis({"mode": "history", "holdings": [
            {"code": "1", "date": "2025-02-01"}, {"code": "1", "date": "2025-04-01"}]})
        before, after = point(result, 0), point(result, 1)
        self.assertAlmostEqual(before["portfolio"]["A"], .8)
        self.assertEqual(before["funds"][0]["report_date"], "2024-06-30")
        self.assertEqual(before["funds"][0]["available_date"], "2024-08-01")
        self.assertEqual(after["portfolio"]["A"], 0)
        self.assertEqual(before["benchmark_date"], "2024-09-01")
        self.assertAlmostEqual(before["active"]["A"], .3)

    def test_no_future_benchmark_or_holdings_backfill(self):
        result = run_analysis({"mode": "history", "holdings": [
            {"code": "1", "date": "2024-01-01"}, {"code": "1", "date": "2024-08-02"}]})
        self.assertIsNone(point(result, 0)["portfolio"])
        self.assertEqual(point(result, 0)["coverage"], 0)
        self.assertIsNone(point(result, 1)["benchmark"])
        self.assertIsNone(point(result, 1)["active"])

    def test_weights_scale_duplicate_codes_and_fund_size_independence(self):
        base = {"mode": "history", "holdings": [{"code": "1", "date": "2025-02-01", "weight": 25},
            {"code": "000001.OF", "date": "2025-02-01", "weight": 25},
            {"code": "2", "date": "2025-02-01", "weight": 50}]}
        p = point(run_analysis(base))
        self.assertAlmostEqual(p["portfolio"]["A"], .45)
        # Source-size weighting would produce 0.10693, and is deliberately unsupported.
        self.assertNotAlmostEqual(p["portfolio"]["A"], (80 + 1000) / (100 + 10000))
        for row in base["holdings"]:
            row["weight"] *= .01
        self.assertEqual(point(run_analysis(base))["portfolio"], p["portfolio"])
        h, b = fixtures()
        scaled = h[("all", "sector")][0].copy()
        scaled.loc[scaled.code == "000002.OF", ["A", "B"]] *= 100
        h[("all", "sector")] = (scaled, ["A", "B"])
        self.assertEqual(point(run_analysis(base, h, b))["portfolio"], p["portfolio"])

    def test_missing_positive_fund_blocks_aggregate_keeps_detail(self):
        p = point(run_analysis({"mode": "history", "holdings": [
            {"code": "1", "weight": 3, "date": "2025-02-01"},
            {"code": "9", "weight": 1, "date": "2025-02-01"},
            {"code": "8", "weight": 0, "date": "2025-02-01"}]}))
        self.assertIsNone(p["portfolio"])
        self.assertIsNone(p["active"])
        self.assertEqual(p["coverage"], .75)
        self.assertEqual(p["missing_funds"], ["000009.OF"])
        self.assertEqual(p["funds"][0]["weight"], .75)
        self.assertEqual(len(p["funds"]), 1)

    def test_snapshot_default_and_dated_cutoff(self):
        result = run_analysis({"holdings": [{"code": "1", "date": "2025-02-01"}]})
        self.assertEqual(result["meta"]["mode"], "snapshot")
        self.assertEqual(result["meta"]["end"], "2025-02-01")
        self.assertGreater(result["meta"]["point_count"], 1)
        self.assertTrue(all(p["date"] <= "2025-02-01" for p in result["views"]["top"]["dimensions"]["style"]["points"]))
        undated = run_analysis({"holdings": [{"code": "1"}]})
        self.assertEqual(undated["meta"]["end"], "2025-04-01")

    def test_history_only_supplied_dates_and_weights(self):
        result = run_analysis({"holdings": [{"code": "1", "date": "2024-10-01"},
                                            {"code": "2", "date": "2025-01-02"}]})
        self.assertEqual(result["meta"]["mode"], "history")
        self.assertEqual(result["meta"]["point_count"], 2)
        self.assertEqual(point(result, 0)["date"], "2024-10-01")
        self.assertEqual(point(result, 1)["funds"][0]["code"], "000002.OF")
        self.assertAlmostEqual(point(result, 1)["portfolio"]["A"], .1)

    def test_input_validation_and_equal_weights(self):
        p = a.normalize_portfolio({"holdings": [{"基金代码": "1"}, {"基金代码": "1"}, {"基金代码": "2"}]})
        self.assertEqual(p["groups"][0]["weights"], {"000001.OF": .5, "000002.OF": .5})
        for bad in (-1, float("nan"), float("inf"), True):
            with self.assertRaises(ValueError):
                a.normalize_portfolio({"holdings": [{"code": "1", "weight": bad}]})
        for bad in (
            {"holdings": [{"code": "1", "weight": 1}, {"code": "2"}]},
            {"holdings": [{"code": "1", "weight": 0}]},
            {"holdings": [{"code": "1", "date": "2025-01-01"}, {"code": "2"}]},
            {"weighting": "source", "holdings": [{"code": "1"}]},
            {"holdings": [{"code": "1", "date": "01-01"}]},
        ):
            with self.assertRaises(ValueError):
                a.normalize_portfolio(bad)

    def test_source_legacy_codes_are_not_merged_and_duplicate_dates_fail(self):
        h, _ = fixtures()
        data = h[("all", "sector")][0]
        self.assertEqual(a.source_code("100016!1.OF"), "100016!1.OF")
        duplicate = pd.DataFrame([
            ["2024-06-30", "2024-08-01", "1", 80., 20.],
            ["2024-03-31", "2024-08-01", "1", 30., 70.],
        ], columns=["报告期", "date", "基金代码", "A", "B"]).set_index(["报告期", "date", "基金代码"])
        with self.assertRaises(ValueError):
            a.prepare_holdings(duplicate)

    def test_benchmark_partial_missing_remains_null_and_difference_is_actual(self):
        h, b = fixtures()
        b[("all", "sector")] = a.prepare_benchmark(pd.DataFrame([
            {"date": "2024-09-01", "A": 1., "B": np.nan}]))
        p = point(run_analysis({"mode": "history", "holdings": [{"code": "1", "date": "2025-02-01"}]}, h, b))
        self.assertEqual(p["benchmark"]["A"], 1)
        self.assertIsNone(p["benchmark"]["B"])
        self.assertIsNone(p["active"]["B"])
        self.assertAlmostEqual(p["active"]["A"], -.2)

    def test_invalid_latest_row_is_not_replaced_by_older_valid_data(self):
        h, b = fixtures()
        data = h[("all", "sector")][0].copy()
        data.loc[data.date == pd.Timestamp("2025-04-01"), "A"] = np.nan
        h[("all", "sector")] = (data, ["A", "B"])
        p = point(run_analysis({"mode": "history", "holdings": [{"code": "1", "date": "2025-04-02"}]}, h, b))
        self.assertIsNone(p["portfolio"])
        self.assertEqual(p["missing_funds"], ["000001.OF"])

    def test_csv_aliases_and_relative_config(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            csv = root / "portfolio.csv"
            csv.write_text("基金代码,持仓权重,调仓日期\n000001,30%,2025-02-01\n2,70%,2025-02-01\n", encoding="utf-8-sig")
            p = a.normalize_portfolio(a.read_portfolio(csv))
            self.assertAlmostEqual(p["groups"][0]["weights"]["000001.OF"], .3)
            (root / "a.xlsx").touch()
            (root / "b.h5").touch()
            config = root / "config.json"
            config.write_text(json.dumps({"workbook": "a.xlsx", "holdings_h5": "b.h5"}))
            with a.configured_sources(config) as (paths, metadata):
                self.assertEqual(paths["workbook"], root / "a.xlsx")
                self.assertEqual(metadata["holdings_h5"]["basename"], "b.h5")
                self.assertNotIn(str(root), json.dumps(metadata))


if __name__ == "__main__":
    unittest.main()
