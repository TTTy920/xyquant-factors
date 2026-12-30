#!/usr/bin/env python3
"""Stage 3 customer CLI: frozen factor-selection rules -> synthesis (if >=2) -> screening -> strategy backtest."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
from typing import Any

import pandas as pd

THIS_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = THIS_DIR.parents[2]
SCREEN_SCRIPTS = PLUGIN_ROOT / "skills" / "factor-screening" / "scripts"
SYNTH_SCRIPTS = PLUGIN_ROOT / "skills" / "factor-synthesis" / "scripts"
for _p in (THIS_DIR, SCREEN_SCRIPTS, SYNTH_SCRIPTS, PLUGIN_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from screening_bridge import run_strategy_from_frozen_rules
from selection_adapter import load_physically_sliced_inputs
from synthesis_bridge import BridgeContractError
from xyquant_data import DataPathError, data_path
from shared.data_preflight import run_preflight
from shared.execution_status import (
    STATUS_SUCCESS,
    attach_execution_status,
    classify_error,
    evaluate_execution_status,
    map_legacy_status,
    snapshot_output_dir,
    verify_run_artifacts,
)


def _resolve_out_parent(args: argparse.Namespace) -> Path:
    if getattr(args, "out", None):
        return Path(args.out).resolve()
    if getattr(args, "project", None):
        return data_path(Path(args.project), ("results", "factor-selection", "strategy-backtest"), create=True)
    raise BridgeContractError("必须提供 --out 或 --project 输出目录")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sp = sub.add_parser("run", help="从冻结筛选规则直通合成、选股与策略回测")
    sp.add_argument("--downstream-rules", dest="downstream_rules", type=Path, help="固定模式 downstream_rules.json（或 frozen_spec.json）")
    sp.add_argument("--rolling-manifest", dest="rolling_manifest", type=Path, help="滚动模式窗口清单 JSON")
    sp.add_argument("--data-spec", dest="data_spec", type=Path, help="数据层参数 JSON（走 shared.factor_lab_data.build_engine_inputs）")
    sp.add_argument("--factor-file", dest="factor_file", type=Path, help="逻辑因子长表 CSV/Parquet")
    sp.add_argument("--market-file", dest="market_file", type=Path, help="逻辑行情表 CSV/Parquet")
    sp.add_argument("--pool-file", dest="pool_file", type=Path, help="可选历史股票池成份表")
    sp.add_argument("--start", required=True, help="回测起始日 YYYY-MM-DD（须严格晚于 selection_as_of）")
    sp.add_argument("--end", required=True, help="回测结束日 YYYY-MM-DD")
    sp.add_argument("--pool", required=True, help="股票池：all_a / csi500 / hs300 / custom")
    sp.add_argument("--codes", help="custom 股票池代码，逗号分隔")
    sp.add_argument("--top", required=True, type=int, help="目标持仓数量 Top N")
    sp.add_argument("--frequency", default="weekly", help="调仓频率：daily/weekly/biweekly/monthly/quarterly/every_n")
    sp.add_argument("--delay", type=int, default=1, help="信号后成交延迟交易日数（默认 1）")
    sp.add_argument("--ties", default="cash", choices=("cash", "code"), help="跨界同分处理：cash 或 code")
    sp.add_argument("--capital", type=float, default=1_000_000.0, help="初始资金")
    sp.add_argument("--buy-bps", dest="buy_bps", type=float, default=5.0, help="买入费率 bps")
    sp.add_argument("--sell-bps", dest="sell_bps", type=float, default=18.0, help="卖出费率 bps")
    sp.add_argument("--minimum", type=int, default=20, help="每期最低共同有效样本数")
    sp.add_argument("--scoring-mode", dest="scoring_mode", default="exact_selection_recipe",
                    choices=("exact_selection_recipe", "synthesis_percentile"),
                    help="多因子打分口径：默认 exact_selection_recipe（严格保持筛选标准化与缺失口径）")
    sp.add_argument("--project", type=Path, help="客户项目目录")
    sp.add_argument("--out", type=Path, help="自定义输出父目录")
    sp.add_argument("--run-id", dest="run_id", default="strategy-run", help="输出运行目录名")

    args = parser.parse_args(argv)
    try:
        downstream_rules = None
        rolling_windows = None
        if args.rolling_manifest:
            if not args.rolling_manifest.is_file():
                raise BridgeContractError(f"滚动清单不存在: {args.rolling_manifest}")
            raw_manifest = json.loads(args.rolling_manifest.read_text(encoding="utf-8-sig"))
            rolling_windows = []
            for item in raw_manifest:
                r_path = Path(item["downstream_rules_path"])
                rolling_windows.append({
                    "effective_start": item["effective_start"],
                    "effective_end": item["effective_end"],
                    "downstream_rules": json.loads(r_path.read_text(encoding="utf-8-sig")),
                })
        elif args.downstream_rules:
            if not args.downstream_rules.is_file():
                raise BridgeContractError(f"冻结规则文件不存在: {args.downstream_rules}")
            downstream_rules = json.loads(args.downstream_rules.read_text(encoding="utf-8-sig"))
        else:
            raise BridgeContractError("必须提供 --downstream-rules 或 --rolling-manifest")

        f_df, m_df, p_df, s_meta = load_physically_sliced_inputs(
            args.factor_file, args.market_file,
            min_date=args.start, as_of_date=None,
            pool_path=args.pool_file, data_spec_path=args.data_spec,
        )
        ctx = s_meta.get("_engine_context") or {}
        universes_map = ctx.get("universes")
        if universes_map is None and p_df is not None and not p_df.empty:
            universes_map = {}
            for pname, grp in p_df.groupby(p_df["pool"].astype(str).str.lower()):
                sub_u = grp[["date", "stock_code"]].copy()
                sub_u["in_universe"] = 1
                universes_map[str(pname)] = sub_u

        out_parent = _resolve_out_parent(args)
        started_ns = time.time_ns()
        before = snapshot_output_dir(out_parent / args.run_id) if args.run_id else None
        pf_dict = None
        try:
            pf = run_preflight(
                "factor-selection",
                start=args.start,
                end=args.end,
                as_of=args.end,
                frequency=args.frequency,
                required_datasets=(),
                tables={"factors": f_df, "prices": m_df},
            ).to_dict()
            soft_codes = {"interior_price_gap", "unknown_listing", "time_coverage_insufficient"}
            blocking = [x for x in (pf.get("blocking_reasons") or []) if not (isinstance(x, dict) and x.get("code") in soft_codes)]
            warnings = list(pf.get("warnings") or []) + [
                {**x, "severity": "warn"} for x in (pf.get("blocking_reasons") or [])
                if isinstance(x, dict) and x.get("code") in soft_codes
            ]
            pf_dict = dict(pf, blocking_reasons=blocking, warnings=warnings)
            if not blocking and pf.get("overall_status") == "blocked":
                pf_dict["overall_status"] = "ready_with_warnings" if (warnings or pf.get("unknowns")) else "ready"
                pf_dict["can_proceed"] = True
                pf_dict["ready"] = True
                pf_dict["status"] = "success"
        except Exception:
            pf_dict = None

        custom_codes = [c.strip() for c in args.codes.split(",") if c.strip()] if args.codes else None
        out = run_strategy_from_frozen_rules(
            downstream_rules=downstream_rules,
            rolling_windows=rolling_windows,
            factor_df=f_df,
            market_df=m_df,
            calendar_dates=s_meta.get("calendar_dates"),
            universes_map=universes_map,
            start=args.start,
            end=args.end,
            pool_name=args.pool,
            top=args.top,
            frequency=args.frequency,
            delay=args.delay,
            ties=args.ties,
            capital=args.capital,
            buy_bps=args.buy_bps,
            sell_bps=args.sell_bps,
            minimum=args.minimum,
            scoring_mode=args.scoring_mode,
            custom_codes=custom_codes,
            out_parent=out_parent,
            run_id=args.run_id,
            data_provenance={"source_hashes": s_meta.get("source_hashes"), "data_version_digest": s_meta.get("data_version_digest")},
        )
        out_dir = out.get("output_dir") if isinstance(out, dict) else None
        artifacts = None
        if out_dir and Path(out_dir).is_dir():
            artifacts = verify_run_artifacts(
                out_dir,
                before_snapshot=before,
                started_at_ns=started_ns,
            )
        legacy_st = out.get("status") if isinstance(out, dict) else None
        exec_status = evaluate_execution_status(
            entry="factor-selection",
            operation="selection-to-strategy",
            exit_code=0,
            status=map_legacy_status(legacy_st) or STATUS_SUCCESS,
            legacy_status=legacy_st,
            artifacts=artifacts,
            require_artifacts=bool(out_dir),
            preflight=pf_dict,
            authorization_state="unknown",
        )
        print(json.dumps(attach_execution_status(out, exec_status), ensure_ascii=False, allow_nan=False))
        return 0
    except Exception as exc:
        msg = str(exc) if isinstance(exc, (BridgeContractError, DataPathError, ValueError, FileExistsError)) else "下游策略回测桥接失败，请核对冻结规范、日期与输入契约。"
        err_status, err_rc = classify_error(message=msg)
        exec_status = evaluate_execution_status(
            entry="factor-selection",
            operation="selection-to-strategy",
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
