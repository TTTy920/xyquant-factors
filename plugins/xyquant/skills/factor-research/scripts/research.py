#!/usr/bin/env python3
"""Route factor research to the existing XYQuant command-line engines."""
from __future__ import annotations

import argparse
from datetime import date
import json
import math
from pathlib import Path
import re
import subprocess
import sys

SKILLS = Path(__file__).resolve().parents[2]
ENGINES = {
    "rankic": "factor-rankic/scripts/rankic.py",
    "lab": "factor-rankic/scripts/factor_lab.py",
    "selection": "factor-selection/scripts/selection.py",
    "rankic-transfer": "factor-rankic/scripts/rankic_transfer.py",
}
ALIASES = {"factor-rankic": "rankic", "factor-lab": "lab", "factor-selection": "selection"}
PUBLIC_POOLS = {"all_a", "hs300", "csi300", "csi500", "zz500", "csi1000", "zz1000", "zz2000", "cyb", "kc50"}
LAB_FIELDS = {
    "factor", "pool", "start", "end", "obs_freq", "rebalance_freq",
    "execution_mode", "quantiles", "neutralize", "horizons", "min_stocks",
    "rolling_window", "same_scope", "buy_bps", "sell_bps", "snapshot_version",
    "as_of_date",
}
CONTEXT_FIELDS = {
    "lab/run": LAB_FIELDS,
    "lab/validate": LAB_FIELDS,
    "selection/evaluate": {"eval_start", "eval_end"},
}
DATE_FIELDS = {"start", "end", "eval_start", "eval_end", "as_of_date"}
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}")


class ResearchError(ValueError):
    """A wrapper error that may be displayed without echoing input values."""


def _attach_status(payload, *, operation, exit_code, status=None, legacy_status=None,
                   reason_code=None, message=None):
    plugin_root = str(SKILLS.parent)
    if plugin_root not in sys.path:
        sys.path.insert(0, plugin_root)
    from shared.execution_status import attach_execution_status, evaluate_execution_status

    exec_status = evaluate_execution_status(
        entry="factor-research",
        operation=operation,
        exit_code=exit_code,
        status=status,
        legacy_status=legacy_status,
        reason_code=reason_code,
        message=message,
    )
    return attach_execution_status(payload, exec_status)


def print_json(data, *, stream=None):
    print(json.dumps(data, ensure_ascii=False, allow_nan=False), file=stream)


def json_object(path):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ResearchError("JSON 含重复字段")
        return result

    obj = json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise ResearchError("需要 JSON 对象")
    return obj


def route_intent(query):
    """Identify an operation without extracting or printing private scope."""
    query = query.casefold()
    if re.search(r"上传|外传|发给|绕过授权|免授权|upload|bypass", query):
        raise ResearchError("本入口只做本地研究与规则交接，请明确合法的数据范围")
    export = re.search(r"(?:导出|交接|export).{0,12}(?:规则|冻结规范|rules)|downstream_rules", query)
    strategy = re.search(r"调仓交易|策略执行|交易账本|策略回测|选股回测|selection_to_strategy|strategy backtest", query)
    if strategy and not export:
        return {"status": "handoff", "skill": "stock-selection"}
    if strategy and export and not re.search(r"仅|只|用于|only", query):
        return {"status": "clarification_needed", "message": "请确认是交接冻结规则，还是另行执行选股策略"}
    selection = re.search(r"因子筛选|筛选因子|固定窗口筛选|滚动筛选|去冗余|增量|样本外|冻结|factor-selection", query)
    lab = re.search(r"深度研究|批量|因子对比|比较因子|衰减|分组|中性化|多空|多池|换手|扣费|滚动ic|factor-lab", query)
    rankic = re.search(r"rank\s*ic|单因子评价|经典ic|factor-rankic", query)
    if (export and not re.search(r"仅|只|only|直接导出", query) and
        re.search(r"先|然后|并(?:筛选|验证)|筛选后", query)) or (selection and lab):
        return {"status": "clarification_needed", "message": "请明确要依次执行哪些研究步骤"}
    if export:
        return {"status": "routed", "operation": "export"}
    if selection:
        rolling = re.search(r"滚动|walk.forward", query)
        evaluate = re.search(r"样本外|evaluate", query)
        if rolling and re.search(r"固定窗口|固定训练", query):
            return {"status": "clarification_needed", "message": "请选择固定或滚动窗口"}
        command = "rolling" if rolling else "evaluate" if evaluate else "fit"
        return {"status": "routed", "operation": f"selection/{command}"}
    if lab:
        return {"status": "routed", "operation": "lab/run"}
    if rankic:
        return {"status": "routed", "operation": "rankic"}
    return {"status": "clarification_needed", "message": "请明确研究操作、因子、日期和数据范围"}


def option_values(argv):
    """Inspect conflict-sensitive options while preserving the original argv."""
    options = {}
    for index, token in enumerate(argv):
        if token == "--":
            break
        if token.startswith("--"):
            name, sep, value = token.partition("=")
            if not sep:
                value = argv[index + 1] if index + 1 < len(argv) else ""
            options.setdefault(name, []).append(value)
    return options


def iso(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ResearchError("日期须为 YYYY-MM-DD")
    return date.fromisoformat(value)


def check_dates(start, end, as_of=None):
    if ((start is not None and end is not None and iso(start) > iso(end))
        or (as_of is not None and end is not None and iso(end) > iso(as_of))):
        raise ResearchError("日期顺序冲突")


def validate_command(engine, argv):
    options = option_values(argv)
    if "-h" in argv or "--help" in options:
        return
    single = ("--config", "--project", "--data-spec", "--start", "--end",
              "--as-of-date", "--snapshot-version", "--eval-start", "--eval-end",
              "--factor-job", "--factor-sha256", "--frozen-spec")
    guarded = {*single, "--factor", "--factor-name", "--factor-file", "--market-file",
               "--pool", "--pool-file", "--same-scope", "--no-same-scope"}
    for option in options.keys() - guarded:
        if any(flag.startswith(option) for flag in guarded):
            raise ResearchError("涉及时间、数据源或授权的选项请使用完整名称")
    for flag in single:
        if len(set(options.get(flag, []))) > 1:
            raise ResearchError(f"{flag} 有相互冲突的值")
    if engine == "rankic" and len(set(options.get("--factor", []) + options.get("--factor-name", []))) > 1:
        raise ResearchError("经典 RankIC 仅接受一个明确因子")
    if engine == "lab" and {"--same-scope", "--no-same-scope"} <= options.keys():
        raise ResearchError("共同样本范围设置冲突")
    if engine in {"lab", "selection"} and "--data-spec" in options and options.keys() & {
        "--factor-file", "--market-file", "--pool-file"
    }:
        raise ResearchError("请选择数据层配置或逻辑长表")
    get = lambda key: options.get(key, [None])[-1]
    check_dates(get("--start"), get("--end"), get("--as-of-date"))
    check_dates(get("--eval-start"), get("--eval-end"))

    if engine == "lab" and options.keys() & {"--config", "--data-spec"}:
        spec = json_object(get("--data-spec")) if "--data-spec" in options else {}
        raw = json_object(get("--config")) if "--config" in options else {}
        params = raw.get("parameters", raw)
        if not isinstance(params, dict):
            raise ResearchError("配置 parameters 须为对象")
        cost = params.get("cost") or params.get("cost_model") or {}
        for key in ("buy_bps", "sell_bps"):
            explicit = get("--" + key.replace("_", "-"))
            if isinstance(cost, dict) and key in cost and explicit is not None:
                if float(cost[key]) != float(explicit):
                    raise ResearchError("显式费率与配置内嵌费用模型冲突")
        version = get("--snapshot-version") or params.get("snapshot_version")
        if version and spec.get("snapshot_version") and version != spec["snapshot_version"]:
            raise ResearchError("研究与数据层的快照版本冲突")
        as_of = get("--as-of-date") or params.get("as_of_date") or params.get("snapshot_date") or params.get("data_as_of")
        start = get("--start") or params.get("start")
        end = get("--end") or params.get("end")
        check_dates(start, end, as_of)
        if ((start and spec.get("start") and iso(start) < iso(spec["start"]))
            or (end and spec.get("end") and iso(end) > iso(spec["end"]))
            or (as_of and spec.get("as_of_date") and iso(as_of) > iso(spec["as_of_date"]))):
            raise ResearchError("研究日期超出数据层声明范围")


def public_value(key, value):
    if value is None:
        return True
    if key in DATE_FIELDS:
        iso(value)
        return True
    if key == "pool":
        values = value if isinstance(value, list) else [value]
        return bool(values) and all(isinstance(item, str) and item in PUBLIC_POOLS for item in values)
    if key == "factor":
        values = value if isinstance(value, list) else [value]
        return bool(values) and all(isinstance(item, str) and IDENTIFIER.fullmatch(item) for item in values)
    if key == "same_scope":
        return type(value) is bool
    if key in {"buy_bps", "sell_bps", "min_stocks", "rolling_window"}:
        return type(value) in {int, float} and math.isfinite(value)
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_.-]+(?:,[A-Za-z0-9_.-]+)*", value))


def context_command(arguments):
    parser = argparse.ArgumentParser(prog="research.py context")
    parser.add_argument("--request", required=True, type=Path)
    parser.add_argument("--previous", type=Path, help="显式指向上一任务的公开上下文 JSON")
    parser.add_argument("--resolve-only", action="store_true")
    options = parser.parse_args(arguments)
    current = json_object(options.request)
    operation = current.get("operation")
    allowed = CONTEXT_FIELDS.get(operation) if isinstance(operation, str) else None
    if allowed is None:
        raise ResearchError("该操作没有可继承的公开 CLI 参数")
    overrides = current.get("parameters", {})
    if not isinstance(overrides, dict) or overrides.keys() - allowed:
        raise ResearchError("当前 parameters 含不受支持或私有字段")

    previous = {}
    if options.previous:
        snapshot = json_object(options.previous)
        if snapshot.get("operation") != operation:
            raise ResearchError("前次操作与本次操作不同")
        previous = snapshot.get("parameters", {})
        if not isinstance(previous, dict):
            raise ResearchError("前次 parameters 须为对象")
    previous = {key: value for key, value in previous.items()
                if key in allowed and key not in overrides and public_value(key, value)}
    if not all(public_value(key, value) for key, value in overrides.items()):
        raise ResearchError("当前 parameters 含私有范围或无效值")
    sys.path.insert(0, str(SKILLS.parent))
    from shared.entry_context import resolve_context

    merged = resolve_context(previous, overrides, allowed_keys=allowed)
    argv = current.get("args", [])
    if not isinstance(argv, list) or not all(isinstance(value, str) for value in argv):
        raise ResearchError("当前 args 须为 CLI 参数字符串数组")
    flags = {"--" + field.replace("_", "-") for field in allowed} | {"--no-same-scope"}
    # Prevent argparse abbreviations from bypassing the single parameter source.
    if any(flag.startswith(option) for option in option_values(argv) for flag in flags
           if option not in {"--factor-file", "--factor-job", "--factor-sha256", "--pool-file"}):
        raise ResearchError("可继承字段请统一放入 parameters")
    engine, command = operation.split("/")
    forwarded = [command, *argv]
    for key, value in merged.items():
        flag = "--" + key.replace("_", "-")
        if value is None:
            continue
        if key == "same_scope":
            forwarded.append(flag if value else "--no-same-scope")
        else:
            for item in value if isinstance(value, list) else [value]:
                forwarded.append(f"{flag}={item}")
    validate_command(engine, forwarded)
    echo = {"operation": operation, "parameters": merged,
            "inherited": sorted(merged.keys() - overrides.keys()),
            "overridden": sorted(overrides.keys())}
    if options.resolve_only:
        echo = _attach_status(
            echo, operation="context", exit_code=0, status="success", legacy_status="resolved",
        )
    print_json(echo, stream=sys.stdout if options.resolve_only else sys.stderr)
    return 0 if options.resolve_only else run_engine(engine, forwarded)


def export_rules(arguments):
    parser = argparse.ArgumentParser(prog="research.py export")
    parser.add_argument("--frozen-spec", required=True, type=Path)
    options = parser.parse_args(arguments)
    raw = json_object(options.frozen_spec)
    if raw.get("universe") not in PUBLIC_POOLS:
        raise ResearchError("仅允许交接公开股票池的冻结规则")
    sys.path.insert(0, str(SKILLS.parent))
    sys.path.insert(0, str(SKILLS / "factor-selection/scripts"))
    import pandas as pd
    from selection_adapter import _dict_to_frozen_spec
    from shared import factor_selection_engine as engine

    required = {"selected_factors", "directions", "weights", "selection_as_of",
                "spec_sha256", "min_factor_availability"}
    if any(raw.get(key) is None for key in required):
        raise ResearchError("冻结规范缺少必需字段，请重新冻结")
    spec = _dict_to_frozen_spec(engine, raw)
    if not all(IDENTIFIER.fullmatch(name) for name in (*spec.selected_factors, *spec.baseline_factors)):
        raise ResearchError("冻结规范含无效因子标识")
    engine.verify_frozen_spec(spec)
    if spec.is_empty or not spec.selected_factors:
        raise ResearchError("冻结规则没有入选因子")
    # Reuse the engine's export format without loading any research or market data.
    result = engine.SelectionResult(
        frozen_spec=spec, candidate_audit=pd.DataFrame(), cs_corr_matrix=pd.DataFrame(),
        ret_corr_matrix=pd.DataFrame(), clusters={}, incremental_log=pd.DataFrame(),
        metadata={}, all_candidate_directions={},
    )
    exported = _attach_status(
        engine.export_downstream_rules(result),
        operation="export", exit_code=0, status="success", legacy_status="exported",
    )
    print_json(exported)
    return 0


def run_engine(engine, argv):
    validate_command(engine, argv)
    return subprocess.run([sys.executable, "-B", str(SKILLS / ENGINES[engine]), *argv]).returncode


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=(*ENGINES, *ALIASES, "route", "context", "export"))
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    options = parser.parse_args(args)
    operation = ALIASES.get(options.operation, options.operation)
    try:
        if operation == "route":
            router = argparse.ArgumentParser(prog="research.py route")
            router.add_argument("--query", required=True)
            decision = route_intent(router.parse_args(options.arguments).query)
            print_json(decision)
            return 2 if decision["status"] == "clarification_needed" else 0
        if operation == "context":
            return context_command(options.arguments)
        if operation == "export":
            return export_rules(options.arguments)
        return run_engine(operation, options.arguments)
    except (OSError, ValueError, TypeError, KeyError, ImportError) as exc:
        # Keep payloads, paths, private lists and credentials out of wrapper errors.
        message = str(exc) if isinstance(exc, ResearchError) else "请核对本地输入、日期、依赖及冻结规范摘要"
        err_payload = _attach_status(
            {"status": "error", "message": message},
            operation=operation,
            exit_code=2,
            status="failed",
            legacy_status="error",
            reason_code="invalid_input",
            message=message,
        )
        print_json(err_payload, stream=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
