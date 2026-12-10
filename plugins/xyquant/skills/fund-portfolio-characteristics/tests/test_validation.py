"""Fault injection tests for numerical, temporal, and report consistency checks."""
import copy
import importlib.util
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


v = module("validate_result")
renderer = module("render_report")


def fixture(mode="history"):
    dates = ["2025-01-01", "2025-02-01", "2025-03-01"]
    weights = {"000001.OF": .75, "000002.OF": .25}
    result = {"meta": {"name": "test &amp; <safe>", "mode": mode, "weighting": "fund",
                       "schema_version": "1.0", "start": dates[0], "end": dates[-1], "point_count": 3,
                       "snapshot_date": dates[-1] if mode == "snapshot" else None,
                       "normalized_holdings": [{"date": d, "weights": weights.copy()}
                                               for d in (dates if mode == "history" else [dates[-1]])]},
              "views": {}}
    for view in v.VIEWS:
        result["views"][view] = {"label": view, "dimensions": {}}
        for dimension in v.DIMENSIONS:
            points = []
            for d in dates:
                points.append({"date": d, "portfolio": {"A": .65, "B": .35},
                               "benchmark": {"A": .5, "B": .5}, "active": {"A": .15, "B": -.15},
                               "coverage": 1., "benchmark_date": "2024-12-01", "missing_funds": [],
                               "funds": [
                                   {"code": "000001.OF", "name": "one", "weight": .75,
                                    "available_date": "2024-12-01", "report_date": "2024-09-30",
                                    "distribution": {"A": .8, "B": .2}},
                                   {"code": "000002.OF", "name": "two", "weight": .25,
                                    "available_date": "2024-12-01", "report_date": "2024-09-30",
                                    "distribution": {"A": .2, "B": .8}},
                               ]})
            result["views"][view]["dimensions"][dimension] = {"label": dimension, "categories": ["A", "B"], "points": points}
    return result


def points(result):
    return result["views"]["all"]["dimensions"]["sector"]["points"]


class ValidationTests(unittest.TestCase):
    def assert_invalid(self, result, contains=None):
        checked = v.validate_result(result)
        self.assertFalse(checked["valid"])
        self.assertTrue(checked["errors"])
        if contains:
            self.assertIn(contains, "\n".join(checked["errors"]))

    def test_valid_history_and_snapshot(self):
        for mode in ("history", "snapshot"):
            checked = v.validate_result(fixture(mode))
            self.assertTrue(checked["valid"], checked["errors"])
            self.assertEqual(checked["checks"]["dimensions"], 6)
            self.assertEqual(checked["checks"]["points"], 18)
            self.assertEqual(checked["checks"]["fund_records"], 36)

    def test_tampered_weights_and_duplicate_funds(self):
        for mode in ("history", "snapshot"):
            result = fixture(mode)
            points(result)[1]["funds"][0]["weight"] = .8
            self.assert_invalid(result, "weight")
        result = fixture()
        points(result)[0]["funds"].append(copy.deepcopy(points(result)[0]["funds"][0]))
        self.assert_invalid(result, "不能重复")

    def test_future_availability_and_benchmark_dates(self):
        for target in ("fund", "benchmark"):
            result = fixture()
            if target == "fund":
                points(result)[0]["funds"][0]["available_date"] = "2025-01-02"
            else:
                points(result)[0]["benchmark_date"] = "2025-01-02"
            self.assert_invalid(result, "晚于分析日")

    def test_wrong_active_nonfinite_and_wrong_portfolio(self):
        result = fixture()
        points(result)[0]["active"] = copy.deepcopy(points(result)[0]["portfolio"])
        self.assert_invalid(result, "组合减基准")
        for invalid in (float("nan"), float("inf"), "alpha", True, -.1):
            result = fixture()
            points(result)[0]["funds"][0]["distribution"]["A"] = invalid
            self.assert_invalid(result, "有限")
        result = fixture()
        points(result)[0]["portfolio"] = {"A": .6, "B": .4}
        self.assert_invalid(result, "按输入权重汇总")

    def test_missing_propagation_and_coverage(self):
        result = fixture()
        p = points(result)[0]
        p["funds"].pop()
        p.update(missing_funds=["000002.OF"], coverage=.75, portfolio=None, active=None)
        checked = v.validate_result(result)
        self.assertTrue(checked["valid"], checked["errors"])
        self.assertTrue(checked["warnings"])
        p["coverage"] = 1
        self.assert_invalid(result, "coverage")
        p["coverage"] = .75
        p["portfolio"] = {"A": .8, "B": .2}
        self.assert_invalid(result, "必须为null")
        p["portfolio"] = None
        p["active"] = {"A": 0, "B": 0}
        self.assert_invalid(result, "必须为null")

    def test_partial_benchmark_null_not_zero(self):
        result = fixture()
        p = points(result)[0]
        p["benchmark"] = {"A": 1., "B": None}
        p["active"] = {"A": -.35, "B": None}
        self.assertTrue(v.validate_result(result)["valid"])
        p["active"]["B"] = 0
        self.assert_invalid(result, "逐分类传播null")

    def test_missing_dimension_and_history_missing_or_extra_dates(self):
        result = fixture()
        del result["views"]["top"]["dimensions"]["style"]
        self.assert_invalid(result, "style")
        for mutation in ("missing", "extra", "duplicate"):
            result = fixture()
            for view in result["views"].values():
                for dimension in view["dimensions"].values():
                    ps = dimension["points"]
                    if mutation == "missing":
                        ps.pop(1)
                    else:
                        inserted = copy.deepcopy(ps[0])
                        inserted["date"] = "2025-01-15" if mutation == "extra" else ps[0]["date"]
                        ps.insert(1, inserted)
            result["meta"]["point_count"] = 2 if mutation == "missing" else 4
            self.assert_invalid(result, "history日期")

    def test_shape_errors_are_reported(self):
        for result in (None, {}, {"meta": {}}, {"meta": fixture()["meta"], "views": []}):
            self.assert_invalid(result)

    def test_official_report_and_tampered_data_or_template(self):
        result = fixture()
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "report.html"
            renderer.render_report(result, report)
            original = report.read_text(encoding="utf-8")
            checked = v.validate_report(result, report)
            self.assertTrue(checked["valid"], checked["errors"])
            self.assertTrue(checked["checks"]["report_payload_match"])
            self.assertTrue(checked["checks"]["report_template_match"])
            altered = copy.deepcopy(result)
            altered["meta"]["name"] = "wrong portfolio"
            renderer.render_report(altered, report)
            checked = v.validate_report(result, report)
            self.assertFalse(checked["valid"])
            self.assertFalse(checked["checks"]["report_payload_match"])
            report.write_text(original + "\n<script>window.fake=true;</script>", encoding="utf-8")
            checked = v.validate_report(result, report)
            self.assertFalse(checked["valid"])
            self.assertTrue(checked["checks"]["report_payload_match"])
            self.assertFalse(checked["checks"]["report_template_match"])

    def test_cli_emits_validation_and_exit_status(self):
        with tempfile.TemporaryDirectory() as directory:
            analysis = Path(directory) / "analysis.json"
            result = fixture()
            analysis.write_text(json.dumps(result), encoding="utf-8")
            self.assertEqual(v.main([str(analysis)]), 0)
            saved = json.loads((analysis.parent / "validation.json").read_text(encoding="utf-8"))
            self.assertTrue(saved["valid"])
            points(result)[0]["active"]["A"] = 100
            analysis.write_text(json.dumps(result), encoding="utf-8")
            self.assertEqual(v.main([str(analysis)]), 2)
            self.assertFalse(json.loads((analysis.parent / "validation.json").read_text(encoding="utf-8"))["valid"])

    def test_engine_rejects_existing_output_before_reading_inputs(self):
        engine = module("analyze_portfolio")
        with tempfile.TemporaryDirectory() as directory:
            existing = Path(directory) / "report.html"
            existing.write_text("original", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "新的输出目录"):
                engine.main(["--config", "absent.json", "--portfolio", "absent.json", "--output", directory])
            self.assertEqual(existing.read_text(encoding="utf-8"), "original")

    def test_engine_missing_renderer_fails_with_validation_only(self):
        engine = module("analyze_portfolio")
        is_file = Path.is_file
        def renderer_absent(path):
            return False if path.name == "render_report.py" else is_file(path)
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(engine, "read_portfolio", return_value={"holdings": [{"code": "000001.OF"}]}), \
                    patch.object(engine, "configured_sources") as sources, \
                    patch.object(engine, "load_data", return_value=({}, {}, {})), \
                    patch.object(engine, "analyze", return_value=fixture()), \
                    patch.object(Path, "is_file", renderer_absent):
                sources.return_value.__enter__.return_value = ({}, {})
                with self.assertRaisesRegex(ValueError, "结果校验失败"):
                    engine.main(["--config", "mock", "--portfolio", "mock", "--output", directory])
            validation = json.loads((Path(directory) / "validation.json").read_text(encoding="utf-8"))
            self.assertFalse(validation["valid"])
            self.assertTrue(any("render_report.py" in message for message in validation["errors"]))
            self.assertFalse((Path(directory) / "analysis.json").exists())


if __name__ == "__main__":
    unittest.main()
