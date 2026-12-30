"""Downstream screening & strategy backtest bridge consuming verified frozen selection rules."""
from __future__ import annotations

import csv
from datetime import date
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from typing import Any

import numpy as np
import pandas as pd

SCREEN_SCRIPTS = Path(__file__).resolve().parent
SYNTH_SCRIPTS = SCREEN_SCRIPTS.parents[1] / "factor-synthesis" / "scripts"
for _p in (SCREEN_SCRIPTS, SYNTH_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import backtest_engine
import backtest_report
from synthesis_bridge import BridgeContractError, synthesize_from_frozen_rules, verify_frozen_spec_integrity

COMPOSITE_FACTOR_ID = "SELECTION_COMPOSITE"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _iso_to_date(value: str) -> date:
    return date.fromisoformat(str(value).strip())


def _build_backtest_market_and_calendar(
    market_df: pd.DataFrame,
    calendar_dates: list[str] | None,
) -> tuple[list[date], dict[date, dict[str, dict[str, Any]]]]:
    mdf = market_df.copy()
    mdf["date"] = mdf["date"].astype(str)
    mdf["stock_code"] = mdf["stock_code"].astype(str).str.upper()
    mdf["adj_close"] = pd.to_numeric(mdf["adj_close"], errors="coerce")
    mdf["listed"] = pd.to_numeric(mdf["listed"], errors="coerce")

    cal_strs = sorted(set(calendar_dates)) if calendar_dates else sorted(mdf["date"].unique().tolist())
    cal_objs = [_iso_to_date(d) for d in cal_strs]

    market: dict[date, dict[str, dict[str, Any]]] = {}
    for dt_str, grp in mdf.groupby("date", sort=False):
        d_obj = _iso_to_date(str(dt_str))
        day_map: dict[str, dict[str, Any]] = {}
        for row in grp.itertuples(index=False):
            code = str(row.stock_code)
            px = float(row.adj_close) if (row.adj_close is not None and np.isfinite(row.adj_close)) else None
            listed_val = float(row.listed) if (row.listed is not None and np.isfinite(row.listed)) else None
            tradeable = bool(px is not None and px > 0.0 and listed_val == 1.0)
            delisted = bool(listed_val == 0.0)
            day_map[code] = {
                "close": px,
                "open": None,
                "vwap": None,
                "buy": tradeable,
                "sell": tradeable,
                "delisted": delisted,
                "settlement": None,
                "buy_reason": "" if tradeable else ("已退市" if delisted else "价格或状态缺失"),
                "sell_reason": "" if tradeable else ("已退市" if delisted else "价格或状态缺失"),
            }
        market[d_obj] = day_map
    return cal_objs, market


def _build_universe_by_date(
    market_df: pd.DataFrame,
    pool_name: str,
    universes_map: dict[str, Any] | None,
    custom_codes: list[str] | None = None,
) -> dict[str, list[str]]:
    mdf = market_df.copy()
    mdf["date"] = mdf["date"].astype(str)
    mdf["stock_code"] = mdf["stock_code"].astype(str).str.upper()
    mdf["listed"] = pd.to_numeric(mdf["listed"], errors="coerce")

    listed_by_date: dict[str, set[str]] = {}
    for dt_str, grp in mdf.groupby("date", sort=False):
        listed_by_date[str(dt_str)] = set(grp.loc[grp["listed"] == 1.0, "stock_code"].tolist())

    pname = (pool_name or "all_a").strip().lower()
    if pname == "all_a":
        return {d: sorted(cs) for d, cs in listed_by_date.items()}
    if pname == "custom":
        cset = {c.strip().upper() for c in (custom_codes or [])}
        return {d: sorted(cs & cset) for d, cs in listed_by_date.items()}
    if not universes_map or pname not in universes_map:
        raise BridgeContractError(f"缺少股票池 {pname} 的历史成份数据（禁止用全A替代指数池）")
    u_val = universes_map[pname]
    out: dict[str, list[str]] = {}
    if isinstance(u_val, pd.DataFrame):
        u_df = u_val.copy()
        u_df["date"] = u_df["date"].astype(str)
        u_df["stock_code"] = u_df["stock_code"].astype(str).str.upper()
        if "in_universe" in u_df.columns:
            u_df = u_df[u_df["in_universe"].astype(bool)]
        u_dates = sorted(u_df["date"].unique().tolist())
        members_on = {d: set(g["stock_code"].tolist()) for d, g in u_df.groupby("date", sort=False)}
        for dt_str, listed_set in listed_by_date.items():
            # Strictly snapshot_date <= dt_str (zero backfill!)
            eligible = [ud for ud in u_dates if ud <= dt_str]
            if not eligible:
                out[dt_str] = []
            else:
                out[dt_str] = sorted(listed_set & members_on[eligible[-1]])
        return out
    static_set = {str(c).strip().upper() for c in u_val}
    return {d: sorted(cs & static_set) for d, cs in listed_by_date.items()}


def _compute_performance_summary(daily_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not daily_rows:
        return []
    navs = np.array([float(r["nav"]) for r in daily_rows], dtype=float)
    rets = np.array([float(r["daily_return"]) for r in daily_rows[1:] if r.get("daily_return") is not None], dtype=float)
    n_sessions = len(daily_rows)
    total_ret = float(navs[-1] / navs[0] - 1.0)
    ann = float((1.0 + total_ret) ** (252.0 / max(1, n_sessions - 1)) - 1.0) if n_sessions > 1 and (1.0 + total_ret) > 0 else None
    std_r = float(rets.std(ddof=1)) if len(rets) > 1 else None
    sharpe = float((rets.mean() / std_r) * np.sqrt(252.0)) if (std_r is not None and std_r > 0) else None
    max_dd = float(min(float(r["drawdown"]) for r in daily_rows))
    avg_to = float(np.mean([float(r["turnover"]) for r in daily_rows if r.get("turnover") is not None]))
    total_fees = float(sum(float(r["fees"]) for r in daily_rows))
    return [{
        "period": "full",
        "start": str(daily_rows[0]["date"]),
        "end": str(daily_rows[-1]["date"]),
        "sessions": n_sessions,
        "total_return": total_ret,
        "annualized": ann,
        "sharpe": sharpe,
        "max_drawdown": max_dd,
        "average_turnover": avg_to,
        "fees": total_fees,
        "benchmark_return": None,
        "excess_return": None,
        "relative_return": None,
        "ir": None,
    }]


def run_strategy_from_frozen_rules(
    *,
    downstream_rules: dict[str, Any] | None = None,
    rolling_windows: list[dict[str, Any]] | None = None,
    factor_df: pd.DataFrame,
    market_df: pd.DataFrame,
    calendar_dates: list[str] | None,
    universes_map: dict[str, Any] | None,
    start: str,
    end: str,
    pool_name: str,
    top: int,
    frequency: str = "weekly",
    delay: int = 1,
    ties: str = "cash",
    capital: float = 1_000_000.0,
    buy_bps: float = 5.0,
    sell_bps: float = 18.0,
    minimum: int = 20,
    scoring_mode: str = "exact_selection_recipe",
    custom_codes: list[str] | None = None,
    out_parent: Path,
    run_id: str,
    data_provenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute end-to-end frozen selection -> synthesis (if >=2) -> screening -> backtest_engine ledger."""
    if downstream_rules is None and not rolling_windows:
        raise BridgeContractError("必须提供 downstream_rules（固定模式）或 rolling_windows（滚动模式）")

    cal_objs, market_map = _build_backtest_market_and_calendar(market_df, calendar_dates)
    universe_str_map = _build_universe_by_date(market_df, pool_name, universes_map, custom_codes=custom_codes)
    universe_date_map = {_iso_to_date(d): cs for d, cs in universe_str_map.items()}

    # Determine backtest signal dates via backtest_engine.schedule (respecting exact calendar & delay!)
    start_d, end_d = _iso_to_date(start), _iso_to_date(end)
    days_list, sig_map = backtest_engine.schedule(cal_objs, start_d, end_d, frequency, delay, 1)
    signal_date_strs = sorted(str(d) for d in sig_map.keys())

    factors_by_date: dict[date, dict[str, dict[str, float]]] = {}
    reconciliation_all: list[dict[str, Any]] = []
    coverage_all: list[dict[str, Any]] = []
    verified_specs: list[dict[str, Any]] = []
    warnings: list[str] = [
        "本策略回测通过 historical_observation 代理成交（listed==1 且 adj_close>0），未核验停牌、涨跌停与退市结算，不代表实盘可执行成交。"
    ]
    routing_mode = ""
    score_factor_id = COMPOSITE_FACTOR_ID
    score_direction = "descending"

    if rolling_windows:
        routing_mode = "rolling_multi_window"
        # Validate non-overlapping effective ranges BEFORE executing any window (never silently overwrite!)
        parsed_ranges: list[tuple[int, str, str]] = []
        for idx_w, win in enumerate(rolling_windows, 1):
            eff_s, eff_e = str(win["effective_start"]), str(win["effective_end"])
            if eff_s > eff_e:
                raise BridgeContractError(f"滚动窗口 #{idx_w} 生效区间无效：effective_start ({eff_s}) 晚于 effective_end ({eff_e})")
            for prev_idx, prev_s, prev_e in parsed_ranges:
                if eff_s <= prev_e and prev_s <= eff_e:
                    ov_s, ov_e = max(eff_s, prev_s), min(eff_e, prev_e)
                    raise BridgeContractError(
                        f"滚动窗口重叠冲突：窗口 #{prev_idx} [{prev_s}..{prev_e}] 与窗口 #{idx_w} [{eff_s}..{eff_e}] "
                        f"在 [{ov_s}..{ov_e}] 重叠，禁止静默覆盖"
                    )
            parsed_ranges.append((idx_w, eff_s, eff_e))

        for idx_w, win in enumerate(rolling_windows, 1):
            eff_s, eff_e = str(win["effective_start"]), str(win["effective_end"])
            w_rules = win["downstream_rules"]
            spec = verify_frozen_spec_integrity(w_rules.get("frozen_spec") or w_rules)
            if eff_s <= spec["selection_as_of"]:
                raise BridgeContractError(
                    f"滚动窗口 #{idx_w} 物理隔离违规：effective_start ({eff_s}) 必须严格晚于 selection_as_of ({spec['selection_as_of']})"
                )
            verified_specs.append({
                "window_index": idx_w,
                "effective_start": eff_s,
                "effective_end": eff_e,
                "selection_as_of": spec["selection_as_of"],
                "spec_sha256": spec["spec_sha256"],
                "data_version_digest": spec.get("data_version_digest"),
                "selected_factors": list(spec["selected_factors"]),
            })
            win_sigs = [d for d in signal_date_strs if eff_s <= d <= eff_e]
            if not win_sigs:
                continue
            if len(spec["selected_factors"]) == 1:
                fname = spec["selected_factors"][0]
                sign = int(spec["directions"][fname])
                sub = factor_df[(factor_df["factor"] == fname) & (factor_df["date"].astype(str).isin(win_sigs))]
                by_dt = {str(dt_str): grp for dt_str, grp in sub.groupby(sub["date"].astype(str))}
                for dt_str in win_sigs:
                    d_obj = _iso_to_date(dt_str)
                    if d_obj in factors_by_date:
                        raise BridgeContractError(f"滚动窗口信号日 {dt_str} 重复分配，禁止静默覆盖")
                    grp = by_dt.get(dt_str)
                    day_scores = (
                        {
                            str(r.stock_code).upper(): float(r.value) * float(sign)
                            for r in grp.itertuples(index=False)
                            if np.isfinite(r.value)
                        }
                        if grp is not None and not grp.empty
                        else {}
                    )
                    factors_by_date[d_obj] = {COMPOSITE_FACTOR_ID: day_scores}
                    pool_codes_d = set(universe_str_map.get(dt_str, []))
                    valid_n = len(pool_codes_d & set(day_scores))
                    coverage_all.append({
                        "date": dt_str,
                        "n_pool": len(pool_codes_d),
                        "n_recipe_valid": valid_n,
                        "n_common_all_factors": valid_n,
                        "n_dropped_missing": len(pool_codes_d) - valid_n,
                        "status": "ok" if valid_n >= minimum else "insufficient_stocks",
                    })
            else:
                syn = synthesize_from_frozen_rules(
                    w_rules, factor_df, dates=win_sigs, universe_by_date=universe_str_map,
                    scoring_mode=scoring_mode, min_stocks=minimum,
                )
                warnings.extend(syn["warnings"])
                reconciliation_all.extend(syn["reconciliation"])
                coverage_all.extend(syn["coverage_log"])
                for dt_str, sc_map in syn["scores_by_date"].items():
                    d_obj = _iso_to_date(dt_str)
                    if d_obj in factors_by_date:
                        raise BridgeContractError(f"滚动窗口信号日 {dt_str} 重复分配，禁止静默覆盖")
                    factors_by_date[d_obj] = {COMPOSITE_FACTOR_ID: sc_map}
    else:
        assert downstream_rules is not None
        spec = verify_frozen_spec_integrity(downstream_rules.get("frozen_spec") or downstream_rules)
        if start <= spec["selection_as_of"]:
            raise BridgeContractError(
                f"物理隔离违规：回测起始日 start ({start}) 必须严格晚于冻结截止日 selection_as_of ({spec['selection_as_of']})"
            )
        verified_specs.append({
            "effective_start": start,
            "effective_end": end,
            "selection_as_of": spec["selection_as_of"],
            "spec_sha256": spec["spec_sha256"],
            "data_version_digest": spec.get("data_version_digest"),
            "selected_factors": list(spec["selected_factors"]),
        })
        syn = synthesize_from_frozen_rules(
            downstream_rules, factor_df, dates=signal_date_strs, universe_by_date=universe_str_map,
            scoring_mode=scoring_mode, min_stocks=minimum,
        )
        routing_mode = syn["mode"]
        warnings.extend(syn["warnings"])
        reconciliation_all.extend(syn["reconciliation"])
        coverage_all.extend(syn["coverage_log"])
        if routing_mode == "single_factor_direct_screen":
            score_factor_id = syn["single_factor"]
            score_direction = syn["single_direction"]
            sub = factor_df[(factor_df["factor"] == score_factor_id) & (factor_df["date"].astype(str).isin(signal_date_strs))]
            for dt_str, grp in sub.groupby(sub["date"].astype(str)):
                day_scores = {
                    str(r.stock_code).upper(): float(r.value)
                    for r in grp.itertuples(index=False)
                    if np.isfinite(r.value)
                }
                factors_by_date[_iso_to_date(dt_str)] = {score_factor_id: day_scores}
                pool_n = len(universe_str_map.get(dt_str, []))
                valid_n = len(set(universe_str_map.get(dt_str, [])) & set(day_scores))
                coverage_all.append({
                    "date": dt_str, "n_pool": pool_n, "n_recipe_valid": valid_n,
                    "n_common_all_factors": valid_n, "n_dropped_missing": pool_n - valid_n,
                    "status": "ok" if valid_n >= minimum else "insufficient_stocks",
                })
        else:
            for dt_str, sc_map in syn["scores_by_date"].items():
                factors_by_date[_iso_to_date(dt_str)] = {COMPOSITE_FACTOR_ID: sc_map}

    # Build strict screen-v2 rule & backtest-v2 config
    if pool_name.lower() == "custom":
        pool_rule: dict[str, Any] = {"type": "custom", "codes": sorted(set(custom_codes or [])), "allow_upload": False}
    elif pool_name.lower() == "all_a":
        pool_rule = {"type": "authorized"}
    else:
        pool_rule = {"type": "index", "name": pool_name.upper()}

    rule = {
        "date": start,
        "pool": pool_rule,
        "industry": "off",
        "minimum": int(minimum),
        "top": int(top),
        "score": [{"id": score_factor_id, "direction": score_direction, "weight": "1"}],
    }
    bt_config = {
        "start": start,
        "end": end,
        "frequency": frequency,
        "delay": int(delay),
        "price": "close",
        "ties": ties,
        "capital": float(capital),
        "buy_bps": float(buy_bps),
        "sell_bps": float(sell_bps),
    }

    ledger = backtest_engine.run(rule, bt_config, cal_objs, market_map, factors_by_date, universe_date_map)
    ledger["performance"] = _compute_performance_summary(ledger["daily"])

    out_parent.mkdir(parents=True, exist_ok=True)
    target_dir = out_parent / run_id
    manifest = {
        "origin": "historical_observation",
        "schema": "stage3-selection-bridge-1.0",
        "verified_specs": verified_specs,
        "data_provenance": data_provenance or {},
        "limitations": warnings,
    }
    manifest_digest = _sha256_bytes(json.dumps(manifest, sort_keys=True, ensure_ascii=False).encode("utf-8"))

    with tempfile.TemporaryDirectory(prefix=".stage3-bt-", dir=out_parent) as tmp:
        staging = Path(tmp) / "bundle"
        staging.mkdir()
        backtest_report.publish(staging, ledger, rule, bt_config, manifest, manifest_digest)

        # Write reconciliation & coverage CSVs + bridge_metadata.json
        for csv_name, rows in (
            ("synthesis_reconciliation.csv", reconciliation_all),
            ("signal_coverage.csv", coverage_all),
        ):
            p = staging / csv_name
            if not rows:
                p.write_text("", encoding="utf-8-sig")
            else:
                cols = list(rows[0].keys())
                with p.open("w", newline="", encoding="utf-8-sig") as fh:
                    w = csv.DictWriter(fh, fieldnames=cols)
                    w.writeheader()
                    for r in rows:
                        w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in cols})

        artifacts = {f.name: _sha256_bytes(f.read_bytes()) for f in sorted(staging.iterdir()) if f.is_file()}
        bridge_meta = {
            "schema_version": "stage3-bridge-1.0",
            "routing_mode": routing_mode,
            "scoring_mode": scoring_mode,
            "score_factor_id": score_factor_id,
            "score_direction": score_direction,
            "effective_range": [start, end],
            "verified_specs": verified_specs,
            "backtest_config": bt_config,
            "performance": ledger["performance"][0] if ledger["performance"] else None,
            "signals_count": len(ledger["signals"]),
            "trades_count": len(ledger["trades"]),
            "reconciliation_rows": len(reconciliation_all),
            "coverage_summary": coverage_all,
            "warnings": warnings,
            "artifacts": artifacts,
        }
        (staging / "bridge_metadata.json").write_text(
            json.dumps(bridge_meta, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        if target_dir.exists():
            raise FileExistsError(f"输出目录已存在: {target_dir}")
        staging.rename(target_dir)

    perf = ledger["performance"][0] if ledger["performance"] else {}
    return {
        "status": "success",
        "output_dir": str(target_dir),
        "routing_mode": routing_mode,
        "verified_specs": verified_specs,
        "effective_range": [start, end],
        "signals_count": len(ledger["signals"]),
        "trades_count": len(ledger["trades"]),
        "final_nav": float(ledger["daily"][-1]["nav"]) if ledger["daily"] else None,
        "total_return": perf.get("total_return"),
        "max_drawdown": perf.get("max_drawdown"),
        "total_fees": perf.get("fees"),
        "reconciliation_rows": len(reconciliation_all),
        "coverage_dates": len(coverage_all),
        "warnings": warnings,
    }
