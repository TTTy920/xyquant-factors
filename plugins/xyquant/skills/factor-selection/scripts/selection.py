#!/usr/bin/env python3
"""Factor-Selection CLI: physically isolated selection, freeze-before-evaluate OOS, rolling, and downstream export."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from typing import Any

_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from selection_adapter import (
    discover_selection_backends,
    export_downstream_rules_dict,
    load_physically_sliced_inputs,
    run_frozen_oos_evaluation,
    run_rolling_selection_pipeline,
    run_selection_fit,
)
from selection_report import publish_selection_reports
from selection_schema import SelectionCLIConfig, SelectionValidationError, verify_frozen_spec_dict

_PLUGIN_ROOT = str(Path(__file__).resolve().parents[3])
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)
from xyquant_data import DataPathError, data_path
from shared.data_preflight import run_preflight
from shared.execution_status import (
    ExecutionItem,
    STATUS_FAILED,
    STATUS_INSUFFICIENT_DATA,
    STATUS_NO_RESULT,
    STATUS_PARTIAL_SUCCESS,
    STATUS_SUCCESS,
    attach_execution_status,
    classify_error,
    evaluate_execution_status,
    map_legacy_status,
    snapshot_output_dir,
    verify_run_artifacts,
)

SELECTION_RESULTS = ("results", "factor-selection")


def _soften_selection_preflight(pf_dict: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(pf_dict, dict):
        return pf_dict
    soft_codes = {"interior_price_gap", "unknown_listing", "time_coverage_insufficient"}
    blocking = []
    warnings = list(pf_dict.get("warnings") or [])
    for item in pf_dict.get("blocking_reasons") or []:
        if isinstance(item, dict) and item.get("code") in soft_codes:
            warnings.append({**item, "severity": "warn"})
        else:
            blocking.append(item)
    gaps = []
    for gap in pf_dict.get("gaps") or []:
        if isinstance(gap, dict) and gap.get("gap_type") in ("missing_price", "unknown_listing"):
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


def _run_selection_preflight(
    *,
    start: str | None,
    end: str | None,
    as_of: str | None,
    frequency: str | None,
    required_factors: list[str] | None,
    factors_df: Any,
    market_df: Any,
    stage: str | None = None,
    strict_oos: bool = False,
    test_registered: bool = False,
    freeze_id: str | None = None,
) -> dict[str, Any]:
    pf = run_preflight(
        "factor-selection",
        start=start,
        end=end,
        as_of=as_of,
        frequency=frequency,
        required_factors=required_factors or (),
        required_datasets=(),
        stage=stage,
        strict_oos=strict_oos,
        test_registered=test_registered,
        freeze_id=freeze_id,
        tables={"factors": factors_df, "prices": market_df},
    )
    return _soften_selection_preflight(pf.to_dict()) or {}


def _load_config(args: argparse.Namespace) -> SelectionCLIConfig:
    if not getattr(args, "config", None):
        raise SelectionValidationError("必须提供 --config JSON 配置文件")
    p = Path(args.config)
    if not p.is_file():
        raise SelectionValidationError(f"配置文件不存在: {p}")
    raw = json.loads(p.read_text(encoding="utf-8-sig"))
    return SelectionCLIConfig.from_dict(raw)


def _out_parent(args: argparse.Namespace) -> Path:
    if getattr(args, "out", None):
        return Path(args.out).resolve()
    if getattr(args, "project", None):
        return data_path(Path(args.project), SELECTION_RESULTS, create=True)
    raise SelectionValidationError("必须指定 --project 或 --out 输出目录")


def _write_run_audit_and_public_status(bundle: Path, exec_status: Any) -> dict[str, Any]:
    """Persist full per-run artifact digests to bundle/execution_audit.json and return stable public status."""
    full_dict = exec_status.to_dict()
    target = bundle / "execution_audit.json"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False, dir=bundle, prefix=".audit-") as fh:
        tmp = Path(fh.name)
        try:
            json.dump(full_dict, fh, ensure_ascii=False, indent=2, allow_nan=False)
            fh.write("\n")
        except BaseException:
            fh.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    public_dict = dict(full_dict)
    artifacts = dict(public_dict.get("artifacts") or {})
    artifacts["verified_files"] = [
        {"name": item["name"]}
        for item in (artifacts.get("verified_files") or [])
        if isinstance(item, dict) and "name" in item
    ]
    public_dict["artifacts"] = artifacts
    return public_dict


def _cmd_probe(_: argparse.Namespace) -> int:
    info = discover_selection_backends()
    exec_status = evaluate_execution_status(
        entry="factor-selection",
        operation="probe",
        exit_code=0,
        status=STATUS_SUCCESS if info.get("selection_engine_available") else STATUS_FAILED,
        legacy_status="ready" if info.get("selection_engine_available") else "unavailable",
    )
    print(json.dumps(attach_execution_status(info, exec_status), ensure_ascii=False, allow_nan=False))
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    cfg = _load_config(args)
    out: dict[str, Any] = {"status": "valid", "config_digest": cfg.config_digest(), "config": cfg.to_dict()}
    pf_dict = None
    if args.factor_file and args.market_file:
        as_of = cfg.split.selection_as_of if cfg.split else None
        f_df, m_df, _, meta = load_physically_sliced_inputs(
            args.factor_file, args.market_file, as_of_date=as_of, pool_path=args.pool_file
        )
        out["input_slice_check"] = meta
        pf_dict = _run_selection_preflight(
            start=cfg.split.train_start if cfg.split else None,
            end=as_of,
            as_of=as_of,
            frequency=cfg.obs_freq,
            required_factors=list(cfg.candidate_factors),
            factors_df=f_df,
            market_df=m_df,
            stage="train" if cfg.split else None,
            strict_oos=bool(cfg.split),
            test_registered=False,
        )
    exec_status = evaluate_execution_status(
        entry="factor-selection",
        operation="validate",
        exit_code=0,
        status=STATUS_SUCCESS,
        legacy_status="valid",
        preflight=pf_dict,
        authorization_state="unknown",
    )
    print(json.dumps(attach_execution_status(out, exec_status), ensure_ascii=False, allow_nan=False))
    return 0


def _cmd_fit(args: argparse.Namespace) -> int:
    cfg = _load_config(args)
    if cfg.split is None:
        raise SelectionValidationError("fit 模式要求配置包含 split（train_start/train_end/test_start/test_end）")
    out_parent = _out_parent(args)
    started_ns = time.time_ns()
    before = snapshot_output_dir(out_parent / args.run_id) if args.run_id else None
    # CRITICAL: Physically slice to selection_as_of BEFORE computing any statistics!
    f_df, m_df, p_df, s_meta = load_physically_sliced_inputs(
        args.factor_file, args.market_file,
        as_of_date=cfg.split.selection_as_of,
        pool_path=args.pool_file,
        data_spec_path=args.data_spec,
    )
    pf_dict = _run_selection_preflight(
        start=cfg.split.train_start,
        end=cfg.split.selection_as_of,
        as_of=cfg.split.selection_as_of,
        frequency=cfg.obs_freq,
        required_factors=list(cfg.candidate_factors),
        factors_df=f_df,
        market_df=m_df,
        stage="train",
        strict_oos=True,
        test_registered=False,
    )
    sel_res = run_selection_fit(cfg, f_df, m_df, p_df, s_meta)
    rules = export_downstream_rules_dict(sel_res)
    bundle = publish_selection_reports(
        out_parent, cfg, mode="fit",
        selection_result=sel_res, downstream_rules=rules, run_id=args.run_id,
    )
    artifacts = verify_run_artifacts(
        bundle,
        required_files=("metadata.json", "frozen_spec.json", "downstream_rules.json", "report.html", "report.md", "factor_selection.xlsx"),
        before_snapshot=before,
        started_at_ns=started_ns,
        run_id=bundle.name,
    )
    is_empty = (not sel_res["frozen_spec"]["selected_factors"]) or sel_res["status"] == "empty_selection"
    exec_status = evaluate_execution_status(
        entry="factor-selection",
        operation="fit",
        exit_code=0,
        status=STATUS_NO_RESULT if is_empty else (map_legacy_status(sel_res["status"]) or STATUS_SUCCESS),
        legacy_status=sel_res["status"],
        artifacts=artifacts,
        require_artifacts=True,
        preflight=pf_dict,
        reason_code="empty_selection" if is_empty else None,
        warnings=sel_res["warnings"],
        run_id=bundle.name,
        authorization_state="unknown",
    )
    public_status = _write_run_audit_and_public_status(bundle, exec_status)
    out = attach_execution_status({
        "status": sel_res["status"],
        "output_dir": str(bundle),
        "frozen_spec_path": str(bundle / "frozen_spec.json"),
        "downstream_rules_path": str(bundle / "downstream_rules.json"),
        "spec_sha256": sel_res["frozen_spec"]["spec_sha256"],
        "selected_factors": sel_res["frozen_spec"]["selected_factors"],
        "oos_physically_excluded": s_meta["oos_physically_excluded"],
        "warnings": sel_res["warnings"],
    }, public_status)
    print(json.dumps(out, ensure_ascii=False, allow_nan=False))
    return 0


def _cmd_evaluate(args: argparse.Namespace) -> int:
    cfg = _load_config(args)
    spec_path = Path(args.frozen_spec)
    if not spec_path.is_file():
        raise SelectionValidationError(f"冻结规范文件不存在: {spec_path}")
    frozen_spec = verify_frozen_spec_dict(json.loads(spec_path.read_text(encoding="utf-8-sig")))
    eval_start = args.eval_start or (cfg.split.test_start if cfg.split else None)
    eval_end = args.eval_end or (cfg.split.test_end if cfg.split else None)
    if not eval_start or not eval_end:
        raise SelectionValidationError("evaluate 模式必须提供 eval_start/eval_end（命令行或 config.split）")
    if eval_start <= frozen_spec["selection_as_of"]:
        raise SelectionValidationError(
            f"物理隔离违规：eval_start ({eval_start}) 必须严格晚于 selection_as_of ({frozen_spec['selection_as_of']})"
        )
    out_parent = _out_parent(args)
    started_ns = time.time_ns()
    before = snapshot_output_dir(out_parent / args.run_id) if args.run_id else None
    f_oos, m_oos, p_oos, oos_meta = load_physically_sliced_inputs(
        args.factor_file, args.market_file,
        min_date=eval_start, as_of_date=eval_end,
        pool_path=args.pool_file, data_spec_path=args.data_spec,
    )
    pf_dict = _run_selection_preflight(
        start=eval_start,
        end=eval_end,
        as_of=eval_end,
        frequency=cfg.obs_freq,
        required_factors=list(frozen_spec.get("selected_factors") or ()),
        factors_df=f_oos,
        market_df=m_oos,
        stage="test",
        strict_oos=True,
        test_registered=True,
        freeze_id=frozen_spec["spec_sha256"],
    )
    oos_res = run_frozen_oos_evaluation(
        frozen_spec, cfg, f_oos, m_oos, p_oos,
        eval_start=eval_start, eval_end=eval_end,
        all_candidates=list(cfg.candidate_factors) or None,
        oos_meta=oos_meta,
    )
    bundle = publish_selection_reports(
        out_parent, cfg, mode="evaluate",
        selection_result={"frozen_spec": frozen_spec, "candidate_audit": [], "warnings": []},
        oos_result=oos_res,
        downstream_rules={"frozen_spec": frozen_spec},
        run_id=args.run_id,
    )
    exit_code = 2 if oos_res["status"] == "no_result" else 0
    artifacts = verify_run_artifacts(
        bundle,
        required_files=("metadata.json", "oos_comparison.csv", "per_factor_oos.csv", "report.html", "report.md", "factor_selection.xlsx"),
        before_snapshot=before,
        started_at_ns=started_ns,
        run_id=bundle.name,
    )
    exec_status = evaluate_execution_status(
        entry="factor-selection",
        operation="evaluate",
        exit_code=exit_code,
        status=STATUS_NO_RESULT if oos_res["status"] == "no_result" else (map_legacy_status(oos_res["status"]) or STATUS_SUCCESS),
        legacy_status=oos_res["status"],
        artifacts=artifacts,
        require_artifacts=True,
        preflight=pf_dict,
        reason_code="no_result" if oos_res["status"] == "no_result" else None,
        warnings=oos_res["warnings"],
        run_id=bundle.name,
        authorization_state="unknown",
    )
    public_status = _write_run_audit_and_public_status(bundle, exec_status)
    out = attach_execution_status({
        "status": oos_res["status"],
        "output_dir": str(bundle),
        "spec_sha256": frozen_spec["spec_sha256"],
        "eval_range": oos_res["eval_range"],
        "comparison_table": oos_res["comparison_table"],
        "warnings": oos_res["warnings"],
    }, public_status)
    print(json.dumps(out, ensure_ascii=False, allow_nan=False))
    return exit_code


def _cmd_run(args: argparse.Namespace) -> int:
    cfg = _load_config(args)
    if cfg.split is None:
        raise SelectionValidationError("run 模式要求配置包含 split")
    out_parent = _out_parent(args)
    started_ns = time.time_ns()
    before = snapshot_output_dir(out_parent / args.run_id) if args.run_id else None
    # Phase 1: Fit strictly on date <= selection_as_of (physically excluding test rows)
    f_fit, m_fit, p_fit, s_meta = load_physically_sliced_inputs(
        args.factor_file, args.market_file,
        as_of_date=cfg.split.selection_as_of,
        pool_path=args.pool_file, data_spec_path=args.data_spec,
    )
    pf_fit = _run_selection_preflight(
        start=cfg.split.train_start,
        end=cfg.split.selection_as_of,
        as_of=cfg.split.selection_as_of,
        frequency=cfg.obs_freq,
        required_factors=list(cfg.candidate_factors),
        factors_df=f_fit,
        market_df=m_fit,
        stage="train",
        strict_oos=True,
        test_registered=False,
    )
    sel_res = run_selection_fit(cfg, f_fit, m_fit, p_fit, s_meta)
    # Phase 2: Freeze verified -> load independent OOS [test_start, test_end]
    frozen_spec = verify_frozen_spec_dict(sel_res["frozen_spec"])
    f_oos, m_oos, p_oos, oos_meta = load_physically_sliced_inputs(
        args.factor_file, args.market_file,
        min_date=cfg.split.test_start, as_of_date=cfg.split.test_end,
        pool_path=args.pool_file, data_spec_path=args.data_spec,
    )
    all_cand_dirs = {
        str(r["factor_name"]): int(r.get("direction", 1))
        for r in (sel_res.get("candidate_audit") or [])
        if r.get("factor_name") and r.get("direction") in (1, -1)
    }
    oos_res = run_frozen_oos_evaluation(
        frozen_spec, cfg, f_oos, m_oos, p_oos,
        eval_start=cfg.split.test_start, eval_end=cfg.split.test_end,
        all_candidates=list(cfg.candidate_factors) or None,
        all_candidate_directions=all_cand_dirs or None,
        oos_meta=oos_meta,
    )
    rules = export_downstream_rules_dict(sel_res, oos_res)
    bundle = publish_selection_reports(
        out_parent, cfg, mode="run",
        selection_result=sel_res, oos_result=oos_res, downstream_rules=rules, run_id=args.run_id,
    )
    exit_code = 2 if oos_res["status"] == "no_result" else 0
    artifacts = verify_run_artifacts(
        bundle,
        required_files=("metadata.json", "frozen_spec.json", "downstream_rules.json", "oos_comparison.csv", "report.html", "report.md", "factor_selection.xlsx"),
        before_snapshot=before,
        started_at_ns=started_ns,
        run_id=bundle.name,
    )
    fit_empty = (not frozen_spec.get("selected_factors")) or sel_res["status"] == "empty_selection"
    fit_status = STATUS_NO_RESULT if fit_empty else (map_legacy_status(sel_res["status"]) or STATUS_SUCCESS)
    oos_status = STATUS_NO_RESULT if oos_res["status"] == "no_result" else (map_legacy_status(oos_res["status"]) or STATUS_SUCCESS)
    items = [
        ExecutionItem(
            name="fit_and_freeze",
            status=fit_status,
            legacy_status=sel_res["status"],
            produced_result=not fit_empty,
            artifact_verified=artifacts.verified,
        ),
        ExecutionItem(
            name="oos_evaluation",
            status=oos_status,
            legacy_status=oos_res["status"],
            produced_result=(oos_status in (STATUS_SUCCESS, STATUS_PARTIAL_SUCCESS)),
            artifact_verified=artifacts.verified,
        ),
    ]
    exec_status = evaluate_execution_status(
        entry="factor-selection",
        operation="run",
        exit_code=exit_code,
        legacy_status=oos_res["status"],
        items=items,
        artifacts=artifacts,
        require_artifacts=True,
        preflight=pf_fit,
        warnings=sel_res["warnings"] + oos_res["warnings"],
        run_id=bundle.name,
        authorization_state="unknown",
    )
    public_status = _write_run_audit_and_public_status(bundle, exec_status)
    out = attach_execution_status({
        "status": oos_res["status"],
        "output_dir": str(bundle),
        "spec_sha256": frozen_spec["spec_sha256"],
        "selected_factors": frozen_spec["selected_factors"],
        "oos_physically_excluded_in_fit": s_meta["oos_physically_excluded"],
        "comparison_table": oos_res["comparison_table"],
        "warnings": sel_res["warnings"] + oos_res["warnings"],
    }, public_status)
    print(json.dumps(out, ensure_ascii=False, allow_nan=False))
    return exit_code


def _cmd_rolling(args: argparse.Namespace) -> int:
    cfg = _load_config(args)
    out_parent = _out_parent(args)
    started_ns = time.time_ns()
    before = snapshot_output_dir(out_parent / args.run_id) if args.run_id else None
    roll_res = run_rolling_selection_pipeline(
        cfg, args.factor_file, args.market_file,
        pool_path=args.pool_file, data_spec_path=args.data_spec,
    )
    bundle = publish_selection_reports(
        out_parent, cfg, mode="rolling",
        rolling_result=roll_res, run_id=args.run_id,
    )
    exit_code = 2 if roll_res["status"] == "no_result" else 0
    artifacts = verify_run_artifacts(
        bundle,
        required_files=("metadata.json", "window_summary.csv", "roster_stability.csv", "report.html", "report.md", "factor_selection.xlsx"),
        before_snapshot=before,
        started_at_ns=started_ns,
        run_id=bundle.name,
    )
    exec_status = evaluate_execution_status(
        entry="factor-selection",
        operation="rolling",
        exit_code=exit_code,
        status=STATUS_NO_RESULT if roll_res["status"] == "no_result" else (map_legacy_status(roll_res["status"]) or STATUS_SUCCESS),
        legacy_status=roll_res["status"],
        artifacts=artifacts,
        require_artifacts=True,
        reason_code="no_result" if roll_res["status"] == "no_result" else None,
        warnings=roll_res["warnings"],
        run_id=bundle.name,
        authorization_state="unknown",
    )
    public_status = _write_run_audit_and_public_status(bundle, exec_status)
    out = attach_execution_status({
        "status": roll_res["status"],
        "output_dir": str(bundle),
        "n_windows": roll_res["n_windows"],
        "stitched_oos_summary": roll_res["stitched_oos_summary"],
        "roster_stability": roll_res["roster_stability"],
        "warnings": roll_res["warnings"],
    }, public_status)
    print(json.dumps(out, ensure_ascii=False, allow_nan=False))
    return exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("probe", help="只读探测 factor_selection_engine / factor_lab_engine / factor_lab_data 就绪状态")

    for name, help_text in (
        ("validate", "校验筛选配置与物理隔离规则"),
        ("fit", "仅在 selection_as_of 之前执行筛选并冻结规范（物理不读独立测试期）"),
        ("evaluate", "按已冻结规范在独立样本外评估"),
        ("run", "先物理截断拟合冻结、再独立样本外评估并导出下游规则"),
        ("rolling", "执行滚动窗口筛选与拼接样本外评估"),
    ):
        sp = sub.add_parser(name, help=help_text)
        sp.add_argument("--config", required=True, type=Path, help="factor-selection JSON 配置文件")
        sp.add_argument("--factor-file", dest="factor_file", type=Path, help="逻辑因子长表 CSV/Parquet")
        sp.add_argument("--market-file", dest="market_file", type=Path, help="逻辑行情表 CSV/Parquet")
        sp.add_argument("--pool-file", dest="pool_file", type=Path, help="可选历史股票池成份表")
        sp.add_argument("--data-spec", dest="data_spec", type=Path, help="可选数据层参数 JSON")
        if name in ("fit", "evaluate", "run", "rolling"):
            sp.add_argument("--project", type=Path, help="客户项目根目录（输出至 xyquant-data/results/factor-selection/<run_id>）")
            sp.add_argument("--out", type=Path, help="自定义输出父目录")
            sp.add_argument("--run-id", dest="run_id", help="可选运行目录名")
        if name == "evaluate":
            sp.add_argument("--frozen-spec", dest="frozen_spec", required=True, type=Path, help="冻结规范 frozen_spec.json")
            sp.add_argument("--eval-start", dest="eval_start", help="独立评估起始日 YYYY-MM-DD")
            sp.add_argument("--eval-end", dest="eval_end", help="独立评估截止日 YYYY-MM-DD")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "probe":
            return _cmd_probe(args)
        if args.command == "validate":
            return _cmd_validate(args)
        if args.command == "fit":
            return _cmd_fit(args)
        if args.command == "evaluate":
            return _cmd_evaluate(args)
        if args.command == "run":
            return _cmd_run(args)
        if args.command == "rolling":
            return _cmd_rolling(args)
        raise SelectionValidationError(f"未知子命令: {args.command}")
    except Exception as exc:
        msg = str(exc) if isinstance(exc, (SelectionValidationError, DataPathError, FileExistsError)) else "参数或数据契约校验失败，请检查配置日期、隔离期与逻辑输入表。"
        err_status, err_rc = classify_error(message=msg)
        exec_status = evaluate_execution_status(
            entry="factor-selection",
            operation=args.command,
            exit_code=2,
            status=err_status,
            legacy_status="error",
            reason_code=err_rc,
            error_message=msg,
        )
        print(json.dumps(
            attach_execution_status({"status": "error", "error_type": type(exc).__name__, "message": msg}, exec_status),
            ensure_ascii=False,
        ))
        return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
