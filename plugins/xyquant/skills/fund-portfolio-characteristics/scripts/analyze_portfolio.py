#!/usr/bin/env python3
"""Analyze supplied fund weights using only the configured workbook and holdings HDF5."""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import re
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

import numpy as np
import pandas as pd


VIEWS = {"all": "全部持仓", "top": "重仓持仓"}
DIMENSIONS = {"sector": "板块", "industry": "行业", "style": "风格"}
HDF_KEYS = {
    ("all", "sector"): "cat-all", ("top", "sector"): "cat-top",
    ("all", "industry"): "ind_all", ("top", "industry"): "ind_top",
    ("all", "style"): "sty_all", ("top", "style"): "sty_top",
}
ALIASES = {
    "code": ("code", "fund_code", "基金代码", "证券代码"),
    "weight": ("weight", "持仓权重", "组合权重", "权重"),
    "date": ("date", "调仓日期", "持仓日期", "日期"),
}


def normalize_code(value):
    """Accept a six-digit code, numeric code, or .OF code; never infer another market."""
    if value is None or isinstance(value, bool):
        raise ValueError("基金代码不能为空")
    text = str(value).strip().upper()
    match = re.fullmatch(r"(\d{1,6})(?:\.0+|\.OF)?", text)
    if not match:
        raise ValueError("无效基金代码：%s" % text)
    return match.group(1).zfill(6) + ".OF"


def source_code(value):
    # The archive includes legacy identifiers such as 100016!1.OF. Preserve
    # these verbatim; stripping the suffix would merge distinct historical funds.
    try:
        return normalize_code(value)
    except ValueError:
        return str(value).strip().upper()


def parse_date(value, label="日期"):
    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip()
    if re.fullmatch(r"\d{8}", text):
        text = text[:4] + "-" + text[4:6] + "-" + text[6:]
    if not re.match(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:$|[ T])", text):
        raise ValueError("%s必须包含完整年份、月份和日期" % label)
    try:
        result = pd.Timestamp(text)
        if pd.isna(result) or result.tzinfo is not None:
            raise ValueError()
        return result.normalize()
    except (ValueError, TypeError):
        raise ValueError("%s必须为有效、无时区的日期" % label)


def parse_input_date(value, label="日期"):
    """User dates are date-only ISO strings; source timestamps use parse_date."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value.strip()):
        raise ValueError("%s必须是 YYYY-MM-DD 格式的日期字符串，不含时间" % label)
    return parse_date(value.strip(), label)


def validate_input_columns(columns, label="持仓"):
    allowed = {alias for aliases in ALIASES.values() for alias in aliases}
    unknown = set(columns) - allowed
    if unknown:
        raise ValueError("%s包含不支持的字段：%s" % (label, "、".join(sorted(map(str, unknown)))))
    for name, aliases in ALIASES.items():
        present = [alias for alias in aliases if alias in columns]
        if len(present) > 1:
            raise ValueError("%s的 %s 字段只能使用一个名称，不能同时提供：%s" % (label, name, "、".join(present)))


def iso(value):
    return value.strftime("%Y-%m-%d") if value is not None and not pd.isna(value) else None


def field(row, name):
    for alias in ALIASES[name]:
        if alias in row:
            value = row[alias]
            if value is not None and str(value).strip() != "":
                return value
    return None


def parse_weight(value):
    if value is None or str(value).strip() == "":
        return None
    if isinstance(value, bool):
        raise ValueError("权重必须为有限非负数")
    try:
        text = str(value).strip()
        result = float(text[:-1]) / 100 if text.endswith("%") else float(text)
    except (ValueError, TypeError):
        raise ValueError("权重必须为有限非负数")
    if not math.isfinite(result) or result < 0:
        raise ValueError("权重必须为有限非负数")
    return result


def normalize_portfolio(payload):
    if not isinstance(payload, dict):
        raise ValueError("组合输入必须为对象")
    allowed = {"name", "mode", "holdings", "start", "end", "weighting"}
    unknown = set(payload) - allowed
    if unknown:
        raise ValueError("组合包含不支持的字段：%s" % "、".join(sorted(map(str, unknown))))
    if not isinstance(payload.get("holdings"), list) or not payload["holdings"]:
        raise ValueError("组合必须提供非空 holdings 列表")
    if "name" in payload and not isinstance(payload["name"], str):
        raise ValueError("name 必须为字符串；未命名时请省略该字段")
    weighting = payload.get("weighting", "fund")
    if weighting != "fund":
        raise ValueError("仅支持 weighting=fund：先单基金归一，再按组合权重汇总")
    rows = []
    for row in payload["holdings"]:
        if not isinstance(row, dict):
            raise ValueError("每条 holdings 必须为对象")
        validate_input_columns(row)
        raw_weight = field(row, "weight")
        rows.append({"code": normalize_code(field(row, "code")),
                     "date": parse_input_date(field(row, "date")),
                     "weight": parse_weight(raw_weight),
                     "percent_weight": isinstance(raw_weight, str) and raw_weight.strip().endswith("%")})
    dated = [r["date"] is not None for r in rows]
    if any(dated) and not all(dated):
        raise ValueError("持仓日期不能部分填写、部分缺失")
    missing_weights = [r["weight"] is None for r in rows]
    if any(missing_weights) and not all(missing_weights):
        raise ValueError("持仓权重不能部分缺失")
    dates = sorted(set(r["date"] for r in rows if r["date"] is not None))
    mode = payload.get("mode", "auto")
    if mode == "auto":
        mode = "history" if len(dates) > 1 else "snapshot"
    if mode not in ("snapshot", "history"):
        raise ValueError("mode 仅支持 auto、snapshot、history")
    if mode == "history" and not dates:
        raise ValueError("history 模式需要每条持仓的日期")
    if mode == "snapshot" and len(dates) > 1:
        raise ValueError("snapshot 模式只能提供一组固定权重")
    groups = []
    for date in dates or [None]:
        selected = [r for r in rows if r["date"] == date]
        absent = [r["weight"] is None for r in selected]
        if any(absent) and not all(absent):
            raise ValueError("同一组持仓权重不能部分缺失")
        units = {r["percent_weight"] for r in selected if r["weight"] is not None}
        if len(units) > 1:
            raise ValueError("同一日期组不能混用百分数字符串和纯数字权重；请统一表示方式")
        weights = {}
        for row in selected:
            code = row["code"]
            if all(absent):
                weights[code] = 1.0  # No weights means equal weight per distinct fund.
            else:
                weights[code] = weights.get(code, 0.0) + row["weight"]
        weights = {c: w for c, w in weights.items() if w > 0}
        total = sum(weights.values())
        if not math.isfinite(total) or total <= 0:
            raise ValueError("每组持仓权重合计必须大于0且有限")
        groups.append({"date": date, "weights": {c: w / total for c, w in sorted(weights.items())},
                       "input_weight_sum": total, "equal_weight": all(absent)})
    start, end = parse_input_date(payload.get("start"), "start"), parse_input_date(payload.get("end"), "end")
    if start is not None and end is not None and start > end:
        raise ValueError("start 不能晚于 end")
    return {"name": str(payload.get("name") or "自定义基金组合"), "mode": mode,
            "weighting": "fund", "groups": groups, "start": start, "end": end,
            "snapshot_date": dates[0] if mode == "snapshot" and dates else None}


def read_portfolio(path):
    path = Path(path)
    if path.suffix.lower() == ".csv":
        import csv

        rows = []
        try:
            with path.open(encoding="utf-8-sig", newline="") as handle:
                reader = csv.reader(handle, strict=True)
                columns = next(reader, None)
                if not columns:
                    raise ValueError("CSV必须包含表头")
                if len(columns) != len(set(columns)):
                    raise ValueError("CSV不允许重复列名")
                validate_input_columns(columns, "CSV")
                for values in reader:
                    if not values:  # Preserve the previous reader's blank-line behavior.
                        continue
                    if len(values) != len(columns):
                        raise ValueError("CSV第%d行的字段数量与表头不一致" % reader.line_num)
                    rows.append(dict(zip(columns, values)))
        except csv.Error as error:
            raise ValueError("CSV格式无效：%s" % error) from error
        return {"name": path.stem, "mode": "auto", "holdings": rows}

    def unique_fields(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("JSON不允许重复字段：%s" % key)
            result[key] = value
        return result

    with path.open(encoding="utf-8-sig") as handle:
        return json.load(handle, object_pairs_hook=unique_fields)


class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlparse(newurl).scheme != "https":
            raise ValueError("数据源只允许 HTTPS 重定向")
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None and urlparse(req.full_url).netloc != urlparse(newurl).netloc:
            new_req.remove_header("Authorization")
        return new_req


@contextmanager
def configured_sources(config_path):
    """Resolve local paths relative to config; URLs/auth never enter the result."""
    config_path = Path(config_path).resolve()
    with config_path.open(encoding="utf-8-sig") as handle:
        config = json.load(handle)
    resolved, metadata = {}, {}
    with tempfile.TemporaryDirectory(prefix="fund-analysis-") as directory:
        for key, suffix in (("workbook", ".xlsx"), ("holdings_h5", ".h5")):
            value = os.environ.get("FUND_ANALYSIS_" + key.upper()) or config.get(key)
            if not value:
                raise ValueError("配置缺少 %s" % key)
            value = str(value)
            parsed = urlparse(value)
            if parsed.scheme in ("https", "http"):
                if parsed.scheme != "https" or parsed.username or parsed.password:
                    raise ValueError("%s 数据地址必须为不含用户名密码的 HTTPS URL" % key)
                target = Path(directory) / (key + suffix)
                token = (os.environ.get("FUND_ANALYSIS_" + key.upper() + "_BEARER_TOKEN")
                         or os.environ.get("FUND_ANALYSIS_BEARER_TOKEN"))
                headers = {"Authorization": "Bearer " + token} if token else {}
                try:
                    with build_opener(SafeRedirect()).open(Request(value, headers=headers), timeout=60) as response:
                        with target.open("wb") as output:
                            shutil.copyfileobj(response, output)
                except Exception as error:
                    raise ValueError("%s 下载失败（%s）；请检查地址、访问权限及认证环境变量" %
                                     (key, type(error).__name__)) from None
                # Remote paths can themselves contain credentials. Use a neutral basename.
                metadata[key] = {"basename": key + suffix, "location_type": "https"}
            else:
                target = Path(value).expanduser()
                if not target.is_absolute():
                    target = config_path.parent / target
                target = target.resolve()
                if not target.is_file():
                    raise ValueError("%s 本地数据文件不存在" % key)
                metadata[key] = {"basename": target.name, "location_type": "local"}
            resolved[key] = target
        yield resolved, metadata


def prepare_holdings(frame):
    if not {"报告期", "date", "基金代码"}.issubset(set(frame.index.names)):
        raise ValueError("HDF5 持仓索引必须包含 报告期、date、基金代码")
    categories = list(frame.columns)
    if not categories or any(not isinstance(c, str) for c in categories):
        raise ValueError("HDF5 分类列必须为非空文本名称")
    data = frame.reset_index().rename(columns={"报告期": "report_date", "基金代码": "code"})
    data["code"] = data["code"].map({code: source_code(code) for code in data["code"].unique()})
    for key in ("date", "report_date"):
        data[key] = pd.to_datetime(data[key], errors="raise").dt.normalize()
        if data[key].isna().any() or data[key].dt.tz is not None:
            raise ValueError("HDF5 的可得日期和报告期不得缺失")
    data[categories] = data[categories].apply(pd.to_numeric, errors="raise")
    data = data.sort_values(["code", "date", "report_date"])
    if data.duplicated(["code", "date"]).any():
        raise ValueError("HDF5 存在重复基金和可得日记录")
    return data, categories


def prepare_benchmark(frame):
    if frame.empty:
        return pd.DataFrame(), []
    date_column = next((c for c in ("date", "日期", "调仓日期") if c in frame), frame.columns[0])
    data = frame.rename(columns={date_column: "date"}).copy()
    data = data.dropna(subset=["date"])
    data["date"] = data["date"].map(parse_date)
    categories = [c for c in data if c != "date"]
    data[categories] = data[categories].apply(pd.to_numeric, errors="raise")
    if data["date"].duplicated().any():
        raise ValueError("基准表存在重复日期")
    values = data[categories].to_numpy(dtype=float)
    if np.isinf(values).any() or (values[np.isfinite(values)] < 0).any():
        raise ValueError("基准必须是非负分布，不能直接传入超配差值")
    totals = data[categories].sum(axis=1, min_count=1)
    if ((totals - 1).abs().dropna() > 1e-5).any():
        raise ValueError("基准分布的非缺失分类合计必须为1；不会自动归一或填0")
    return data.sort_values("date"), categories


@contextmanager
def open_holdings_store(path):
    """Old Windows HDF5 builds cannot open a Unicode absolute pathname."""
    path = Path(path).resolve()
    previous_directory = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="fund-hdf-") as directory:
        if not path.name.isascii():
            target = Path(directory) / "holdings.h5"
            shutil.copyfile(path, target)
            path = target
        try:
            os.chdir(str(path.parent))
            with pd.HDFStore(path.name, mode="r") as store:
                yield store
        finally:
            os.chdir(str(previous_directory))


def load_data(paths):
    holdings, benchmarks, names = {}, {}, {}
    with open_holdings_store(paths["holdings_h5"]) as store:
        for key, source_key in HDF_KEYS.items():
            if "/" + source_key not in store.keys():
                raise ValueError("HDF5 缺少必要数据表 %s" % source_key)
            holdings[key] = prepare_holdings(store[source_key])
    with pd.ExcelFile(paths["workbook"]) as workbook:
        for view in VIEWS:
            for dimension, label in DIMENSIONS.items():
                sheet = label + "超配-" + ("全仓" if view == "all" else "重仓")
                if sheet in workbook.sheet_names:
                    benchmarks[(view, dimension)] = prepare_benchmark(pd.read_excel(workbook, sheet_name=sheet))
                else:
                    benchmarks[(view, dimension)] = (pd.DataFrame(), [])
        if "策略持仓" in workbook.sheet_names:
            # These rows supply names only, never user weights or historical allocations.
            info = pd.read_excel(workbook, sheet_name="策略持仓")
            name_column = next((c for c in ("基金名称", "基金简称") if c in info), None)
            if "基金代码" in info and name_column:
                if "调仓日期" in info:
                    info = info.sort_values("调仓日期", ascending=False)
                for _, row in info.iterrows():
                    if pd.notna(row[name_column]):
                        names.setdefault(source_code(row["基金代码"]), str(row[name_column]))
    return holdings, benchmarks, names


def analysis_schedule(spec, holdings, benchmarks):
    if spec["mode"] == "history":
        schedule = [(g["date"], g["weights"]) for g in spec["groups"]
                    if (spec["start"] is None or g["date"] >= spec["start"])
                    and (spec["end"] is None or g["date"] <= spec["end"])]
    else:
        weights = spec["groups"][0]["weights"]
        dates = set()
        all_dates = set()
        for data, _ in holdings.values():
            all_dates.update(data["date"])
            dates.update(data.loc[data["code"].isin(weights), "date"])
        for data, _ in benchmarks.values():
            if not data.empty:
                dates.update(data["date"])
                all_dates.update(data["date"])
        end = spec["end"] if spec["end"] is not None else spec["snapshot_date"]
        if end is None:
            end = max(all_dates) if all_dates else None
        if end is None:
            raise ValueError("数据源无日期，无法确定 snapshot 回溯截止日")
        if spec["start"] is not None and spec["start"] > end:
            raise ValueError("start 晚于 snapshot 截止日")
        dates.add(end)
        if spec["start"] is not None:
            dates.add(spec["start"])
        dates = sorted(d for d in dates if d <= end and (spec["start"] is None or d >= spec["start"]))
        schedule = [(d, weights) for d in dates]
    if not schedule:
        raise ValueError("所选日期范围内没有分析时点")
    return schedule


def analyze_point(date, weights, fund_groups, source_categories, benchmark, benchmark_categories, categories, names):
    funds, missing = [], []
    portfolio = {c: 0.0 if c in source_categories else None for c in categories}
    for code, weight in weights.items():
        history = fund_groups.get(code)
        rows = history.loc[history["date"] <= date] if history is not None else pd.DataFrame()
        if rows.empty:
            missing.append(code)
            continue
        row = rows.iloc[-1]  # availability date first; report date only breaks a tie.
        values = row[source_categories].to_numpy(dtype=float)
        total = values.sum()
        if not np.isfinite(values).all() or (values < 0).any() or not math.isfinite(total) or total <= 0:
            missing.append(code)
            continue
        distribution = {c: float(v / total) for c, v in zip(source_categories, values)}
        funds.append({"code": code, "name": names.get(code, code), "weight": weight,
                      "available_date": iso(row["date"]), "report_date": iso(row["report_date"]),
                      "distribution": distribution})
        for category, value in distribution.items():
            portfolio[category] += weight * value
    coverage = min(1.0, max(0.0, sum(f["weight"] for f in funds)))
    if missing:
        portfolio = None  # Never silently renormalize a smaller fund universe.
    benchmark_value, benchmark_date = None, None
    if not benchmark.empty:
        rows = benchmark.loc[benchmark["date"] <= date]
        if not rows.empty:
            row = rows.iloc[-1]
            benchmark_date = iso(row["date"])
            benchmark_value = {c: (float(row[c]) if c in benchmark_categories and pd.notna(row[c]) else None)
                               for c in categories}
            if all(v is None for v in benchmark_value.values()):
                benchmark_value = None
    active = None
    if portfolio is not None and benchmark_value is not None:
        active = {c: (portfolio[c] - benchmark_value[c]
                      if portfolio[c] is not None and benchmark_value[c] is not None else None)
                  for c in categories}
    return {"date": iso(date), "portfolio": portfolio, "benchmark": benchmark_value, "active": active,
            "coverage": coverage, "benchmark_date": benchmark_date, "funds": funds, "missing_funds": missing}


def analyze(spec, holdings, benchmarks, names=None, sources=None):
    schedule = analysis_schedule(spec, holdings, benchmarks)
    result = {"meta": {"schema_version": "1.0", "validation_contract_version": "1.0",
                       "name": spec["name"], "mode": spec["mode"],
                       "weighting": "fund", "benchmark_name": "万得偏股基金指数 885001.WI",
                       "interpretation": ("固定权重的历史特征回溯，不代表组合真实历史持仓或收益回测"
                                          if spec["mode"] == "snapshot" else "仅分析用户提供的各期持仓，未补齐缺失期"),
                       "start": iso(schedule[0][0]), "end": iso(schedule[-1][0]),
                       "snapshot_date": iso(spec["snapshot_date"]), "point_count": len(schedule),
                       "sources": sources or {}, "source_coverage": {},
                       "normalized_holdings": [{"date": iso(g["date"]), "weights": g["weights"],
                                                "input_weight_sum": g["input_weight_sum"],
                                                "equal_weight": g["equal_weight"]} for g in spec["groups"]],
                       "notes": ["组合分布=各基金分类市值先归一后按输入持仓权重加权；基金规模不参与加权。",
                                 "两种持仓口径、三种维度独立按真实可得日期向前匹配，并展示使用的报告期。",
                                 "工作簿中名称含超配的六张来源表是基准分布；超配由组合减基准重新计算。",
                                 "基准缺失类别保留null；任一正权重基金缺少有效数据时组合及超配整体为null。",
                                 "分类占比以该基金该维度已分类市值合计为分母，不等于基金总资产中的仓位。"]},
              "views": {}}
    for view, label in VIEWS.items():
        result["views"][view] = {"label": label, "dimensions": {}}
        for dimension, dimension_label in DIMENSIONS.items():
            data, source_categories = holdings[(view, dimension)]
            benchmark, benchmark_categories = benchmarks.get((view, dimension), (pd.DataFrame(), []))
            categories = list(dict.fromkeys(source_categories + benchmark_categories))
            selected_codes = set(code for _, weights in schedule for code in weights)
            groups = {code: group for code, group in data.loc[data.code.isin(selected_codes)].groupby("code")}
            points = [analyze_point(date, weights, groups, source_categories, benchmark, benchmark_categories,
                                    categories, names or {}) for date, weights in schedule]
            result["views"][view]["dimensions"][dimension] = {
                "label": dimension_label, "categories": categories, "points": points}
            complete = [p["date"] for p in points if p["portfolio"] is not None]
            comparable = [p["date"] for p in points if p["active"] is not None]
            result["meta"]["source_coverage"][view + "." + dimension] = {
                "holdings_available_start": iso(data["date"].min()), "holdings_available_end": iso(data["date"].max()),
                "report_start": iso(data["report_date"].min()), "report_end": iso(data["report_date"].max()),
                "fund_count": int(data["code"].nunique()),
                "benchmark_start": iso(benchmark["date"].min()) if not benchmark.empty else None,
                "benchmark_end": iso(benchmark["date"].max()) if not benchmark.empty else None,
                "portfolio_complete_points": len(complete), "comparable_points": len(comparable),
                "portfolio_complete_start": complete[0] if complete else None,
                "portfolio_complete_end": complete[-1] if complete else None}
    return result


def summary_markdown(result, view="all"):
    """Produce the fixed chat summary at meta.end, without selecting a fuller date."""
    if view not in ("all", "top"):
        raise ValueError("摘要 view 仅支持 all 或 top")
    if view not in result.get("views", {}):
        raise ValueError("分析结果不存在摘要口径：" + view)
    meta = result.get("meta", {})
    end = meta.get("end")
    dimensions = result["views"][view].get("dimensions", {})

    def text(value):
        if value is None or value == "":
            return "缺失"
        value = re.sub(r"[\r\n\u2028\u2029]+", " / ", str(value))
        value = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        return re.sub(r"([\\|`*_\[\]()])", r"\\\1", value)

    def numeric(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)

    def percent(value):
        return "%.2f%%" % (value * 100) if numeric(value) else "缺失"

    def difference(value):
        return "%+.2f pp" % (value * 100) if numeric(value) else "缺失"

    def values(point, key):
        value = point.get(key)
        return value if isinstance(value, dict) else {}

    def ranked(distribution):
        return sorted(((str(c), v) for c, v in distribution.items() if numeric(v)),
                      key=lambda item: (-item[1], item[0]))

    def date_range(items):
        dates = sorted(set(str(item) for item in items if item))
        return text(dates[0]) if len(dates) == 1 else " 至 ".join(map(text, (dates[0], dates[-1]))) if dates else "缺失"

    # Exact matching is intentional: neither point order nor completeness selects the date.
    current = {key: next((p for p in dimensions.get(key, {}).get("points", [])
                         if end is not None and p.get("date") == end), {})
               for key in DIMENSIONS}

    def missing_text(point):
        missing = point.get("missing_funds")
        return "、".join(text(c) for c in sorted(map(str, missing))) if missing else "无" if missing == [] else "缺失"

    def unavailable(point):
        return "缺失（不可计算；覆盖率 %s，缺失基金：%s）" % (percent(point.get("coverage")), missing_text(point))

    mode = {"snapshot": "固定权重历史回溯", "history": "逐期持仓分析"}.get(meta.get("mode"), "缺失")
    lines = ["**基金组合特征｜%s**" % text(meta.get("name")), "",
             "模式：%s；历史区间：%s 至 %s，共 %s 期。" %
             (mode, text(meta.get("start")), text(end), text(meta.get("point_count"))), "",
             "当前分析日：%s；持仓口径：%s。" % (text(end), VIEWS[view]), "",
             "先将单基金持仓归一，再按组合权重汇总；不按基金规模加权。%s不是含债券、现金的基金总资产比例。" %
             ("已分类股票内部分布，" if view == "all" else "已分类重仓股票内部分布，")]
    if meta.get("mode") == "snapshot":
        lines.extend(["", "固定权重历史回溯不代表组合真实历史持仓或收益回测。"])
    groups = meta.get("normalized_holdings") or []
    equal_count = sum(g.get("equal_weight") is True for g in groups)
    normalized_count = sum(g.get("equal_weight") is not True and numeric(g.get("input_weight_sum"))
                           and not math.isclose(g["input_weight_sum"], 1, rel_tol=1e-9, abs_tol=1e-12)
                           for g in groups)
    assumptions = []
    if equal_count:
        assumptions.append("%d 组未提供权重，按不同基金等权" % equal_count)
    if normalized_count:
        assumptions.append("%d 组输入权重合计不为 1，已按合计归一" % normalized_count)
    if not assumptions:
        assumptions.append("输入比例不作额外调整" if groups and all(numeric(g.get("input_weight_sum")) for g in groups)
                           else "权重假设记录缺失")
    lines.extend(["", "权重处理：" + "；".join(assumptions) + "。", "", "板块分布：", "",
                  "|板块|组合|基准 885001|超低配|", "|---|---:|---:|---:|"])
    sector = current["sector"]
    categories = set(dimensions.get("sector", {}).get("categories", []))
    for key in ("portfolio", "benchmark", "active"):
        categories.update(values(sector, key))
    for category in sorted(categories, key=str):
        lines.append("|%s|%s|%s|%s|" % (text(category), percent(values(sector, "portfolio").get(category)),
                     percent(values(sector, "benchmark").get(category)), difference(values(sector, "active").get(category))))
    if not categories:
        lines.append("|缺失|缺失|缺失|缺失|")
    if not ranked(values(sector, "portfolio")):
        lines.extend(["", "板块组合：" + unavailable(sector) + "。"])
    lines.extend(["", "行业与风格：", "", "|维度|组合占比前三|超配最多|低配最多|", "|---|---|---|---|"])
    for key in ("industry", "style"):
        point = current[key]
        leading = ranked(values(point, "portfolio"))[:3]
        leading_text = "、".join("%s %s" % (text(c), percent(v)) for c, v in leading) or unavailable(point)
        active = ranked(values(point, "active"))
        positive = next(((c, v) for c, v in active if v > 0), None)
        negative = next(iter(sorted(((c, v) for c, v in active if v < 0), key=lambda item: (item[1], item[0]))), None)
        def extreme(item):
            return "%s %s" % (text(item[0]), difference(item[1])) if item else "无" if active else "缺失（不可比较）"
        lines.append("|%s|%s|%s|%s|" % (DIMENSIONS[key], leading_text, extreme(positive), extreme(negative)))
    for key, point in current.items():
        unknown = {str(c) for field_name in ("portfolio", "benchmark", "active")
                   for c, v in values(point, field_name).items() if not numeric(v)}
        if unknown:
            lines.extend(["", "%s部分分类缺失：%s；排名与极值仅覆盖已知分类。" %
                          (DIMENSIONS[key], "、".join(text(c) for c in sorted(unknown)))])
    lines.extend(["", "当前期数据日期与覆盖：", "",
                  "|维度|组合覆盖率|源可得日范围|持仓报告期范围|基准可得日|缺失基金|",
                  "|---|---:|---|---|---|---|"])
    for key, point in current.items():
        funds = point.get("funds") or []
        lines.append("|%s|%s|%s|%s|%s|%s|" % (DIMENSIONS[key], percent(point.get("coverage")),
                     date_range(f.get("available_date") for f in funds), date_range(f.get("report_date") for f in funds),
                     text(point.get("benchmark_date")), missing_text(point)))
    # Preserve missing funds in the single-fund table using the current input weights.
    group = groups[0] if meta.get("mode") == "snapshot" and len(groups) == 1 else next(
        (g for g in groups if end is not None and g.get("date") == end), {})
    weights = {str(c): w for c, w in (group.get("weights") or {}).items()}
    details = {key: {str(f["code"]): f for f in point.get("funds", []) if f.get("code") is not None}
               for key, point in current.items()}
    codes = set(weights)
    for key, point in current.items():
        codes.update(str(c) for c in point.get("missing_funds", []))
        for code, fund in details[key].items():
            codes.add(code)
            weights.setdefault(code, fund.get("weight"))
    codes = sorted(codes, key=lambda code: (-weights[code] if numeric(weights.get(code)) else math.inf, code))
    lines.extend(["", "单基金自身特征（各维度第一分类；按组合权重降序、代码升序）：", "",
                  "|基金|组合权重|板块第一|行业第一|风格第一|", "|---|---:|---|---|---|"])
    for code in codes[:10]:
        fund = next((details[key][code] for key in DIMENSIONS if code in details[key]), {})
        name = fund.get("name")
        fund_label = text(code) + (" " + text(name) if name and str(name) != code else "")
        row = [fund_label, percent(weights.get(code))]
        for key in DIMENSIONS:
            own = ranked(values(details[key].get(code, {}), "distribution"))
            row.append("%s %s" % (text(own[0][0]), percent(own[0][1])) if own else "缺失")
        lines.append("|" + "|".join(row) + "|")
    if not codes:
        lines.append("|缺失|缺失|缺失|缺失|缺失|")
    if len(codes) > 10:
        lines.extend(["", "共 %d 只基金，表中展示前 10 只，其余 %d 只见 HTML。" % (len(codes), len(codes) - 10)])
    lines.extend(["", "基准使用底稿提供的 885001 分布；超低配为组合减基准，单位为百分点（pp）。空值保留为缺失，未填为 0。", ""])
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, help="JSON，包含workbook和holdings_h5")
    parser.add_argument("--portfolio", required=True, help="组合JSON或CSV")
    parser.add_argument("--output", required=True, help="结果目录")
    parser.add_argument("--summary-view", choices=("all", "top"), default="all", help="聊天摘要持仓口径，默认all")
    args = parser.parse_args(argv)
    output = Path(args.output).resolve()
    if any((output / name).exists() for name in ("analysis.json", "summary.md", "report.html", "validation.json")):
        raise ValueError("输出目录已有分析产物；请使用新的输出目录，避免覆盖或混入旧报告")
    spec = normalize_portfolio(read_portfolio(args.portfolio))
    with configured_sources(args.config) as (paths, sources):
        holdings, benchmarks, names = load_data(paths)
        result = analyze(spec, holdings, benchmarks, names, sources)
    output.mkdir(parents=True, exist_ok=True)
    validator_path = Path(__file__).with_name("validate_result.py")
    if not validator_path.is_file():
        raise ValueError("缺少必需脚本：validate_result.py")
    validator_spec = importlib.util.spec_from_file_location("fund_result_validator", validator_path)
    validator = importlib.util.module_from_spec(validator_spec)
    validator_spec.loader.exec_module(validator)
    validation = validator.validate_result(result)
    renderer = Path(__file__).with_name("render_report.py")
    if not renderer.is_file():
        validation["errors"].append("缺少必需脚本：render_report.py，不能只输出JSON")
        validation["valid"] = False
    validation_path = output / "validation.json"
    validation_path.write_text(json.dumps(validation, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    if not validation["valid"]:
        raise ValueError("结果校验失败；请查看validation.json")
    (output / "analysis.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    (output / "summary.md").write_text(summary_markdown(result, args.summary_view), encoding="utf-8")
    module_spec = importlib.util.spec_from_file_location("fund_report_renderer", renderer)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    module.render_report(result, output / "report.html")
    validation = validator.validate_report(result, output / "report.html", validation)
    validation_path.write_text(json.dumps(validation, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    if not validation["valid"]:
        raise ValueError("报告一致性校验失败；请查看validation.json")
    print("Analysis saved: " + str(output))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, ImportError, OSError) as error:
        print("分析失败：" + str(error), file=sys.stderr)
        sys.exit(2)
