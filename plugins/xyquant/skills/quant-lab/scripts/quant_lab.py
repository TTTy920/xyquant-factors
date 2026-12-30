"""Local CLI for the Quant Lab project and experiment orchestrator."""

import argparse
import json
from pathlib import Path
import sys
import time


def _import_shared():
    # The script and the shared package deliberately have the same name.
    script_dir = Path(__file__).resolve().parent
    sys.path[:] = [entry for entry in sys.path if Path(entry).resolve() != script_dir]
    sys.path.insert(0, str(script_dir.parents[2] / "shared"))


_COMMAND_OPERATIONS = {
    "hypothesis": "hypothesis",
    "learn": "patterns",
    "diagnose": "diagnose",
    "optimize": "optimize",
    "freeze": "freeze",
    "evaluate": "evaluate_frozen",
    "screen": "screen_frozen",
}
_REPORT_COMMANDS = {"idea", "run", "resume", "compare", "report", *_COMMAND_OPERATIONS}


def _local_path(project, value):
    path = (project / value).resolve()
    if not path.is_relative_to(project):
        raise ValueError("计划、资料源和报告必须位于指定项目内")
    return path


def _read_json(path):
    def _unique_pairs(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("JSON 含重复键")
        return result

    with path.open(encoding="utf-8-sig") as stream:
        value = json.load(stream, object_pairs_hook=_unique_pairs)
    if not isinstance(value, dict):
        raise ValueError("JSON 文件顶层必须是对象")
    return value


def _read_plan(project, file):
    from quant_lab.planner import validate_plan

    plan = validate_plan(_read_json(_local_path(project, file)))
    for step in plan["steps"]:
        if step["operation"] == "load":
            sources = step.setdefault("spec", {}).setdefault("sources", {})
            _scope_sources(project, sources)
    return validate_plan(plan)


def _scope_sources(project, sources):
    if not isinstance(sources, dict):
        raise ValueError("数据源配置必须为 JSON 对象")
    sources["project"] = str(_local_path(project, sources.get("project", ".")))


def _envelope(summary, *, warnings=None, tables=None):
    return {"summary": summary, "warnings": warnings or [], "tables": tables or {}}


def _plan_scope(plan):
    return {
        "as_of": plan["as_of"],
        "split": plan.get("split"),
        "steps": [
            {"id": step["id"], "operation": step["operation"], "period": step.get("period")}
            for step in plan["steps"]
        ],
    }


def _audit_view(record):
    summary = {
        key: record[key] for key in ("id", "parent_id", "created_at", "test_uses") if key in record
    }
    summary["scope"] = _plan_scope(record["plan"])
    summary["attempts"] = [
        {**attempt, "steps": [
            {key: value for key, value in step.items() if key != "parameters"}
            for step in attempt["steps"]
        ]}
        for attempt in record["attempts"]
    ]
    return summary


def _report_existing(project, args):
    import pandas as pd

    from quant_lab.experiment import get_experiment

    saved = get_experiment(project, args.experiment)
    attempts = pd.DataFrame.from_records(
        saved["attempts"],
        columns=["id", "mode", "status", "parent_attempt_id", "started_at", "finished_at", "failed_step", "error"],
    )
    return _envelope(_audit_view(saved), warnings=[
        "来源为项目中的实验记录。完整计算表请使用原运行生成的报告。",
    ], tables={"attempts": attempts})


def _experiment_id(args):
    if not args.experiment:
        raise ValueError("此命令需要 --experiment")
    return args.experiment


def _engine_result(project, args, plan):
    from quant_lab.experiment import (
        compare_experiments,
        get_experiment,
        resume_experiment,
        run_experiment,
    )

    if args.command == "compare":
        import pandas as pd

        comparison = compare_experiments(project, args.left, args.right)
        summary = {**comparison["summary"]}
        rows = []
        for side in ("left", "right"):
            record = summary[side]
            last = record["attempts"][-1] if record["attempts"] else {}
            rows.append({
                "side": side, "experiment_id": record["id"], "parent_id": record["parent_id"],
                "last_attempt": last.get("id"), "status": last.get("status", "planned"),
                "failed_step": last.get("failed_step"), "test_uses": len(record["test_uses"]),
            })
            summary[side] = _audit_view(summary[side])
        return {**comparison, "summary": summary, "tables": {
            **comparison["tables"], "experiment_comparison": pd.DataFrame(rows),
        }}
    experiment_id = _experiment_id(args)
    input_plan = plan if plan is not None else get_experiment(project, experiment_id)["plan"]
    loaded = None
    loader = None
    split = input_plan.get("split")
    if args.inputs:
        if input_plan["steps"][0]["operation"] == "load":
            raise ValueError("--inputs 与计划内 load 步只能选用一种")
        sources = _read_json(_local_path(project, args.inputs))
        _scope_sources(project, sources)
        if split:
            from quant_lab.adapters import partition_loader

            if not isinstance(sources.get("partitions"), dict):
                raise ValueError("分期计划需要 partitions。请将训练、验证、测试拆为独立本地文件。")
            loader = partition_loader(sources, split=split)
        else:
            from quant_lab.adapters import load_inputs

            if "partitions" in sources:
                raise ValueError("分期来源需要在计划中声明 split")
            loaded = load_inputs({"as_of": input_plan["as_of"], "sources": sources}, {})
    elif split:
        raise ValueError("分期运行需要 --inputs 指向包含 partitions 的项目内 JSON")
    tables = loaded["tables"] if loaded else {}
    if args.command == "resume":
        result = resume_experiment(project, experiment_id, tables, input_loader=loader)
    else:
        new_experiment = {"plan": plan, "parent_id": args.parent} if plan is not None else {}
        result = run_experiment(
            project, experiment_id, tables, new_attempt=getattr(args, "new_attempt", False),
            input_loader=loader, **new_experiment,
        )
    result = {**result, "summary": {**result["summary"], "scope": _plan_scope(input_plan)}}
    if input_plan["steps"][-1]["operation"] == "load":
        result["tables"] = {name: frame for name, frame in result["tables"].items() if name == "missing_audit"}
    if loaded:
        result = _envelope(
            {**result["summary"], "input_audit": loaded["summary"]},
            tables=result["tables"],
            warnings=[*loaded["warnings"], *result["warnings"]],
        )
    if loader:
        attempt_id = result["summary"]["attempt_id"]
        record = get_experiment(project, experiment_id)
        attempt = next(row for row in record["attempts"] if row["id"] == attempt_id)
        result["summary"]["partition_input_audit"] = {
            step["parameters"]["spec"]["period"]: step["summary"]
            for step in attempt["steps"]
            if step["parameters"]["operation"] == "load" and step["summary"] is not None
        }
        result["summary"]["test_uses"] = [row for row in record["test_uses"] if row["attempt_id"] == attempt_id]
    return result


class _SingleValueAction(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        seen = getattr(namespace, "_seen_options", None)
        if seen is None:
            seen = {}
            setattr(namespace, "_seen_options", seen)
        if self.dest in seen:
            if seen[self.dest] != values:
                parser.error(f"参数冲突：{option_string}")
            parser.error(f"参数重复：{option_string}")
        seen[self.dest] = values
        setattr(namespace, self.dest, values)


class _SingleFlagAction(argparse.Action):
    def __init__(self, option_strings, dest, **kwargs):
        super().__init__(option_strings, dest, nargs=0, default=False, **kwargs)

    def __call__(self, parser, namespace, values, option_string=None):
        seen = getattr(namespace, "_seen_flags", None)
        if seen is None:
            seen = set()
            setattr(namespace, "_seen_flags", seen)
        if self.dest in seen:
            parser.error(f"参数重复：{option_string}")
        seen.add(self.dest)
        setattr(namespace, self.dest, True)


def _arguments():
    parser = argparse.ArgumentParser(
        description="XYQuant 投资想法研究（quant-lab）· 单轮条件/对比/增量验证及显式特征探索",
        allow_abbrev=False,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    idea_sub = commands.add_parser(
        "idea",
        help="单轮投资想法研究（condition / compare / incremental / explore）",
        allow_abbrev=False,
    )
    idea_sub.add_argument("--project", type=Path, required=True, action=_SingleValueAction, help="显式项目目录")
    idea_sub.add_argument("--spec", type=Path, required=True, action=_SingleValueAction, help="项目内投资想法 JSON")
    idea_sub.add_argument(
        "--mode", choices=("condition", "compare", "incremental", "explore"), action=_SingleValueAction,
        help="显式指定研究模式（不得与 spec.mode 冲突）",
    )
    idea_sub.add_argument("--inputs", type=Path, action=_SingleValueAction, help="项目内显式本地资料源 JSON（与 spec.sources 二选一）")
    idea_sub.add_argument("--out", type=Path, action=_SingleValueAction, help="项目内尚未存在的报告目录（--validate-only 时可省略）")
    idea_sub.add_argument("--include-securities", action=_SingleFlagAction, help="导出具名证券列至本地报告")
    idea_sub.add_argument("--validate-only", action=_SingleFlagAction, help="仅校验规范、护栏与参数歧义，不运行")

    descriptions = {
        "init": "［兼容］初始化指定项目",
        "plan": "［兼容］校验并保存不可覆盖的实验计划",
        "validate": "［兼容］校验计划结构和阶段约束",
        "branch": "［兼容］按新计划创建派生实验",
        "run": "［兼容］运行多步骤实验",
        "hypothesis": "［兼容］检验结构化命题",
        "learn": "［兼容］学习量化形态或筛选偏好（新任务请优先使用 stock-selection）",
        "diagnose": "［兼容］诊断原策略（新任务请优先使用 stock-selection）",
        "optimize": "［兼容］在开发区间优化策略（新任务请优先使用 stock-selection）",
        "freeze": "［兼容］冻结已选策略",
        "evaluate": "［兼容］评价冻结策略",
        "screen": "［兼容］运行冻结规则的当期筛选",
        "resume": "［兼容］按项目记录恢复实验",
        "compare": "［兼容］比较同项目内的两个实验",
        "report": "［兼容］从已有实验记录生成审计报告",
    }
    for command, description in descriptions.items():
        sub = commands.add_parser(command, help=description, allow_abbrev=False)
        sub.add_argument("--project", type=Path, required=True, action=_SingleValueAction, help="显式项目目录")
        if command in {"plan", "validate", "branch", "run", *_COMMAND_OPERATIONS}:
            sub.add_argument("--plan", type=Path, required=command != "run", action=_SingleValueAction, help="项目内计划 JSON")
        if command in {"plan", "branch", "run", "resume", "report", *_COMMAND_OPERATIONS}:
            sub.add_argument("--experiment", required=True, action=_SingleValueAction, help="实验 ID")
        if command in {"branch", "run", *_COMMAND_OPERATIONS}:
            sub.add_argument("--parent", required=command == "branch", action=_SingleValueAction, help="同项目内父实验 ID")
        if command in {"run", "resume", *_COMMAND_OPERATIONS}:
            sub.add_argument("--inputs", type=Path, action=_SingleValueAction, help="项目内显式本地资料源 JSON")
        if command == "run":
            sub.add_argument("--new-attempt", action=_SingleFlagAction, help="对已有实验显式创建独立新尝试")
        if command == "compare":
            sub.add_argument("--left", required=True, action=_SingleValueAction, help="左侧实验 ID")
            sub.add_argument("--right", required=True, action=_SingleValueAction, help="右侧实验 ID")
        if command in _REPORT_COMMANDS:
            sub.add_argument("--out", type=Path, required=True, action=_SingleValueAction, help="项目内尚未存在的报告目录")
            sub.add_argument("--include-securities", action=_SingleFlagAction, help="导出具名证券列至本地报告")
    return parser.parse_args()


def _reconcile_idea_preflight(pf_dict):
    """Preserve real blockers while treating cross-sectional/filtered PIT exclusions as warnings."""
    if not isinstance(pf_dict, dict):
        return pf_dict
    blocking = []
    warnings = list(pf_dict.get("warnings") or [])
    for item in pf_dict.get("blocking_reasons") or []:
        if not isinstance(item, dict):
            blocking.append(item)
            continue
        code = item.get("code")
        details = item.get("details") if isinstance(item.get("details"), dict) else {}
        is_soft_cross_section = code in {"interior_price_gap", "unknown_listing"}
        is_soft_sparse_factors = (
            code == "time_coverage_insufficient" and details.get("table") == "factors"
        )
        is_soft_filtered_pit = (
            code in {"future_disclosure", "future_available_date", "available_date_after_observation"}
            and int(details.get("visible_rows", 1) or 0) > 0
        )
        if is_soft_cross_section or is_soft_sparse_factors or is_soft_filtered_pit:
            warnings.append({**item, "severity": "warn"})
        else:
            blocking.append(item)
    gaps = []
    for gap in pf_dict.get("gaps") or []:
        if not isinstance(gap, dict):
            gaps.append(gap)
            continue
        gtype = gap.get("gap_type")
        if gtype == "unknown_listing" or (
            gtype == "missing_price" and not (gap.get("details") or {}).get("holding_path")
        ):
            gaps.append({**gap, "blocking": False})
        elif gtype == "future_disclosure" and not any(
            isinstance(b, dict) and b.get("code") in {"future_disclosure", "future_available_date", "available_date_after_observation"}
            for b in blocking
        ):
            gaps.append({**gap, "blocking": False})
        else:
            gaps.append(gap)
    out = dict(pf_dict, blocking_reasons=blocking, warnings=warnings, gaps=gaps)
    if not blocking and pf_dict.get("overall_status") == "blocked":
        out["overall_status"] = "ready_with_warnings" if (warnings or pf_dict.get("unknowns")) else "ready"
        out["can_proceed"] = True
        out["ready"] = True
        out["status"] = "success"
    return out


def _extract_idea_required_factors(spec):
    factors = []
    conditions = spec.get("conditions")
    if isinstance(conditions, dict):
        for cond in conditions.values():
            if isinstance(cond, dict) and isinstance(cond.get("factor"), str) and cond["factor"].strip():
                if cond["factor"] not in factors:
                    factors.append(cond["factor"])
    matching = spec.get("matching")
    if isinstance(matching, dict) and isinstance(matching.get("cap_factor"), str) and matching["cap_factor"].strip():
        if matching["cap_factor"] not in factors:
            factors.append(matching["cap_factor"])
    return factors


def _idea_snapshot_factors(spec):
    names = {
        condition["factor"] for condition in spec["conditions"].values()
        if "factor" in condition and condition.get("max_age_days") == 0
    }
    matching = spec.get("matching")
    if matching and matching["max_age_days"] == 0:
        names.add(matching["cap_factor"])
    return sorted(names)


def _summary_with_stat_status(summary):
    if not isinstance(summary, dict):
        return summary
    if summary.get("stat_status") is not None:
        return summary
    headline = summary.get("headline")
    if isinstance(headline, list) and headline:
        statuses = [row.get("stat_status") for row in headline if isinstance(row, dict) and row.get("stat_status")]
        if "insufficient_dates" in statuses:
            return {**summary, "stat_status": "insufficient_dates"}
        if statuses:
            return {**summary, "stat_status": statuses[0]}
    return summary


def _report_size_limit_result(command, exc, preflight, *, recovery=None):
    from execution_status import ArtifactVerification, attach_execution_status, evaluate_execution_status
    from quant_lab.reporting import safe_text
    from report_json_stream import LIMIT_CODE

    message = safe_text(str(exc))
    artifacts = ArtifactVerification(
        verified=False,
        status="size_limit_exceeded",
        issues=({"code": LIMIT_CODE, "message": message},),
    )
    payload = {"command": command, "status": "failed", "error": message}
    if recovery is not None:
        payload["recovery"] = recovery
    exec_status = evaluate_execution_status(
        entry="quant-lab", operation=command, exit_code=2, legacy_status="failed",
        artifacts=artifacts, require_artifacts=True, preflight=preflight,
    )
    return attach_execution_status(payload, exec_status), 2


_REPORT_RECOVERY = (
    "请执行 quant_lab.py report --project <项目> --experiment <实验ID> --out <新目录>，"
    "从 SQLite 恢复实验审计与已持久化步骤摘要。完整计算表未持久化。"
)


def _explore_clarification(field, issue, message):
    from quant_lab.idea import IdeaClarificationError

    return IdeaClarificationError(message, [{"field": field, "issue": issue, "message": message}])


def _explore_config(raw_spec, cli_mode):
    from execution_status import sanitize_text
    from quant_lab.explore.contracts import validate_config

    spec_mode = raw_spec.get("mode")
    if ("mode" in raw_spec and spec_mode != "explore") or cli_mode not in (None, "explore"):
        raise _explore_clarification("mode", "conflict", "请统一配置内 mode 与命令行研究模式。")
    required = (
        "start_date", "end_date", "as_of", "universe", "frequency",
        "base_conditions", "entry_lag", "holding_period", "data_mode",
    )
    for field in required:
        if field not in raw_spec:
            raise _explore_clarification(field, "missing_required", f"请明确设置 {field}。")
    if not raw_spec.get("feature_groups") and not raw_spec.get("features"):
        raise _explore_clarification(
            "features", "missing_required", "请明确要在条件池 A 内探索的 B 特征组或特征列表。",
        )
    if {"output_dir", "project_root", "include_securities"}.intersection(raw_spec):
        raise _explore_clarification(
            "output", "invalid_location", "请在命令行指定项目、报告目录及证券列授权。",
        )
    try:
        return validate_config({key: value for key, value in raw_spec.items() if key not in {"mode", "sources"}})
    except ValueError as exc:
        raise _explore_clarification("spec", "invalid_config", sanitize_text(str(exc))) from exc


def _explore_path(project, value):
    path = Path(value)
    candidate = project / path
    if (path.drive and not path.is_absolute()) or ".." in path.parts or not candidate.is_relative_to(project):
        raise ValueError("探索的输入与输出须位于指定本地项目内")
    return _local_path(project, path)


def _explore_inputs(project, args, raw_spec):
    inline = "sources" in raw_spec
    if inline == (args.inputs is not None):
        raise _explore_clarification(
            "sources", "ambiguous_sources" if inline else "missing_required",
            "请在 spec.sources 与 --inputs 中选用一种显式本地来源。",
        )
    sources = raw_spec["sources"] if inline else _read_json(_explore_path(project, args.inputs))
    tables = ("prices", "factors", "calendar", "universe", "market_fields")
    supported = {*tables, "project", "market", "factor_exports", "data_manifest", "factor_metadata"}
    if not isinstance(sources, dict) or not sources or sources.keys() - supported:
        raise _explore_clarification("sources", "invalid_sources", "请提供单轮研究的本地数据源对象。")
    market = sources.get("market")
    market_tables = {"prices", "calendar"}
    if market is None and not market_tables.issubset(sources):
        raise _explore_clarification("sources", "missing_market", "请提供 prices 和 calendar，或指定 RC16 底表。")
    if market is not None and (market != "rc16" or market_tables.intersection(sources)):
        raise _explore_clarification("sources.market", "invalid_market", "RC16 底表和显式价格、日历表须二选一。")
    sources = dict(sources)
    location = sources.get("project", ".")
    if not isinstance(location, str) or not location.strip():
        raise _explore_clarification("sources.project", "invalid_path", "请指定本地资料目录。")
    data_project = _explore_path(project, location)
    sources["project"] = str(data_project)
    for table in tables:
        if table in sources:
            if not isinstance(sources[table], str) or not sources[table].strip():
                raise _explore_clarification(f"sources.{table}", "invalid_path", "请提供本地表文件路径。")
            _explore_path(data_project, sources[table])
    if "factor_exports" in sources:
        exports = sources["factor_exports"]
        if not isinstance(exports, list):
            raise _explore_clarification("sources.factor_exports", "invalid_path", "请提供本地因子导出文件列表。")
        for descriptor in exports:
            path = descriptor.get("path") if isinstance(descriptor, dict) else descriptor
            if not isinstance(path, str) or not path.strip():
                raise _explore_clarification("sources.factor_exports", "invalid_path", "因子导出项目需提供路径。")
            _explore_path(data_project, path)
    return sources


def _execute_explore(project, args, raw_spec):
    from data_preflight import preflight_quant_lab
    from execution_status import (
        STATUS_FAILED,
        STATUS_INSUFFICIENT_DATA,
        STATUS_PARTIAL_SUCCESS,
        STATUS_SUCCESS,
        attach_execution_status,
        evaluate_execution_status,
        preflight_to_execution_status,
        sanitize_text,
        snapshot_output_dir,
        verify_run_artifacts,
    )
    from report_json_stream import ArtifactSizeLimitExceeded

    config = _explore_config(raw_spec, args.mode)
    sources = _explore_inputs(project, args, raw_spec)
    payload = {"command": "idea", "mode": "explore", "single_round": True}
    if args.validate_only:
        return {**payload, "status": "valid"}, 0
    if args.out is None:
        raise ValueError("执行 explore 需要 --out 指向项目内尚未存在的报告目录")
    output = _explore_path(project, args.out)
    if output.exists() or not output.parent.is_dir():
        raise ValueError("报告须使用新目录，且其上级目录须已存在")

    # Shared environment preflight stays metadata-only. The engine checks
    # disclosure and coverage when its data stage loads each source.
    preflight = preflight_quant_lab(
        operation="quant-lab", project=project, output_dir=output,
        start=config["start_date"], end=config["end_date"], as_of=config["as_of"],
        frequency=config["frequency"],
    )
    if not preflight.can_proceed:
        return attach_execution_status({**payload, "status": "blocked"}, preflight_to_execution_status(
            preflight, entry="quant-lab", operation="explore",
        )), 2

    from quant_lab.explore.engine import _run_feature_exploration_for_report

    before = snapshot_output_dir(output)
    start_ns = time.time_ns()
    try:
        result = _run_feature_exploration_for_report({
            **config, "output_dir": str(output), "project_root": str(project),
            "include_securities": args.include_securities,
        }, sources)
    except ArtifactSizeLimitExceeded as exc:
        failed, code = _report_size_limit_result("explore", exc, preflight)
        return {**failed, **payload}, code

    status = result["status"]
    if status == "blocked":
        stage = result["summary"].get("blocked_stage")
        data_block = stage in {"data", "universe", "returns", "features"}
        exec_status = evaluate_execution_status(
            entry="quant-lab", operation="explore", exit_code=2,
            status=STATUS_INSUFFICIENT_DATA if data_block else STATUS_FAILED,
            legacy_status="blocked", preflight=preflight, reason_code="explore_blocked",
            message="探索未完成，请核查阶段诊断。",
            warnings=[sanitize_text(message) for message in result["warnings"]],
        )
        return attach_execution_status({**payload, "status": "blocked", "blocked_stage": stage}, exec_status), 2
    if status not in {"ok", "partial"}:
        raise RuntimeError("探索返回了未知执行状态")
    artifacts = verify_run_artifacts(
        output,
        required_files=("report.html", "report.xlsx", "report.json", "summary.csv", "tables.csv"),
        before_snapshot=before, started_at_ns=start_ns, require_fresh_dir=True, project_root=project,
        expected_metadata={"mode": "explore", "status": status},
    )
    exit_code = 0 if artifacts.verified else 2
    exec_status = evaluate_execution_status(
        entry="quant-lab", operation="explore", exit_code=exit_code,
        status=STATUS_PARTIAL_SUCCESS if status == "partial" else STATUS_SUCCESS,
        legacy_status="reported", preflight=preflight, artifacts=artifacts, require_artifacts=True,
    )
    if exit_code:
        payload["status"] = "failed"
    else:
        payload.update(status="reported", report=str(output.relative_to(project)),
                       historical_observation=config["data_mode"] == "historical_observation")
    return attach_execution_status(payload, exec_status), exit_code


def _execute_idea(project, args):
    from data_preflight import preflight_quant_lab
    from execution_status import (
        STATUS_NO_RESULT,
        adapt_quant_lab_result,
        attach_execution_status,
        evaluate_execution_status,
        snapshot_output_dir,
        verify_run_artifacts,
    )
    from quant_lab.idea import IdeaClarificationError, run_idea, validate_idea_spec

    if not project.is_dir():
        raise ValueError("项目目录不存在，请显式指定现有项目")
    raw_spec = _read_json(_local_path(project, args.spec))
    if args.mode == "explore" or raw_spec.get("mode") == "explore":
        return _execute_explore(project, args, raw_spec)
    spec = validate_idea_spec(raw_spec, cli_mode=args.mode)

    has_inline_sources = "sources" in spec
    has_cli_inputs = args.inputs is not None
    if has_inline_sources and has_cli_inputs:
        raise IdeaClarificationError(
            "spec.sources 与 --inputs 只能选用一种，请明确唯一数据源。",
            [{"field": "sources", "issue": "ambiguous_sources", "message": "同时提供了 spec.sources 与 --inputs。"}],
        )
    if not has_inline_sources and not has_cli_inputs:
        raise IdeaClarificationError(
            "请通过 spec.sources 或 --inputs 显式提供本地数据源。",
            [{"field": "sources", "issue": "missing_required", "message": "缺少 spec.sources 或 --inputs。"}],
        )

    sources = dict(spec["sources"]) if has_inline_sources else _read_json(_local_path(project, args.inputs))
    if not isinstance(sources, dict):
        raise IdeaClarificationError(
            "数据源配置必须为 JSON 对象。",
            [{"field": "sources", "issue": "invalid_type", "message": "数据源配置必须是 JSON 对象。"}],
        )
    if "partitions" in sources:
        raise IdeaClarificationError(
            "投资想法验证默认单轮不支持分期 partitions；如需分期冻结与样本外回测，请使用 stock-selection 或显式调用旧命令。",
            [{"field": "sources", "issue": "forbidden_single_round", "message": "单轮 idea 模式不接受 partitions。"}],
        )
    if "universe" not in sources:
        raise IdeaClarificationError(
            "请显式指定 sources.universe（如历史成分表或 {\"listed\": true}），不静默推断股票池。",
            [{"field": "sources.universe", "issue": "missing_required", "message": "缺少显式股票池 sources.universe。"}],
        )
    _scope_sources(project, sources)

    if args.validate_only:
        return {"command": "idea", "status": "valid", "mode": spec["mode"], "single_round": True}, 0
    if args.out is None:
        raise ValueError("执行 idea 命令需要 --out 指向项目内尚未存在的报告目录")

    import xlsxwriter  # noqa: F401
    from quant_lab.adapters import load_inputs
    from quant_lab.reporting import safe_text, write_report
    from report_json_stream import ArtifactSizeLimitExceeded

    output = _local_path(project, args.out)
    if output.exists() or not output.parent.is_dir():
        raise ValueError("报告须使用新目录，且其上级目录须已存在")

    started_ns = time.time_ns()
    before = snapshot_output_dir(output)
    exit_code = 0
    status = "reported"
    error_text = None
    preflight_dict = None
    result_summary = None
    try:
        loaded = load_inputs({"as_of": spec["as_of"], "sources": sources}, {})
        req_factors = _extract_idea_required_factors(spec)
        pf = preflight_quant_lab(
            operation="idea",
            project=project,
            start=spec["start"],
            end=spec["end"],
            as_of=spec["as_of"],
            frequency=spec["frequency"],
            required_factors=req_factors,
            horizons=spec["horizons"],
            tables=loaded["tables"],
            output_dir=output,
            output_must_not_exist=True,
            extra={
                "strict_pit": True, "entry_delay": 1, "strict_no_future_rows": False,
                "calendar_through": spec.get("calendar_through"),
                "idea_snapshot_factors": _idea_snapshot_factors(spec),
            },
        )
        preflight_dict = _reconcile_idea_preflight(pf.to_dict())
        if not preflight_dict["can_proceed"]:
            reason = next(iter(preflight_dict["blocking_reasons"]), {})
            raise ValueError(reason.get("message") or "前置数据预检未通过")
        run_spec = {k: v for k, v in spec.items() if k != "sources"}
        result = run_idea(run_spec, loaded["tables"])
        result = _envelope(
            {**result["summary"], "input_audit": loaded["summary"]},
            tables=result["tables"],
            warnings=[*loaded["warnings"], *result["warnings"]],
        )
        result_summary = result["summary"]
        if result["summary"].get("status") == "no_result":
            status, exit_code = "no_result", 2
    except Exception as exc:
        error_text = safe_text(str(exc))
        result = _envelope(
            {
                "schema_version": "idea-v1",
                "status": "failed",
                "command": "idea",
                "mode": spec["mode"],
                "error_type": type(exc).__name__,
            },
            warnings=[error_text],
        )
        status, exit_code = "failed", 2

    try:
        write_report(result, output, include_securities=args.include_securities)
    except ArtifactSizeLimitExceeded as exc:
        return _report_size_limit_result("idea", exc, preflight_dict)
    except Exception as exc:
        raise RuntimeError(f"报告写入失败（{type(exc).__name__}）") from exc

    payload = {
        "command": "idea",
        "status": status,
        "mode": spec["mode"],
        "report": str(output.relative_to(project)),
    }
    if error_text is not None:
        payload["error"] = error_text
    headline = (result_summary or {}).get("headline") if isinstance(result_summary, dict) else None
    all_zero_valid = (
        status == "reported"
        and isinstance(headline, list)
        and len(headline) > 0
        and all(isinstance(row, dict) and (row.get("valid_dates") or 0) == 0 for row in headline)
    )
    if all_zero_valid:
        artifacts = verify_run_artifacts(
            output,
            before_snapshot=before,
            started_at_ns=started_ns,
            project_root=project,
        )
        exec_status = evaluate_execution_status(
            entry="quant-lab",
            operation="idea",
            exit_code=exit_code,
            status=STATUS_NO_RESULT,
            legacy_status=status,
            artifacts=artifacts,
            require_artifacts=True,
            preflight=preflight_dict,
            reason_code="no_matched_events",
            message="条件筛选在有效样本上命中为零，无有效对照交易日",
            authorization_state="unknown",
        )
    else:
        exec_status = adapt_quant_lab_result(
            payload,
            exit_code=exit_code,
            output_dir=output,
            summary=_summary_with_stat_status(result_summary),
            before_snapshot=before,
            started_at_ns=started_ns,
            preflight=preflight_dict,
            project_root=project,
        )
    return attach_execution_status(payload, exec_status), exit_code


def _execute(args):
    from data_preflight import preflight_quant_lab
    from execution_status import (
        STATUS_RETRYABLE_ERROR,
        STATUS_SUCCESS,
        adapt_quant_lab_result,
        attach_execution_status,
        evaluate_execution_status,
        snapshot_output_dir,
    )

    project = args.project.resolve()
    command = args.command
    if command == "idea":
        return _execute_idea(project, args)
    if command == "init":
        from quant_lab.project import init_project

        init_project(project)
        payload = {"command": command, "status": "initialized"}
        exec_status = evaluate_execution_status(
            entry="quant-lab", operation=command, exit_code=0, status=STATUS_SUCCESS, legacy_status="initialized",
        )
        return attach_execution_status(payload, exec_status), 0

    if not project.is_dir():
        raise ValueError("项目目录不存在，请显式初始化或指定现有项目")
    plan_path = getattr(args, "plan", None)
    plan = _read_plan(project, plan_path) if plan_path else None
    inputs_path = getattr(args, "inputs", None)
    parsed_inputs = _read_json(_local_path(project, inputs_path)) if inputs_path is not None else None
    if command == "validate":
        payload = {"command": command, "status": "valid", "steps": len(plan["steps"])}
        exec_status = evaluate_execution_status(
            entry="quant-lab", operation=command, exit_code=0, status=STATUS_SUCCESS, legacy_status="valid",
        )
        return attach_execution_status(payload, exec_status), 0
    if command in {"plan", "branch"}:
        from quant_lab.experiment import create_experiment

        create_experiment(project, args.experiment, plan, parent_id=getattr(args, "parent", None))
        payload = {"command": command, "status": "saved", "experiment_id": args.experiment}
        exec_status = evaluate_execution_status(
            entry="quant-lab", operation=command, exit_code=0, status=STATUS_SUCCESS, legacy_status="saved",
        )
        return attach_execution_status(payload, exec_status), 0

    operation = _COMMAND_OPERATIONS.get(command)
    if operation and plan["steps"][-1]["operation"] != operation:
        raise ValueError(f"{command} 要求计划的最后一步为 {operation}")
    if command == "run" and args.parent and plan is None:
        raise ValueError("--parent 需要与新计划 --plan 同时使用")
    if command == "run" and args.new_attempt and plan is not None:
        raise ValueError("--new-attempt 使用既有计划；如需修改计划，请使用新实验 ID 派生分支")

    import xlsxwriter  # noqa: F401  # Preflight before a run can consume the test split.
    from quant_lab.experiment import ExperimentConflictError
    from quant_lab.project import ProjectLockBusyError
    from quant_lab.reporting import safe_text, write_report
    from report_json_stream import ArtifactSizeLimitExceeded

    output = _local_path(project, args.out)
    if output.exists() or not output.parent.is_dir():
        raise ValueError("报告须使用新目录，且其上级目录须已存在")

    started_ns = time.time_ns()
    before = snapshot_output_dir(output)
    preflight_dict = None
    # For split/partition plans, run metadata-only stage isolation preflight so test files are NEVER touched pre-registration.
    active_plan = plan
    if active_plan is None and command in {"run", "resume"}:
        try:
            from quant_lab.experiment import get_experiment
            active_plan = get_experiment(project, args.experiment)["plan"]
        except Exception:
            active_plan = None
    if isinstance(active_plan, dict) and active_plan.get("split") and isinstance(parsed_inputs, dict) and isinstance(parsed_inputs.get("partitions"), dict):
        try:
            pf = preflight_quant_lab(
                operation="quant-lab",
                project=project,
                as_of=active_plan.get("as_of"),
                stage="train",
                strict_oos=True,
                test_registered=False,
                split=active_plan.get("split"),
                partitions=parsed_inputs.get("partitions"),
                output_dir=output,
                output_must_not_exist=True,
            )
            preflight_dict = _reconcile_idea_preflight(pf.to_dict())
        except Exception:
            preflight_dict = None

    exit_code = 0
    status = "reported"
    result_summary = None
    try:
        result = _report_existing(project, args) if command == "report" else _engine_result(project, args, plan)
    except ProjectLockBusyError as exc:
        payload = {"command": command, "status": STATUS_RETRYABLE_ERROR, "error": safe_text(str(exc))}
        exec_status = evaluate_execution_status(
            entry="quant-lab", operation=command, exit_code=2, status=STATUS_RETRYABLE_ERROR,
            legacy_status=STATUS_RETRYABLE_ERROR, reason_code="project_lock_busy", message=str(exc),
        )
        return attach_execution_status(payload, exec_status), 2
    except ExperimentConflictError as exc:
        # A concurrent call may already be writing the winning attempt's report.
        payload = {"command": command, "status": "failed", "error": safe_text(str(exc))}
        return attach_execution_status(payload, adapt_quant_lab_result(payload, exit_code=2)), 2
    except Exception as exc:
        warnings = [safe_text(str(exc))]
        if command == "resume":
            warnings.append(
                "恢复必须使用同一阶段、同一内容和版本的数据。若输入已改变，请使用新实验 ID 派生分支，"
                "并保留原记录。新分支继续遵守已消费测试窗的限制。"
            )
        result = _envelope(
            {"status": "failed", "command": command, "experiment_id": getattr(args, "experiment", None),
             "error_type": type(exc).__name__},
            warnings=warnings,
        )
        exit_code = 2
        status = "failed"
    else:
        summary = result["summary"]
        result_summary = summary
        engine_status = summary.get("status", summary.get("result", {}).get("status"))
        if engine_status in {"error", "failed", "interrupted", "no_result", "baseline_failed"}:
            status, exit_code = engine_status, 2

    try:
        write_report(result, output, include_securities=args.include_securities)
    except ArtifactSizeLimitExceeded as exc:
        recovery = None
        if command != "report" and getattr(args, "experiment", None) and status != "failed":
            recovery = _REPORT_RECOVERY
        return _report_size_limit_result(command, exc, preflight_dict, recovery=recovery)
    except Exception as exc:
        if command != "report" and getattr(args, "experiment", None) and status != "failed":
            raise RuntimeError(f"引擎已返回，报告写入失败。{_REPORT_RECOVERY}") from exc
        raise RuntimeError(f"报告写入失败（{type(exc).__name__}）") from exc
    payload = {"command": command, "status": status, "report": str(output.relative_to(project))}
    exec_status = adapt_quant_lab_result(
        payload,
        exit_code=exit_code,
        output_dir=output,
        summary=_summary_with_stat_status(result_summary),
        before_snapshot=before,
        started_at_ns=started_ns,
        preflight=preflight_dict,
        project_root=project,
    )
    return attach_execution_status(payload, exec_status), exit_code


def main():
    args = _arguments()
    _import_shared()
    try:
        message, exit_code = _execute(args)
    except Exception as exc:
        from execution_status import adapt_quant_lab_result, attach_execution_status
        from quant_lab.idea import IdeaClarificationError
        from quant_lab.reporting import safe_text

        if isinstance(exc, IdeaClarificationError):
            clarifications = [
                {
                    **item,
                    "message": safe_text(str(item["message"])),
                }
                for item in exc.clarifications
            ]
            message = {
                "command": args.command,
                "status": "clarification_needed",
                "error": safe_text(str(exc)),
                "clarifications": clarifications,
            }
        else:
            message = {"command": args.command, "status": "error", "error": safe_text(str(exc))}
        exit_code = 2
        exec_status = adapt_quant_lab_result(message, exit_code=exit_code)
        message = attach_execution_status(message, exec_status)
    print(json.dumps(message, ensure_ascii=True))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
