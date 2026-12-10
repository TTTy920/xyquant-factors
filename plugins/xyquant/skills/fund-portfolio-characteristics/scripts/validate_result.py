#!/usr/bin/env python3
"""Validate analysis invariants and the official HTML without source access."""
from __future__ import annotations

import argparse
import html
import importlib.util
import json
import math
import re
import sys
import tempfile
from datetime import date
from html.parser import HTMLParser
from pathlib import Path

CONTRACT_VERSION = "1.0"
TOLERANCE = 1e-9
BENCHMARK_TOLERANCE = 1e-5
VIEWS = ("all", "top")
DIMENSIONS = ("sector", "industry", "style")


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def same_number(actual, expected, tolerance=TOLERANCE):
    return finite(actual) and finite(expected) and abs(actual - expected) <= tolerance


def valid_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return False
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def valid_code(value):
    return isinstance(value, str) and re.fullmatch(r"\d{6}\.OF", value) is not None


def validation_document():
    return {"valid": False, "contract_version": CONTRACT_VERSION, "errors": [], "warnings": [],
            "checks": {"dimensions": 0, "points": 0, "fund_records": 0,
                       "points_with_missing_funds": 0, "points_without_benchmark": 0,
                       "points_with_partial_benchmark": 0,
                       "report_payload_match": None, "report_template_match": None}}


def validate_result(result):
    """Return a deterministic validation document. Never repair the input."""
    outcome = validation_document()
    errors, checks = outcome["errors"], outcome["checks"]

    def require(condition, location, message):
        if not condition:
            errors.append(location + ": " + message)
        return bool(condition)

    def distribution(value, location, categories, allow_null=False, signed=False, sum_tolerance=None):
        if not require(isinstance(value, dict) and bool(value), location, "需要非空分类对象"):
            return False
        good = require(set(value).issubset(categories), location, "存在未声明的分类")
        for category, amount in value.items():
            if amount is None and allow_null:
                continue
            good = require(finite(amount) and (signed or amount >= 0), location + "." + str(category),
                           "必须为有限数值" if signed else "必须为有限非负数") and good
        known = [v for v in value.values() if finite(v)]
        if sum_tolerance is not None and good:
            good = require(bool(known) and abs(sum(known) - 1) <= sum_tolerance,
                           location, "已知分类之和必须为1") and good
        return good

    if not require(isinstance(result, dict), "result", "必须为对象"):
        return outcome
    try:
        json.dumps(result, allow_nan=False)
    except (ValueError, TypeError):
        errors.append("result: 必须为标准JSON，禁止NaN、Infinity或非JSON对象")
    meta, views = result.get("meta"), result.get("views")
    if not require(isinstance(meta, dict), "meta", "必须为对象"):
        return outcome
    if not require(isinstance(views, dict) and set(views) == set(VIEWS), "views", "必须恰有all和top"):
        views = views if isinstance(views, dict) else {}
    mode = meta.get("mode")
    require(mode in ("snapshot", "history"), "meta.mode", "必须为snapshot或history")
    require(meta.get("weighting") == "fund", "meta.weighting", "必须为fund")
    start, end = meta.get("start"), meta.get("end")
    dates_valid = require(valid_date(start) and valid_date(end), "meta", "start/end必须为完整ISO日期")
    if dates_valid:
        require(start <= end, "meta", "start不能晚于end")
    if meta.get("snapshot_date") is not None:
        require(valid_date(meta["snapshot_date"]), "meta.snapshot_date", "必须为完整ISO日期或null")
    groups = meta.get("normalized_holdings")
    if not require(isinstance(groups, list) and bool(groups), "meta.normalized_holdings", "必须为非空列表"):
        return outcome
    group_map = {}
    for index, group in enumerate(groups):
        where = "meta.normalized_holdings[%d]" % index
        if not require(isinstance(group, dict), where, "必须为对象"):
            continue
        group_date, weights = group.get("date"), group.get("weights")
        if not require(group_date is None or valid_date(group_date), where + ".date", "日期无效"):
            continue
        if mode == "history":
            require(valid_date(group_date), where + ".date", "history必须有日期")
        require(group_date not in group_map, where, "重复的权重日期")
        if not require(isinstance(weights, dict) and bool(weights), where + ".weights", "必须为非空对象"):
            continue
        for code, weight in weights.items():
            require(valid_code(code), where + ".weights", "基金代码必须为六位.OF")
            require(finite(weight) and weight > 0, where + ".weights." + str(code), "权重必须为有限正数")
        if all(finite(w) for w in weights.values()):
            require(same_number(sum(weights.values()), 1), where + ".weights", "归一权重之和必须为1")
        group_map[group_date] = weights
    if mode == "snapshot":
        require(len(groups) == 1, "meta.normalized_holdings", "snapshot必须仅有一组固定权重")
    history_dates = sorted(d for d in group_map if valid_date(d) and dates_valid and start <= d <= end)
    reference_dates = None

    for view in VIEWS:
        section = views.get(view, {})
        dimensions = section.get("dimensions", {}) if isinstance(section, dict) else {}
        if not require(isinstance(dimensions, dict) and set(dimensions) == set(DIMENSIONS),
                       "views." + view, "必须恰有sector、industry、style"):
            dimensions = dimensions if isinstance(dimensions, dict) else {}
        for dimension in DIMENSIONS:
            location = "views.%s.dimensions.%s" % (view, dimension)
            detail = dimensions.get(dimension)
            if not require(isinstance(detail, dict), location, "缺少维度对象"):
                continue
            checks["dimensions"] += 1
            categories, points = detail.get("categories"), detail.get("points")
            if not require(isinstance(categories, list) and bool(categories)
                           and all(isinstance(c, str) and c for c in categories), location + ".categories", "分类必须为非空文字列表"):
                continue
            require(len(categories) == len(set(categories)), location + ".categories", "分类不能重复")
            category_set = set(categories)
            if not require(isinstance(points, list) and bool(points), location + ".points", "必须为非空列表"):
                continue
            point_dates = [p.get("date") if isinstance(p, dict) else None for p in points]
            if require(all(valid_date(d) for d in point_dates), location + ".points", "分析日期无效"):
                require(all(a < b for a, b in zip(point_dates, point_dates[1:])), location, "日期必须严格递增且不重复")
                require(point_dates[0] == start and point_dates[-1] == end, location, "时间轴边界与meta不一致")
                if mode == "history":
                    require(point_dates == history_dates, location, "history日期须精确对应范围内用户持仓日期")
            if reference_dates is None:
                reference_dates = point_dates
            else:
                require(point_dates == reference_dates, location, "六维时间轴必须一致")
            require(type(meta.get("point_count")) is int and len(points) == meta.get("point_count"),
                    location, "点数与meta.point_count不一致")
            for index, point in enumerate(points):
                where = location + ".points[%d]" % index
                checks["points"] += 1
                if not require(isinstance(point, dict), where, "必须为对象"):
                    continue
                require({"date", "portfolio", "benchmark", "active", "coverage", "benchmark_date",
                         "funds", "missing_funds"}.issubset(point), where, "缺少必需的时点字段")
                analysis_date = point.get("date")
                weights = (next(iter(group_map.values()), {}) if mode == "snapshot"
                           else group_map.get(analysis_date, {}) if isinstance(analysis_date, str) else {})
                funds, missing = point.get("funds"), point.get("missing_funds")
                if not require(isinstance(funds, list), where + ".funds", "必须为列表"):
                    funds = []
                if not require(isinstance(missing, list) and all(valid_code(c) for c in missing),
                               where + ".missing_funds", "必须为基金代码列表"):
                    missing = []
                require(len(missing) == len(set(missing)), where + ".missing_funds", "不能重复")
                valid_funds, seen_codes = [], []
                for fund_index, fund in enumerate(funds):
                    fund_where = where + ".funds[%d]" % fund_index
                    checks["fund_records"] += 1
                    if not require(isinstance(fund, dict), fund_where, "必须为对象"):
                        continue
                    code, weight = fund.get("code"), fund.get("weight")
                    if not require(valid_code(code), fund_where + ".code", "代码无效"):
                        continue
                    seen_codes.append(code)
                    require(code in weights and same_number(weight, weights.get(code)), fund_where + ".weight", "与输入归一权重不一致")
                    available, report = fund.get("available_date"), fund.get("report_date")
                    require(valid_date(report), fund_where + ".report_date", "报告期必须为完整ISO日期")
                    require(valid_date(available) and valid_date(analysis_date) and available <= analysis_date,
                            fund_where + ".available_date", "可得日无效或晚于分析日")
                    dist_ok = distribution(fund.get("distribution"), fund_where + ".distribution", category_set,
                                           sum_tolerance=TOLERANCE)
                    if dist_ok and finite(weight):
                        valid_funds.append(fund)
                require(len(seen_codes) == len(set(seen_codes)), where + ".funds", "同一基金不能重复")
                require(set(missing) == set(weights) - set(seen_codes) and not set(missing).intersection(seen_codes)
                        and set(seen_codes).issubset(weights), where, "有效基金与缺失基金必须恰好分割输入正权重基金集合")
                expected_coverage = sum(f["weight"] for f in valid_funds)
                require(same_number(point.get("coverage"), expected_coverage), where + ".coverage", "不等于有效基金权重之和")
                portfolio, benchmark, active = point.get("portfolio"), point.get("benchmark"), point.get("active")
                if missing:
                    checks["points_with_missing_funds"] += 1
                    require(portfolio is None, where + ".portfolio", "缺少正权重基金时必须为null")
                else:
                    portfolio_ok = distribution(portfolio, where + ".portfolio", category_set, allow_null=True,
                                                sum_tolerance=TOLERANCE)
                    if portfolio_ok:
                        require(set(portfolio) == category_set, where + ".portfolio", "必须包含全部声明分类")
                        for category in categories:
                            amounts = [f["distribution"].get(category) for f in valid_funds]
                            expected = (sum(f["weight"] * f["distribution"][category] for f in valid_funds)
                                        if valid_funds and all(v is not None for v in amounts) else None)
                            actual = portfolio.get(category)
                            require(actual is None if expected is None else same_number(actual, expected),
                                    where + ".portfolio." + category, "不等于单基金归一分布按输入权重汇总，或错误填0")
                benchmark_date = point.get("benchmark_date")
                if benchmark_date is not None:
                    require(valid_date(benchmark_date) and valid_date(analysis_date) and benchmark_date <= analysis_date,
                            where + ".benchmark_date", "基准日期无效或晚于分析日")
                if benchmark is None:
                    checks["points_without_benchmark"] += 1
                else:
                    require(benchmark_date is not None, where + ".benchmark_date", "存在基准时必须有可得日")
                    distribution(benchmark, where + ".benchmark", category_set, allow_null=True,
                                 sum_tolerance=BENCHMARK_TOLERANCE)
                    if isinstance(benchmark, dict):
                        require(set(benchmark) == category_set, where + ".benchmark", "必须包含全部声明分类")
                        if any(v is None for v in benchmark.values()):
                            checks["points_with_partial_benchmark"] += 1
                if portfolio is None or benchmark is None:
                    require(active is None, where + ".active", "组合或基准缺失时必须为null")
                elif isinstance(portfolio, dict) and isinstance(benchmark, dict):
                    if distribution(active, where + ".active", category_set, allow_null=True, signed=True):
                        require(set(active) == category_set, where + ".active", "必须包含全部声明分类")
                        for category in categories:
                            p, b = portfolio.get(category), benchmark.get(category)
                            expected = p - b if finite(p) and finite(b) else None
                            actual = active.get(category)
                            require(actual is None if expected is None else same_number(actual, expected),
                                    where + ".active." + category, "必须为组合减基准且逐分类传播null")
    for key, message in (("points_with_missing_funds", "个维度时点缺少基金数据，组合及超配不可计算"),
                         ("points_without_benchmark", "个维度时点没有可用基准，超配不可计算"),
                         ("points_with_partial_benchmark", "个维度时点基准包含null分类，对应超配须保留null")):
        if checks[key]:
            outcome["warnings"].append(str(checks[key]) + message)
    outcome["valid"] = not errors
    return outcome


class ReportDataParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.blocks = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and attrs.get("id") == "report-data" and attrs.get("type") == "application/json":
            self.current = []

    def handle_data(self, data):
        if self.current is not None:
            self.current.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.current is not None:
            self.blocks.append("".join(self.current))
            self.current = None


def load_script(name):
    path = Path(__file__).with_name(name + ".py")
    if not path.is_file():
        raise ValueError("缺少必需脚本：" + path.name)
    spec = importlib.util.spec_from_file_location("fund_validation_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def validate_report(result, report_path, outcome=None):
    """Require matching embedded data and unmodified official renderer output."""
    outcome = validate_result(result) if outcome is None else outcome
    checks, errors = outcome["checks"], outcome["errors"]
    checks["report_payload_match"] = False
    checks["report_template_match"] = False
    try:
        content = Path(report_path).read_text(encoding="utf-8-sig")
        parser = ReportDataParser()
        parser.feed(content)
        if len(parser.blocks) != 1:
            raise ValueError("必须恰有一个application/json类型的report-data脚本块")
        embedded = json.loads(html.unescape(parser.blocks[0]))
        checks["report_payload_match"] = embedded == result
        if not checks["report_payload_match"]:
            errors.append("report: 嵌入JSON与analysis.json不一致")
        renderer = load_script("render_report")
        with tempfile.TemporaryDirectory(prefix="fund-report-validate-") as directory:
            expected_path = Path(directory) / "expected.html"
            renderer.render_report(result, expected_path)
            checks["report_template_match"] = content == expected_path.read_text(encoding="utf-8")
        if not checks["report_template_match"]:
            errors.append("report: HTML与官方模板生成结果不一致，禁止改写图表或嵌入数据")
    except (ValueError, OSError, ImportError) as error:
        errors.append("report: " + str(error))
    outcome["valid"] = not errors
    return outcome


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("analysis", type=Path, help="待验证analysis.json")
    parser.add_argument("--report", type=Path, help="同时核验report.html")
    parser.add_argument("--output", type=Path, help="默认analysis.json同目录validation.json")
    args = parser.parse_args(argv)
    try:
        result = json.loads(args.analysis.read_text(encoding="utf-8-sig"))
        outcome = validate_result(result)
        if args.report:
            outcome = validate_report(result, args.report, outcome)
    except (ValueError, OSError) as error:
        outcome = validation_document()
        outcome["errors"].append("analysis: " + str(error))
    output = args.output or args.analysis.parent / "validation.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(outcome, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    print("Validation %s: %s" % ("passed" if outcome["valid"] else "failed", output))
    return 0 if outcome["valid"] else 2


if __name__ == "__main__":
    sys.exit(main())
