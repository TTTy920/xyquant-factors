#!/usr/bin/env python3
"""Factor-Lab CLI: deep factor research, NL routing, validation & offline reporting.

Preserves legacy factor-rankic (rankic.py) untouched while adding batch/single factor,
multi-pool comparison, same-scope alignment, raw vs neutralized, IC decay, group NAV,
turnover/cost analysis, and offline Chinese HTML/Excel/CSV/metadata deliverables.
"""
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

from lab_adapter import (
    build_inputs_via_data_layer,
    discover_shared_backends,
    load_logical_tables,
    run_factor_lab_research,
)
from lab_report import publish_lab_reports
from lab_router import route_query
from lab_schema import LabCLIConfig, LabValidationError

_PLUGIN_ROOT = str(Path(__file__).resolve().parents[3])
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)
from xyquant_data import DataPathError, RANKIC_RESULTS, data_path
from shared.data_preflight import preflight_factor_operation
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


def _soften_lab_preflight(pf_dict: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(pf_dict, dict):
        return pf_dict
    soft_codes = {"interior_price_gap", "unknown_listing"}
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


def _run_lab_preflight(
    config: LabCLIConfig,
    *,
    project: Path | None = None,
    factors_df: Any = None,
    market_df: Any = None,
    data_kwargs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tables = None
    required_datasets = None
    if factors_df is not None and market_df is not None:
        tables = {"factors": factors_df, "prices": market_df}
        required_datasets = ()
    extra = {}
    if config.horizons:
        extra["horizons"] = list(config.horizons)
    if data_kwargs and data_kwargs.get("price_end"):
        extra["price_through"] = data_kwargs["price_end"]
    pf = preflight_factor_operation(
        "factor-lab",
        project=project or (data_kwargs.get("project") if isinstance(data_kwargs, dict) else None),
        start=config.start,
        end=config.end,
        as_of=config.as_of_date,
        frequency=config.obs_freq,
        required_factors=list(config.factors),
        tables=tables,
        extra=extra or None,
    ) if required_datasets is None else _preflight_logical_lab(config, tables, extra)
    return _soften_lab_preflight(pf.to_dict()) or {}


def _preflight_logical_lab(config: LabCLIConfig, tables: dict[str, Any], extra: dict[str, Any]):
    from shared.data_preflight import run_preflight
    return run_preflight(
        "factor-lab",
        start=config.start,
        end=config.end,
        as_of=config.as_of_date,
        frequency=config.obs_freq,
        required_factors=list(config.factors),
        required_datasets=(),
        tables=tables,
        extra=extra or None,
    )


def _load_config_from_args(args: argparse.Namespace) -> LabCLIConfig:
    payload: dict[str, Any] = {}
    if getattr(args, "config", None):
        cfg_path = Path(args.config)
        if not cfg_path.is_file():
            raise LabValidationError(f"配置文件不存在: {cfg_path}")
        with cfg_path.open(encoding="utf-8-sig") as fh:
            raw = json.load(fh)
        payload = dict(raw.get("parameters", raw))
    if getattr(args, "factor", None):
        payload["factors"] = list(args.factor)
    if getattr(args, "start", None):
        payload["start"] = args.start
    if getattr(args, "end", None):
        payload["end"] = args.end
    if getattr(args, "obs_freq", None):
        payload["obs_freq"] = args.obs_freq
    if getattr(args, "rebalance_freq", None):
        payload["rebalance_freq"] = args.rebalance_freq
    if getattr(args, "execution_mode", None):
        payload["execution_mode"] = args.execution_mode
    if getattr(args, "pool", None):
        pools = []
        for p in args.pool:
            if ":" in p:
                name, codes_str = p.split(":", 1)
                pools.append({"name": name, "codes": [c.strip() for c in codes_str.split(",") if c.strip()]})
            else:
                pools.append({"name": p, "codes": []})
        payload["pools"] = pools
    if getattr(args, "quantiles", None):
        payload["quantiles"] = [int(x.strip()) for x in str(args.quantiles).split(",") if x.strip()]
    if getattr(args, "neutralize", None):
        payload["neutralization_modes"] = [x.strip() for x in str(args.neutralize).split(",") if x.strip()]
    if getattr(args, "horizons", None):
        payload["horizons"] = [int(x.strip()) for x in str(args.horizons).split(",") if x.strip()]
    if getattr(args, "min_stocks", None) is not None:
        payload["min_stocks"] = args.min_stocks
    if getattr(args, "rolling_window", None) is not None:
        payload["rolling_window"] = args.rolling_window
    if getattr(args, "same_scope", None) is not None:
        payload["same_scope"] = args.same_scope
    if getattr(args, "buy_bps", None) is not None:
        payload["buy_bps"] = args.buy_bps
    if getattr(args, "sell_bps", None) is not None:
        payload["sell_bps"] = args.sell_bps
    if getattr(args, "snapshot_version", None):
        payload["snapshot_version"] = args.snapshot_version
    if getattr(args, "as_of_date", None):
        payload["as_of_date"] = args.as_of_date
    return LabCLIConfig.from_dict(payload)


def _resolve_output_parent(args: argparse.Namespace) -> Path:
    if getattr(args, "out", None):
        return Path(args.out).resolve()
    if getattr(args, "project", None):
        return data_path(Path(args.project), (*RANKIC_RESULTS, "lab"), create=True)
    raise LabValidationError("必须指定 --project 或 --out 输出目录")


def _write_run_audit_and_public_status(out_dir: Path, exec_status: Any) -> dict[str, Any]:
    """Persist full per-run artifact digests to out_dir/execution_audit.json and return stable public status."""
    full_dict = exec_status.to_dict()
    target = out_dir / "execution_audit.json"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False, dir=out_dir, prefix=".audit-") as fh:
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


def _cmd_route(args: argparse.Namespace) -> int:
    decision = route_query(args.query)
    print(json.dumps(decision, ensure_ascii=False, allow_nan=False))
    return 0


def _cmd_probe(_: argparse.Namespace) -> int:
    info = discover_shared_backends()
    exec_status = evaluate_execution_status(
        entry="factor-lab",
        operation="probe",
        exit_code=0,
        status=STATUS_SUCCESS if info.get("engine_available") else STATUS_FAILED,
        legacy_status="ready" if info.get("engine_available") else "unavailable",
    )
    print(json.dumps(attach_execution_status(info, exec_status), ensure_ascii=False, allow_nan=False))
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    config = _load_config_from_args(args)
    out: dict[str, Any] = {"status": "valid", "parameters": config.to_dict()}
    pf_dict = None
    if args.factor_file and args.market_file:
        factors_df, market_df, _, meta = load_logical_tables(
            Path(args.factor_file),
            Path(args.market_file),
            Path(args.pool_file) if args.pool_file else None,
        )
        out["input_validation"] = meta
        pf_dict = _run_lab_preflight(config, factors_df=factors_df, market_df=market_df)
    exec_status = evaluate_execution_status(
        entry="factor-lab",
        operation="validate",
        exit_code=0,
        status=STATUS_SUCCESS,
        legacy_status="valid",
        preflight=pf_dict,
        authorization_state="unknown",
    )
    print(json.dumps(attach_execution_status(out, exec_status), ensure_ascii=False, allow_nan=False))
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    config = _load_config_from_args(args)
    out_parent = _resolve_output_parent(args)
    started_ns = time.time_ns()
    before = snapshot_output_dir(out_parent / args.run_id) if args.run_id else None
    pf_dict = None
    if getattr(args, "data_spec", None):
        spec_path = Path(args.data_spec)
        if not spec_path.is_file():
            raise LabValidationError(f"数据层配置文件不存在: {spec_path}")
        with spec_path.open(encoding="utf-8-sig") as fh:
            data_kwargs = json.load(fh)
        engine_kwargs, input_meta = build_inputs_via_data_layer(data_kwargs)
        pf_dict = _run_lab_preflight(
            config,
            factors_df=engine_kwargs.get("factor_df"),
            market_df=engine_kwargs.get("market_df"),
            data_kwargs=data_kwargs,
        )
        result = run_factor_lab_research(config, input_meta=input_meta, engine_kwargs=engine_kwargs)
    else:
        if not args.factor_file or not args.market_file:
            raise LabValidationError("run 模式必须提供 --data-spec 或 (--factor-file 与 --market-file)")
        factors_df, market_df, pool_df, input_meta = load_logical_tables(
            Path(args.factor_file),
            Path(args.market_file),
            Path(args.pool_file) if args.pool_file else None,
        )
        pf_dict = _run_lab_preflight(config, factors_df=factors_df, market_df=market_df)
        result = run_factor_lab_research(config, factors_df, market_df, pool_df=pool_df, input_meta=input_meta)
    out_dir = publish_lab_reports(out_parent, config, result, run_id=args.run_id)
    exit_code = 2 if result["status"] == "no_result" else 0
    artifacts = verify_run_artifacts(
        out_dir,
        required_files=("metadata.json", "report.md", "report.html", "factor_lab.xlsx", "summary.csv", "periods.csv"),
        before_snapshot=before,
        started_at_ns=started_ns,
        run_id=out_dir.name,
    )
    items = []
    for row in result.get("comparison") or []:
        r_status = map_legacy_status(row.get("status")) or STATUS_FAILED
        items.append(ExecutionItem(
            name=f"{row.get('factor')}:{row.get('pool')}:{row.get('neutralize')}",
            status=r_status,
            legacy_status=str(row.get("status")) if row.get("status") is not None else None,
            produced_result=(r_status in (STATUS_SUCCESS, STATUS_PARTIAL_SUCCESS)),
            artifact_verified=artifacts.verified,
        ))
    exec_status = evaluate_execution_status(
        entry="factor-lab",
        operation="run",
        exit_code=exit_code,
        legacy_status=result["status"],
        items=items,
        artifacts=artifacts,
        require_artifacts=True,
        preflight=pf_dict,
        warnings=result["warnings"],
        run_id=out_dir.name,
        authorization_state="unknown",
    )
    public_status = _write_run_audit_and_public_status(out_dir, exec_status)
    summary_out = attach_execution_status({
        "status": result["status"],
        "output_dir": str(out_dir),
        "backends": {k: result["backends"][k] for k in ("engine", "data")},
        "point_in_time": result["point_in_time"],
        "comparison": result["comparison"],
        "warnings": result["warnings"],
    }, public_status)
    print(json.dumps(summary_out, ensure_ascii=False, allow_nan=False))
    return exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_route = sub.add_parser("route", help="自然语言路由：区分旧版 factor-rankic、factor-lab 或追问缺失项")
    p_route.add_argument("--query", required=True, help="用户自然语言需求")

    sub.add_parser("probe", help="只读探测 shared/factor_lab_engine 与 shared/factor_lab_data 接口就绪状态")

    for name, help_text in (("validate", "校验配置与统一逻辑输入契约"), ("run", "执行因子深度研究并输出离线报告")):
        sp = sub.add_parser(name, help=help_text)
        sp.add_argument("--config", type=Path, help="factor-lab JSON 配置文件")
        sp.add_argument("--factor", action="append", help="因子 ID，可重复传入以执行批量研究")
        sp.add_argument("--pool", action="append", help="股票池名称（如 all_a, hs300, zz500 或 custom:000001.SZ,600000.SH）")
        sp.add_argument("--start", help="观测起始日 YYYY-MM-DD")
        sp.add_argument("--end", help="观测截止日 YYYY-MM-DD")
        sp.add_argument("--obs-freq", dest="obs_freq", help="观测频率: daily/weekly/monthly/quarterly")
        sp.add_argument("--rebalance-freq", dest="rebalance_freq", help="调仓频率: daily/weekly/biweekly/monthly/quarterly/every_n")
        sp.add_argument("--execution-mode", dest="execution_mode", help="成交模式: close_to_close / next_close_to_close")
        sp.add_argument("--quantiles", help="分层组数，逗号分隔，如 5 或 5,10")
        sp.add_argument("--neutralize", help="中性化模式，逗号分隔，如 raw,industry_cap")
        sp.add_argument("--horizons", help="IC 衰减期数，逗号分隔，如 1,5,10,20")
        sp.add_argument("--min-stocks", dest="min_stocks", type=int, help="每期最低有效股票数（>=3）")
        sp.add_argument("--rolling-window", dest="rolling_window", type=int, help="滚动 IC 窗口期数")
        sp.add_argument("--same-scope", dest="same_scope", action="store_true", default=None, help="启用同口径共同样本对齐")
        sp.add_argument("--no-same-scope", dest="same_scope", action="store_false", help="关闭同口径共同样本对齐")
        sp.add_argument("--buy-bps", dest="buy_bps", type=float, help="买入费率（bps，简写映射）")
        sp.add_argument("--sell-bps", dest="sell_bps", type=float, help="卖出费率（bps，简写映射）")
        sp.add_argument("--snapshot-version", dest="snapshot_version", help="快照版本标识")
        sp.add_argument("--as-of-date", dest="as_of_date", help="报告截止日 YYYY-MM-DD")
        sp.add_argument("--factor-file", dest="factor_file", type=Path, help="逻辑因子长表 CSV/Parquet (date,stock_code,factor,value)")
        sp.add_argument("--market-file", dest="market_file", type=Path, help="逻辑行情表 CSV/Parquet (date,stock_code,adj_close,listed[,industry,float_cap])")
        sp.add_argument("--pool-file", dest="pool_file", type=Path, help="可选历史股票池成份表 CSV/Parquet (date,stock_code,pool)")
        sp.add_argument("--data-spec", dest="data_spec", type=Path, help="可选数据层参数 JSON，直接交由 shared.factor_lab_data.build_engine_inputs(...).to_engine_kwargs()")
        if name == "run":
            sp.add_argument("--project", type=Path, help="客户项目根目录（输出至 xyquant-data/results/rankic/lab/<run_id>）")
            sp.add_argument("--out", type=Path, help="自定义输出父目录")
            sp.add_argument("--run-id", dest="run_id", help="可选自定义运行目录名")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "route":
            return _cmd_route(args)
        if args.command == "probe":
            return _cmd_probe(args)
        if args.command == "validate":
            return _cmd_validate(args)
        if args.command == "run":
            return _cmd_run(args)
        raise LabValidationError(f"未知子命令: {args.command}")
    except Exception as exc:
        msg = str(exc) if isinstance(exc, (LabValidationError, DataPathError, FileExistsError)) else "参数或逻辑输入校验失败，请核对配置字段、ISO 日期、带后缀代码与本地文件。"
        err_status, err_rc = classify_error(message=msg)
        exec_status = evaluate_execution_status(
            entry="factor-lab",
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
