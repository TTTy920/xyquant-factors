"""Run an institutional fund holdings and equity allocation analysis."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys
from uuid import uuid4

sys.dont_write_bytecode = True

from allocation import changes, compare, profile
from benchmarks import Benchmarks
from fund_data import DataError, DataStore


ACTIONS = ("resolve", "holdings", "profile", "compare", "changes")
REQUIRED_PATHS = {"fund_catalog", "fund_master", "full_holdings", "heavy_holdings", "industry"}
OPTIONAL_PATHS = {"index_constituents", "index_catalog"}


def read_config(path):
    base = path.resolve().parent
    values = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(values, dict):
        raise DataError("配置应为 JSON 对象")
    missing = REQUIRED_PATHS - values.keys()
    extra = values.keys() - REQUIRED_PATHS - OPTIONAL_PATHS
    if missing or extra:
        raise DataError(f"配置字段有误。缺少 {sorted(missing)}，未识别 {sorted(extra)}")
    paths = {}
    for key, value in values.items():
        if not isinstance(value, str) or not value.strip():
            raise DataError(f"配置字段 {key} 需要提供文件路径")
        target = (base / value).resolve()
        if not target.is_file():
            raise DataError(f"找不到配置字段 {key} 指定的文件：{target}")
        paths[key] = target
    return paths


def run(args):
    config = read_config(args.config)
    data = DataStore(config)
    fund = data.resolve_fund(args.fund)
    indices = Benchmarks(config, args.index_pages)
    base = {"action": args.action, "fund_identity": fund}
    if args.action == "resolve":
        return {**base, "status": "ok", "benchmark_selection": indices.choice(fund, args.benchmark)}

    scope = args.scope or ("heavy" if args.action == "holdings" else "full")
    holding = data.holdings(fund["initial_code"], scope, date=args.date, as_of=args.as_of)
    period = holding["period"]

    if args.action in {"holdings", "profile"}:
        results = fund_profile(data, indices, holding)
        report = {**base, "status": "ok", "fund": results}
        if args.action == "holdings" and args.scope is None:
            try:
                full = data.holdings(fund["initial_code"], "full", as_of=args.as_of)
                report["latest_full_period"] = full["period"]
            except DataError as error:
                if getattr(error, "code", None) != "no_holdings":
                    raise
                report["latest_full_period"] = None
        return report

    choice = indices.choice(fund, args.benchmark)
    base["benchmark_selection"] = choice
    if choice["status"] != "selected":
        return {**base, "status": "needs_benchmark", "reason": choice["reason"],
                "fund": fund_profile(data, indices, holding)}
    code = choice["index_code"]

    if args.action == "compare":
        observation = indices.snapshot(code, period)
        return {**base, **one_comparison(data, indices, holding, observation, code)}

    prior = data.holdings(fund["initial_code"], scope, date=args.start, as_of=args.as_of, before=period)
    observations = {part["period"]: indices.snapshot(code, part["period"]) for part in (prior, holding)}
    # Both fund and benchmark use the same classification, available by the earlier date.
    keys = {part["period"]: min(part["period"], observations[part["period"]]["date"])
            if observations[part["period"]] else part["period"] for part in (prior, holding)}
    taxonomy = data.classifications(list(set(keys.values())))
    before, after = [one_comparison(data, indices, part, observations[part["period"]], code,
                                    taxonomy.get(keys[part["period"]])) for part in (prior, holding)]
    if any(part["status"] == "benchmark_unavailable" for part in (before, after)):
        return {**base, "status": "benchmark_unavailable", "reason": "一个或两个报告月缺少同期基准快照",
                "before": before, "after": after}
    return {**base, **changes(before, after)}


def fund_profile(data, indices, holding):
    period = holding["period"]
    classification = data.classifications([period]).get(period)
    names = indices.stock_names(period, holding["rows"]["code"])
    return profile(holding, classification, names)


def one_comparison(data, indices, holding, observation, code, classification=None):
    period = holding["period"]
    if observation is None:
        return {"status": "benchmark_unavailable", "reason": f"{code} 缺少 {period[:7]} 的同期成分快照",
                "fund": fund_profile(data, indices, holding)}
    cut = min(period, observation["date"])
    if classification is None:
        classification = data.classifications([cut]).get(cut)
    names = indices.stock_names(cut, holding["rows"]["code"], observation)
    result = compare(holding, classification, observation["rows"], names)
    benchmark = result.get("benchmark") or {}
    result["benchmark"] = benchmark
    benchmark.update({"index": code, "period": observation["date"], "source": observation["source"]})
    if "data_version" in observation:
        benchmark["data_version"] = observation["data_version"]
    return result


def output(args, result):
    if args.out_dir is None:
        print(json.dumps(result, ensure_ascii=True, allow_nan=False))
        return

    folder = args.out_dir.resolve() / f"{args.action}-{uuid4().hex[:10]}"
    folder.mkdir(parents=True)
    report = folder / "result.json"
    chart = folder / "allocation.png"
    if not args.no_plot and args.action in {"profile", "compare", "changes"}:
        from plots import render
        try:
            if render(args.action, result, chart):
                result["chart_path"] = str(chart)
        except (OSError, ValueError, RuntimeError) as error:
            result["chart_error"] = str(error)
    report.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "result_path": str(report),
                      "chart_path": result.get("chart_path"), "chart_error": result.get("chart_error"),
                      "reason": result.get("reason")}, ensure_ascii=True))


def parse():
    parser = argparse.ArgumentParser(description="使用实际披露持仓分析基金的申万一级行业配置及相对基准差异。")
    parser.add_argument("action", choices=ACTIONS)
    parser.add_argument("--config", required=True, type=Path, help="本次可用数据文件的 JSON 配置")
    parser.add_argument("--fund", required=True, help="基金代码或简称")
    parser.add_argument("--scope", choices=("full", "heavy"), help="完整持仓或季报重仓股")
    parser.add_argument("--date", help="报告期 YYYY-MM 或 YYYY-MM-DD，changes 中为比较期")
    parser.add_argument("--start", help="changes 的基期，默认为上一个同口径报告期")
    parser.add_argument("--as-of", help="仅使用截至该日已披露的报告，YYYY-MM-DD")
    parser.add_argument("--benchmark", help="用户明确指定的权益指数代码或名称")
    parser.add_argument("--index-pages", type=Path, help="完整 XYQuant 成分页响应的 JSON 数组")
    parser.add_argument("--out-dir", type=Path, help="结果 JSON 和可选图表的保存目录")
    parser.add_argument("--no-plot", action="store_true", help="仅生成结果 JSON")
    args = parser.parse_args()
    if args.start and args.action != "changes":
        parser.error("--start 仅适用于 changes")
    return args


def main():
    args = parse()
    try:
        output(args, run(args))
        return 0
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        failure = {"status": "error", "code": getattr(error, "code", "data_error"), "message": str(error)}
        if getattr(error, "details", None):
            failure["details"] = error.details
        print(json.dumps(failure, ensure_ascii=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
