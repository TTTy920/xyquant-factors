"""Read-only adapter for shared/factor_lab_engine (frozen API v1.0) & shared/factor_lab_data."""
from __future__ import annotations

import hashlib
import importlib
from pathlib import Path
import sys
from typing import Any

import numpy as np
import pandas as pd

from lab_schema import (
    LabCLIConfig,
    LabValidationError,
    PoolSpec,
    validate_logical_factor_frame,
    validate_logical_market_frame,
    validate_logical_pool_frame,
)

EXPECTED_DATA_INTERFACE = ("build_engine_inputs",)
EXPECTED_ENGINE_INTERFACE = ("FactorLabEngine", "LabConfig", "CostModel", "SnapshotMeta")

FREQ_PERIOD_MAP = {"daily": None, "weekly": "W-SUN", "monthly": "M", "quarterly": "Q-DEC"}
ANNUALIZATION_FACTORS = {"daily": 252.0, "weekly": 52.0, "monthly": 12.0, "quarterly": 4.0}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _import_shared(pkg_name: str) -> Any:
    """Import shared.<pkg_name> strictly from this plugin root (never adds repo root to sys.path)."""
    plugin_root = Path(__file__).resolve().parents[3]
    p_str = str(plugin_root)
    if p_str not in sys.path:
        sys.path.insert(0, p_str)
    return importlib.import_module(f"shared.{pkg_name}")


def discover_shared_backends() -> dict[str, Any]:
    """Probe plugins/xyquant/shared/factor_lab_engine and factor_lab_data read-only."""
    plugin_root = Path(__file__).resolve().parents[3]
    info: dict[str, Any] = {
        "engine_available": False,
        "engine_module": None,
        "engine_exports": [],
        "data_available": False,
        "data_module": None,
        "data_exports": [],
        "search_path": str(plugin_root / "shared"),
    }
    for key, pkg_name, expected in (
        ("engine", "factor_lab_engine", EXPECTED_ENGINE_INTERFACE),
        ("data", "factor_lab_data", EXPECTED_DATA_INTERFACE),
    ):
        try:
            mod = _import_shared(pkg_name)
            exports = [name for name in expected if hasattr(mod, name)]
            info[f"{key}_module"] = str(getattr(mod, "__file__", pkg_name))
            info[f"{key}_exports"] = exports
            info[f"{key}_available"] = all(name in exports for name in expected) if key == "engine" else bool(exports)
        except Exception as exc:
            info[f"{key}_error"] = f"{type(exc).__name__}: {exc}"
    return info


def _read_table(path: Path) -> pd.DataFrame:
    if not path.is_file():
        raise LabValidationError(f"输入文件不存在: {path}")
    suffix = path.suffix.lower()
    if suffix == ".parquet":
        return pd.read_parquet(path)
    if suffix == ".csv":
        return pd.read_csv(path, dtype={"date": str, "stock_code": str, "factor": str, "pool": str, "industry": str})
    raise LabValidationError(f"不支持的表文件格式 ({suffix})，请提供 .csv 或 .parquet")


def load_logical_tables(
    factor_path: Path,
    market_path: Path,
    pool_path: Path | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame | None, dict[str, Any]]:
    """Load and validate unified logical tables (date, stock_code, ...)."""
    factors_df = _read_table(factor_path)
    market_df = _read_table(market_path)
    pool_df = _read_table(pool_path) if pool_path is not None else None

    f_meta = validate_logical_factor_frame(factors_df)
    m_meta = validate_logical_market_frame(market_df)
    p_meta = validate_logical_pool_frame(pool_df)

    hashes = {
        "factor_file_sha256": _sha256_file(factor_path),
        "market_file_sha256": _sha256_file(market_path),
    }
    if pool_path is not None:
        hashes["pool_file_sha256"] = _sha256_file(pool_path)

    return factors_df, market_df, pool_df, {
        "factor_contract": f_meta,
        "market_contract": m_meta,
        "pool_contract": p_meta,
        "input_hashes": hashes,
    }


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if np.isfinite(f) else None


def _df_to_records(df: pd.DataFrame | None) -> list[dict[str, Any]]:
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return []
    out: list[dict[str, Any]] = []
    for row in df.to_dict(orient="records"):
        clean: dict[str, Any] = {}
        for k, v in row.items():
            if isinstance(v, (float, np.floating)):
                clean[k] = float(v) if np.isfinite(v) else None
            elif isinstance(v, (int, np.integer)):
                clean[k] = int(v)
            elif isinstance(v, (bool, np.bool_)):
                clean[k] = bool(v)
            elif pd.isna(v):
                clean[k] = None
            else:
                clean[k] = v
        out.append(clean)
    return out


def _apply_same_scope_factors(
    factors_df: pd.DataFrame,
    config: LabCLIConfig,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Restrict factor_df to common (date, stock_code) intersection across requested factors when same_scope=True."""
    sub = factors_df[factors_df["factor"].isin(config.factors)].copy()
    sub["value"] = pd.to_numeric(sub["value"], errors="coerce")
    valid = sub[np.isfinite(sub["value"])]
    raw_counts = valid.groupby("factor").size().to_dict()
    if not config.same_scope or len(config.factors) <= 1:
        return sub, {"same_scope_applied": False, "raw_factor_rows": {str(k): int(v) for k, v in raw_counts.items()}}

    pivot_counts = valid.groupby(["date", "stock_code"])["factor"].nunique()
    common_keys = pivot_counts[pivot_counts == len(config.factors)].index
    if len(common_keys) == 0:
        return sub.iloc[0:0].copy(), {
            "same_scope_applied": True,
            "raw_factor_rows": {str(k): int(v) for k, v in raw_counts.items()},
            "common_pair_count": 0,
        }
    key_df = pd.DataFrame(list(common_keys), columns=["date", "stock_code"])
    aligned = sub.merge(key_df, on=["date", "stock_code"], how="inner")
    return aligned, {
        "same_scope_applied": True,
        "raw_factor_rows": {str(k): int(v) for k, v in raw_counts.items()},
        "common_pair_count": int(len(common_keys)),
    }


def _extract_exposures_and_universes(
    config: LabCLIConfig,
    market_df: pd.DataFrame,
    pool_df: pd.DataFrame | None,
) -> tuple[pd.DataFrame | None, dict[str, Any], list[str]]:
    exp_cols = [c for c in ("industry", "float_cap") if c in market_df.columns]
    for bc in config.barra_columns:
        if bc in market_df.columns and bc not in exp_cols:
            exp_cols.append(bc)
    for col in market_df.columns:
        if str(col).lower().startswith("barra_") and col not in exp_cols:
            exp_cols.append(col)
    exposures_df = market_df[["date", "stock_code", *exp_cols]].copy() if exp_cols else None

    universes: dict[str, Any] = {}
    extra_warnings: list[str] = []
    for pool in config.pools:
        if pool.name == "all_a":
            continue
        if pool.name == "custom":
            universes["custom"] = list(pool.codes)
            continue
        if pool_df is None or pool_df.empty:
            extra_warnings.append(f"缺少股票池 {pool.name} 的历史成份表 (pool_path)，无法构建动态成份。")
            universes[pool.name] = pd.DataFrame(columns=["date", "stock_code", "in_universe"])
            continue
        sub = pool_df[pool_df["pool"].astype(str).str.lower() == pool.name][["date", "stock_code"]].copy()
        if sub.empty:
            extra_warnings.append(f"股票池 {pool.name} 在成份表中无记录。")
        sub["in_universe"] = 1
        universes[pool.name] = sub.drop_duplicates(subset=["date", "stock_code"])
    return exposures_df, universes, extra_warnings


POOL_CANONICAL_ALIASES: dict[str, str] = {
    "hs300": "csi300",
    "zz500": "csi500",
    "zz1000": "csi1000",
}


def build_inputs_via_data_layer(
    data_kwargs: dict[str, Any],
    *,
    data_module: Any | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Call shared.factor_lab_data.build_engine_inputs(...).to_engine_kwargs() without modifying data layer."""
    if data_module is None:
        data_module = _import_shared("factor_lab_data")
    builder = getattr(data_module, "build_engine_inputs", None)
    if not callable(builder):
        raise LabValidationError("shared.factor_lab_data 缺少公开函数 build_engine_inputs")

    kw = dict(data_kwargs)
    snap_files = kw.pop("index_snapshot_files", None)
    if snap_files and "index_snapshots" not in kw:
        ingest = getattr(data_module, "ingest_mcp_index_pages", None)
        if not callable(ingest):
            raise LabValidationError("shared.factor_lab_data 缺少 ingest_mcp_index_pages")
        import json
        series_list = []
        for item in snap_files:
            p = Path(item["path"])
            payload = json.loads(p.read_text(encoding="utf-8-sig"))
            series_list.append(
                ingest(
                    payload,
                    index_name_or_code=item["index_code"],
                    expected_version=item.get("expected_version"),
                )
            )
        kw["index_snapshots"] = tuple(series_list)
    if "scratch_dir" in kw and kw["scratch_dir"] is not None:
        kw["scratch_dir"] = Path(kw["scratch_dir"])

    bundle = builder(**kw)
    if not hasattr(bundle, "to_engine_kwargs") or not callable(bundle.to_engine_kwargs):
        raise LabValidationError("build_engine_inputs 返回对象缺少 to_engine_kwargs() 方法")
    engine_kwargs = dict(bundle.to_engine_kwargs())
    if "factor_df" not in engine_kwargs or "market_df" not in engine_kwargs:
        raise LabValidationError("to_engine_kwargs() 必须包含 factor_df 与 market_df")

    # Normalize universe names to lowercase + alias keys so CLI --pool csi500/zz500 matches seamlessly
    if isinstance(engine_kwargs.get("universes"), dict):
        norm_u: dict[str, Any] = {}
        for uk, uv in engine_kwargs["universes"].items():
            lk = str(uk).strip().lower()
            norm_u[lk] = uv
            for alias, target in POOL_CANONICAL_ALIASES.items():
                if lk == target and alias not in norm_u:
                    norm_u[alias] = uv
        engine_kwargs["universes"] = norm_u

    audit_obj = getattr(bundle, "audit", None)
    meta = {
        "data_layer_used": True,
        "engine_kwargs_keys": sorted(engine_kwargs.keys()),
        "factor_contract": validate_logical_factor_frame(engine_kwargs["factor_df"]),
        "market_contract": validate_logical_market_frame(engine_kwargs["market_df"]),
        "data_warnings": list(getattr(bundle, "warnings", ()) or ()),
        "audit_summary": audit_obj.to_dict() if hasattr(audit_obj, "to_dict") else None,
    }
    return engine_kwargs, meta


def _run_via_shared_engine(
    config: LabCLIConfig,
    factors_df: pd.DataFrame,
    market_df: pd.DataFrame,
    pool_df: pd.DataFrame | None,
    input_meta: dict[str, Any],
    backends: dict[str, Any],
    *,
    prebuilt_engine_kwargs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute via frozen shared.factor_lab_engine.FactorLabEngine & to_downstream_payload."""
    eng_mod = _import_shared("factor_lab_engine")
    FactorLabEngine = eng_mod.FactorLabEngine
    EngineLabConfig = eng_mod.LabConfig
    EngineCostModel = eng_mod.CostModel
    EngineSnapshotMeta = eng_mod.SnapshotMeta

    if prebuilt_engine_kwargs is not None:
        engine_kwargs = dict(prebuilt_engine_kwargs)
        aligned_factors, scope_info = _apply_same_scope_factors(engine_kwargs["factor_df"], config)
        engine_kwargs["factor_df"] = aligned_factors
        exposures_df = engine_kwargs.get("exposures_df")
        extra_warnings: list[str] = []
        all_dates = sorted(engine_kwargs["market_df"]["date"].astype(str).unique().tolist())
        data_snap = engine_kwargs.get("snapshot_meta")
        data_sv = getattr(data_snap, "snapshot_version", None) if data_snap is not None else None
        if config.snapshot_version is not None and data_sv is not None and config.snapshot_version != data_sv:
            raise LabValidationError(
                f"参数 snapshot_version ({config.snapshot_version}) 与数据层已校验 snapshot_version ({data_sv}) 冲突"
            )
        resolved_sv = config.snapshot_version or data_sv or "unknown"
        if data_snap is not None:
            snap_meta = EngineSnapshotMeta(
                as_of_date=config.as_of_date or getattr(data_snap, "as_of_date", None) or (all_dates[-1] if all_dates else None),
                snapshot_version=resolved_sv,
                calendar_through=config.calendar_through or getattr(data_snap, "calendar_through", None) or (all_dates[-1] if all_dates else None),
                price_through=config.price_through or getattr(data_snap, "price_through", None) or (all_dates[-1] if all_dates else None),
                data_origin=getattr(data_snap, "data_origin", None) or config.data_origin,
                notes=tuple(getattr(data_snap, "notes", ()) or ()),
            )
        else:
            snap_meta = EngineSnapshotMeta(
                as_of_date=config.as_of_date or (all_dates[-1] if all_dates else None),
                snapshot_version=resolved_sv,
                calendar_through=config.calendar_through or (all_dates[-1] if all_dates else None),
                price_through=config.price_through or (all_dates[-1] if all_dates else None),
                data_origin=config.data_origin,
            )
        engine_kwargs["snapshot_meta"] = snap_meta
        engine = FactorLabEngine(**engine_kwargs)
    else:
        aligned_factors, scope_info = _apply_same_scope_factors(factors_df, config)
        exposures_df, universes, extra_warnings = _extract_exposures_and_universes(config, market_df, pool_df)
        all_dates = sorted(market_df["date"].astype(str).unique().tolist())
        resolved_sv = config.snapshot_version or "unknown"
        snap_meta = EngineSnapshotMeta(
            as_of_date=config.as_of_date or (all_dates[-1] if all_dates else None),
            snapshot_version=resolved_sv,
            calendar_through=config.calendar_through or (all_dates[-1] if all_dates else None),
            price_through=config.price_through or (all_dates[-1] if all_dates else None),
            data_origin=config.data_origin,
        )
        engine = FactorLabEngine(
            aligned_factors,
            market_df[["date", "stock_code", "adj_close", "listed"]].copy(),
            exposures_df=exposures_df,
            universes=universes or None,
            snapshot_meta=snap_meta,
        )

    cost_model = EngineCostModel(
        buy_fee=config.cost.buy_fee,
        sell_fee=config.cost.sell_fee,
        stamp_duty=config.cost.stamp_duty,
        slippage_bps=config.cost.slippage_bps,
        short_borrow_annual=config.cost.short_borrow_annual,
        note=config.cost.note,
    )

    primary_horizon = config.horizons[0]
    primary_q = config.quantiles[0]
    comparison_rows: list[dict[str, Any]] = []
    all_periods_rows: list[dict[str, Any]] = []
    all_group_nav_rows: list[dict[str, Any]] = []
    all_decay_rows: list[dict[str, Any]] = []
    all_yearly_rows: list[dict[str, Any]] = []
    all_turnover_rows: list[dict[str, Any]] = []
    all_diagnostics_rows: list[dict[str, Any]] = []
    all_valuation_breaks: list[dict[str, Any]] = []
    all_unpriceable_events: list[dict[str, Any]] = []
    all_rebalance_log: list[dict[str, Any]] = []
    runs: list[dict[str, Any]] = []
    downstream_payloads: dict[str, Any] = {}
    warnings: list[str] = list(extra_warnings)
    benchmark_info: dict[str, Any] = {}
    obs_date_range = None
    return_end_range = None

    for fname in config.factors:
        exp_cols_present = set(exposures_df.columns) if exposures_df is not None else set()
        has_ind = "industry" in exp_cols_present
        has_cap = "float_cap" in exp_cols_present
        has_barra = bool(config.barra_columns and all(c in exp_cols_present for c in config.barra_columns)) or any(
            str(c).lower().startswith("barra_") for c in exp_cols_present
        )

        available_modes: list[str] = []
        unavailable_modes: list[tuple[str, str]] = []
        for mode in config.neutralization_modes:
            missing_req = []
            if mode in ("industry", "industry_cap", "industry_barra") and not has_ind:
                missing_req.append("industry")
            if mode in ("market_cap", "industry_cap") and not has_cap:
                missing_req.append("float_cap")
            if mode in ("barra", "industry_barra") and not has_barra:
                missing_req.append("barra")
            if missing_req:
                unavailable_modes.append((mode, "missing_" + "_".join(missing_req)))
            else:
                available_modes.append(mode)

        for mode, reason in unavailable_modes:
            warnings.append(f"因子 {fname} 的中性化模式 {mode} 不可用（缺少暴露列: {reason}），已如实留空。")
            for pool in config.pools:
                run_key = f"{fname}|{pool.name}|{mode}"
                empty_sum = {
                    "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                    "status": "no_result", "valid_periods": 0, "invalid_periods": 0, "incomplete_periods": 0,
                    "mean_rank_ic": None, "std_rank_ic": None, "icir": None, "nw_tstat": None, "nw_pvalue": None,
                    "positive_fraction": None, "monotonicity": None,
                    "top_cum_return_gross": None, "top_cum_return_net": None,
                    "ls_cum_return_gross": None, "ls_cum_return_net": None,
                    "avg_top_two_way_turnover": None, "mean_valid_stocks": None, "min_valid_stocks": None,
                }
                comparison_rows.append(empty_sum)
                runs.append({
                    "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                    "summary": empty_sum, "periods": [], "group_nav": [], "ic_decay": [],
                    "yearly": [], "turnover_cost": [], "diagnostics": [],
                })

        if not available_modes:
            continue

        eng_cfg = EngineLabConfig(
            start=config.start,
            end=config.end,
            obs_freq=config.obs_freq,
            horizons=config.horizons,
            rebalance_freq=config.rebalance_freq,
            rebalance_every_n=config.rebalance_every_n,
            closed_natural_periods=config.closed_natural_periods,
            execution_mode=config.execution_mode,
            neutralization_modes=tuple(available_modes),
            barra_columns=config.barra_columns,
            quantiles=config.quantiles,
            direction=config.direction.get(fname, 1),
            min_stocks=config.min_stocks,
            rolling_window=config.rolling_window,
            recent_window=config.recent_window,
            autocorr_lags=config.autocorr_lags,
            cost_model=cost_model,
            universes=tuple(p.name for p in config.pools),
            benchmark_name=config.benchmark_name,
            include_legacy_rankic=config.include_legacy_rankic,
        )
        res = engine.evaluate_factor(fname, eng_cfg)
        meta = res.metadata or {}
        if meta.get("benchmark_info") and not benchmark_info:
            benchmark_info = meta["benchmark_info"]
        if meta.get("obs_date_range") and obs_date_range is None:
            obs_date_range = list(meta["obs_date_range"])
        if meta.get("return_end_range") and return_end_range is None:
            return_end_range = list(meta["return_end_range"])
        for w in meta.get("warnings", []):
            if w not in warnings:
                warnings.append(str(w))

        for pool in config.pools:
            for mode in available_modes:
                run_key = f"{fname}|{pool.name}|{mode}"
                payload = res.to_downstream_payload(universe=pool.name, mode=mode, horizon=primary_horizon)
                q_sum_all = payload.get("quantile_summary") or {}
                q_sum = q_sum_all.get(primary_q) or {}
                if isinstance(q_sum.get("benchmark_info"), dict) and not benchmark_info:
                    benchmark_info = q_sum["benchmark_info"]

                # JSON-safe downstream payload snapshot
                q_sum_safe = {}
                for qk, qv in q_sum_all.items():
                    if isinstance(qv, dict):
                        q_sum_safe[str(qk)] = {
                            sk: (_df_to_records(sv) if isinstance(sv, pd.DataFrame) else sv)
                            for sk, sv in qv.items()
                        }
                downstream_payloads[run_key] = {
                    "factor_name": payload["factor_name"],
                    "universe": payload["universe"],
                    "neutralization_mode": payload["neutralization_mode"],
                    "horizon": payload["horizon"],
                    "ic_summary": payload["ic_summary"],
                    "recent_stability": payload.get("recent_stability"),
                    "quantile_summary": q_sum_safe,
                    "metadata": payload.get("metadata"),
                }

                # Period IC & Diagnostics
                p_records = _df_to_records(payload.get("period_ic"))
                valid_ics: list[float] = []
                period_rows: list[dict[str, Any]] = []
                diag_rows: list[dict[str, Any]] = []
                for pr in p_records:
                    ric = _safe_float(pr.get("rank_ic"))
                    rolling_ic = None
                    if pr.get("status") == "valid" and ric is not None:
                        valid_ics.append(ric)
                        if len(valid_ics) >= config.rolling_window:
                            rolling_ic = float(np.mean(valid_ics[-config.rolling_window:]))
                    period_rows.append({
                        "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                        "signal_date": pr.get("signal_date"), "entry_date": pr.get("entry_date"),
                        "return_end_date": pr.get("return_end_date"), "horizon": pr.get("horizon", primary_horizon),
                        "status": pr.get("status"), "reason": pr.get("reason") or "",
                        "is_mature": pr.get("is_mature"),
                        "n_pool": pr.get("n_pool", 0), "n_valid": pr.get("n_valid", 0),
                        "coverage": _safe_float(pr.get("coverage")),
                        "rank_ic": ric, "pearson_ic": _safe_float(pr.get("pearson_ic")),
                        "rolling_ic": rolling_ic,
                    })
                    diag_rows.append({
                        "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                        "signal_date": pr.get("signal_date"), "entry_date": pr.get("entry_date"),
                        "return_end_date": pr.get("return_end_date"),
                        "status": pr.get("status"), "n_pool": pr.get("n_pool", 0),
                        "n_valid": pr.get("n_valid", 0),
                        "n_missing_factor": pr.get("n_missing_factor", 0),
                        "n_missing_price": pr.get("n_missing_price", 0),
                        "unknown_universe": pr.get("unknown_universe", 0),
                        "coverage": _safe_float(pr.get("coverage")),
                        "reason": pr.get("reason") or "",
                    })

                # IC Decay
                decay_rows = [
                    {"run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode, **r}
                    for r in _df_to_records(payload.get("ic_decay"))
                ]

                # Yearly stability
                yearly_rows = [
                    {"run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode, **r}
                    for r in _df_to_records(payload.get("yearly_stability"))
                ]

                # Group NAV & Turnover from portfolio_daily_returns (strict breakpoint propagation; NEVER fillna or compound past break)
                daily_map = payload.get("portfolio_daily_returns") or {}
                q_daily_df = daily_map.get(primary_q)
                group_nav_rows: list[dict[str, Any]] = []
                turnover_rows: list[dict[str, Any]] = []
                run_breaks: list[dict[str, Any]] = []

                port_sum = q_sum.get("portfolio_summary") or {}
                leg_status_raw = q_sum.get("leg_status") or {}
                p_status_map = payload.get("portfolio_status") or {}
                portfolio_status = (
                    p_status_map.get(primary_q)
                    or q_sum.get("status")
                    or "complete"
                )
                unpriceable_map = payload.get("unpriceable_events")
                unpriceable_df = (
                    unpriceable_map.get(primary_q)
                    if isinstance(unpriceable_map, dict)
                    else q_sum.get("unpriceable_events")
                )
                unpriceable_rows = [
                    {"run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode, **ev}
                    for ev in _df_to_records(unpriceable_df)
                ]
                rebal_map = payload.get("rebalance_log")
                rebal_df = (
                    rebal_map.get(primary_q)
                    if isinstance(rebal_map, dict)
                    else q_sum.get("rebalance_log")
                )
                rebal_rows = [
                    {"run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode, **rb}
                    for rb in _df_to_records(rebal_df)
                ]
                engine_breaks = (
                    port_sum.get("valuation_breaks")
                    or q_sum.get("valuation_breaks")
                    or []
                )

                leg_broken: dict[str, bool] = {"ls_gross": False, "ls_net": False}
                leg_first_valid: dict[str, str | None] = {"ls_gross": None, "ls_net": None}
                leg_last_valid: dict[str, str | None] = {"ls_gross": None, "ls_net": None}
                leg_break_date: dict[str, str | None] = {"ls_gross": None, "ls_net": None}
                for g in range(1, primary_q + 1):
                    for kind in ("gross", "net"):
                        lk = f"Q{g}_{kind}"
                        leg_broken[lk] = False
                        leg_first_valid[lk] = None
                        leg_last_valid[lk] = None
                        leg_break_date[lk] = None

                if isinstance(q_daily_df, pd.DataFrame) and not q_daily_df.empty:
                    daily_recs = _df_to_records(q_daily_df)
                    nav_g: dict[int, float | None] = {g: 1.0 for g in range(1, primary_q + 1)}
                    nav_n: dict[int, float | None] = {g: 1.0 for g in range(1, primary_q + 1)}
                    ls_g_nav: float | None = 1.0
                    ls_n_nav: float | None = 1.0
                    for dr in daily_recs:
                        d_str = dr.get("date")
                        ls_g_ret = _safe_float(dr.get("long_short_gross"))
                        ls_n_ret = _safe_float(dr.get("long_short_net"))

                        if ls_g_ret is None or leg_broken["ls_gross"]:
                            if not leg_broken["ls_gross"]:
                                leg_broken["ls_gross"] = True
                                leg_break_date["ls_gross"] = d_str
                            ls_g_nav = None
                            ls_g_ret_out = None
                        else:
                            assert ls_g_nav is not None
                            ls_g_nav *= (1.0 + ls_g_ret)
                            ls_g_ret_out = ls_g_ret
                            if leg_first_valid["ls_gross"] is None:
                                leg_first_valid["ls_gross"] = d_str
                            leg_last_valid["ls_gross"] = d_str

                        if ls_n_ret is None or leg_broken["ls_net"]:
                            if not leg_broken["ls_net"]:
                                leg_broken["ls_net"] = True
                                leg_break_date["ls_net"] = d_str
                            ls_n_nav = None
                            ls_n_ret_out = None
                        else:
                            assert ls_n_nav is not None
                            ls_n_nav *= (1.0 + ls_n_ret)
                            ls_n_ret_out = ls_n_ret
                            if leg_first_valid["ls_net"] is None:
                                leg_first_valid["ls_net"] = d_str
                            leg_last_valid["ls_net"] = d_str

                        nrow: dict[str, Any] = {
                            "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                            "date": d_str,
                            "ls_return_gross": ls_g_ret_out, "ls_return_net": ls_n_ret_out,
                            "ls_nav_gross": ls_g_nav, "ls_nav_net": ls_n_nav,
                        }
                        for g in range(1, primary_q + 1):
                            gk, nk = f"Q{g}_gross", f"Q{g}_net"
                            rg = _safe_float(dr.get(f"group_{g}_gross", dr.get(f"group_{g}")))
                            rn = _safe_float(dr.get(f"group_{g}_net"))
                            if rg is None or leg_broken[gk]:
                                if not leg_broken[gk]:
                                    leg_broken[gk] = True
                                    leg_break_date[gk] = d_str
                                nav_g[g] = None
                            else:
                                assert nav_g[g] is not None
                                nav_g[g] = nav_g[g] * (1.0 + rg)
                                if leg_first_valid[gk] is None:
                                    leg_first_valid[gk] = d_str
                                leg_last_valid[gk] = d_str

                            if rn is None or leg_broken[nk]:
                                if not leg_broken[nk]:
                                    leg_broken[nk] = True
                                    leg_break_date[nk] = d_str
                                nav_n[g] = None
                            else:
                                assert nav_n[g] is not None
                                nav_n[g] = nav_n[g] * (1.0 + rn)
                                if leg_first_valid[nk] is None:
                                    leg_first_valid[nk] = d_str
                                leg_last_valid[nk] = d_str

                            nrow[f"Q{g}_nav_gross"] = nav_g[g]
                            nrow[f"Q{g}_nav_net"] = nav_n[g]
                        group_nav_rows.append(nrow)

                        l_to = _safe_float(dr.get("long_turnover"))
                        s_to = _safe_float(dr.get("short_turnover"))
                        is_rebal = bool(dr.get("is_rebalance"))
                        if is_rebal or (l_to is not None and l_to > 0) or (s_to is not None and s_to > 0) or len(turnover_rows) == 0:
                            l_g = _safe_float(dr.get("long_gross"))
                            l_n = _safe_float(dr.get("long_net"))
                            l_drag = (l_g - l_n) if (l_g is not None and l_n is not None) else None
                            ls_drag = (ls_g_ret_out - ls_n_ret_out) if (ls_g_ret_out is not None and ls_n_ret_out is not None) else None
                            turnover_rows.append({
                                "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                                "date": d_str,
                                "long_turnover": l_to, "short_turnover": s_to,
                                "long_fee_drag": l_drag, "ls_fee_drag": ls_drag,
                                "long_return_gross": l_g, "long_return_net": l_n,
                                "ls_return_gross": ls_g_ret_out, "ls_return_net": ls_n_ret_out,
                            })

                # Consolidate valuation break disclosures from engine leg_status, unpriceable_events, and daily breaks
                engine_break_by_leg: dict[str, dict[str, Any]] = {}
                if isinstance(leg_status_raw, dict):
                    first_sim_date = group_nav_rows[0]["date"] if group_nav_rows else None
                    for leg_k, linfo in leg_status_raw.items():
                        if isinstance(linfo, dict) and linfo.get("status") not in (None, "complete", "ok"):
                            pre_h = linfo.get("pre_halt_history") or (port_sum.get(leg_k) or {}).get("pre_halt_history")
                            v_range = None
                            if isinstance(pre_h, dict) and pre_h.get("start") and pre_h.get("end"):
                                v_range = [pre_h["start"], pre_h["end"]]
                            elif linfo.get("valid_through"):
                                v_range = [first_sim_date or linfo["valid_through"], linfo["valid_through"]]
                            elif linfo.get("valid_start") and linfo.get("valid_end"):
                                v_range = [linfo["valid_start"], linfo["valid_end"]]
                            engine_break_by_leg[str(leg_k)] = {
                                "break_date": linfo.get("halt_date") or linfo.get("break_date"),
                                "valid_range": v_range,
                                "valid_days": linfo.get("valid_days"),
                                "halt_codes": linfo.get("halt_codes") or [],
                                "reason": linfo.get("halt_reason") or linfo.get("reason") or "持仓无法估值中断",
                                "pre_halt_history": pre_h,
                            }
                if isinstance(engine_breaks, dict):
                    for leg_k, binfo in engine_breaks.items():
                        if isinstance(binfo, dict) and str(leg_k) not in engine_break_by_leg:
                            engine_break_by_leg[str(leg_k)] = binfo
                elif isinstance(engine_breaks, list):
                    for binfo in engine_breaks:
                        if isinstance(binfo, dict) and binfo.get("leg") and str(binfo["leg"]) not in engine_break_by_leg:
                            engine_break_by_leg[str(binfo["leg"])] = binfo

                for lk, is_br in leg_broken.items():
                    if is_br:
                        eb = engine_break_by_leg.get(lk) or {}
                        b_date = eb.get("break_date") or leg_break_date[lk]
                        v_range = eb.get("valid_range") or (
                            [leg_first_valid[lk], leg_last_valid[lk]]
                            if leg_first_valid[lk] and leg_last_valid[lk]
                            else None
                        )
                        reason = eb.get("reason") or "持仓退市无结算、在市状态未知或缺价无法估值，断点后保持空且全期指标不可用"
                        run_breaks.append({
                            "run_key": run_key,
                            "leg": lk,
                            "status": "incomplete_unpriceable",
                            "break_date": b_date,
                            "valid_range": v_range,
                            "reason": str(reason),
                            "pre_halt_history": eb.get("pre_halt_history"),
                        })
                for leg_k, eb in engine_break_by_leg.items():
                    if not any(b["leg"] == leg_k for b in run_breaks):
                        run_breaks.append({
                            "run_key": run_key,
                            "leg": leg_k,
                            "status": "incomplete_unpriceable",
                            "break_date": eb.get("break_date"),
                            "valid_range": eb.get("valid_range"),
                            "reason": str(eb.get("reason") or "持仓估值中断，断点后保持空且全期指标不可用"),
                            "pre_halt_history": eb.get("pre_halt_history"),
                        })
                if run_breaks:
                    if portfolio_status == "complete":
                        portfolio_status = "incomplete_unpriceable"
                    for br in run_breaks:
                        vr = " 至 ".join(br["valid_range"]) if br.get("valid_range") else "无有效区间"
                        w_msg = (
                            f"{run_key} [{br['leg']}] 组合不完整 ({portfolio_status})：断点日期 {br.get('break_date') or '未知'}，"
                            f"有效区间 {vr}，原因：{br['reason']}；全期指标不可用且不参与全期排名（已保留其他有效结果）。"
                        )
                        if w_msg not in warnings:
                            warnings.append(w_msg)

                ic_sum = payload.get("ic_summary") or {}
                mono_info = q_sum.get("monotonicity")
                any_group_broken = any(leg_broken[f"Q{g}_gross"] for g in range(1, primary_q + 1)) or portfolio_status == "incomplete_unpriceable"
                top_gross_broken = leg_broken[f"Q{primary_q}_gross"]
                top_net_broken = leg_broken[f"Q{primary_q}_net"]
                ls_gross_broken = leg_broken["ls_gross"]
                ls_net_broken = leg_broken["ls_net"]

                mono_val = None if any_group_broken else _safe_float(mono_info.get("gross_spearman") if isinstance(mono_info, dict) else mono_info)
                avg_to = None
                gs_df = q_sum.get("group_summary")
                if not top_gross_broken and isinstance(gs_df, pd.DataFrame) and not gs_df.empty and "mean_rebalance_two_way_turnover" in gs_df.columns:
                    top_rows = gs_df[gs_df["group"] == primary_q] if "group" in gs_df.columns else gs_df.tail(1)
                    if not top_rows.empty:
                        avg_to = _safe_float(top_rows["mean_rebalance_two_way_turnover"].iloc[0])

                n_val = int(ic_sum.get("valid_periods", 0) or 0)
                n_inv = int(ic_sum.get("invalid_periods", 0) or 0)
                n_inc = int(ic_sum.get("immature_periods", ic_sum.get("incomplete_periods", 0)) or 0)
                has_portfolio_break = bool(run_breaks) or portfolio_status == "incomplete_unpriceable"
                run_status = (
                    "no_result" if n_val == 0
                    else ("partial_success" if (n_inv > 0 or n_inc > 0 or has_portfolio_break) else "success")
                )
                rank_eligible = (not has_portfolio_break) and (run_status != "no_result")

                summary_row = {
                    "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                    "status": run_status,
                    "portfolio_status": portfolio_status,
                    "portfolio_complete": not has_portfolio_break,
                    "full_period_rank_eligible": rank_eligible,
                    "full_period_rank": None,
                    "valid_periods": n_val, "invalid_periods": n_inv, "incomplete_periods": n_inc,
                    "mean_rank_ic": _safe_float(ic_sum.get("mean_rank_ic")),
                    "std_rank_ic": _safe_float(ic_sum.get("std_rank_ic")),
                    "icir": _safe_float(ic_sum.get("rank_icir", ic_sum.get("icir"))),
                    "nw_tstat": _safe_float(ic_sum.get("nw_tstat")),
                    "nw_pvalue": _safe_float(ic_sum.get("nw_pvalue")),
                    "positive_fraction": _safe_float(ic_sum.get("rank_positive_ratio", ic_sum.get("positive_fraction"))),
                    "monotonicity": mono_val,
                    "top_cum_return_gross": None if top_gross_broken else _safe_float((port_sum.get("long_gross") or {}).get("total_return")),
                    "top_cum_return_net": None if top_net_broken else _safe_float((port_sum.get("long_net") or {}).get("total_return")),
                    "ls_cum_return_gross": None if ls_gross_broken else _safe_float((port_sum.get("long_short_gross") or {}).get("total_return")),
                    "ls_cum_return_net": None if ls_net_broken else _safe_float((port_sum.get("long_short_net") or {}).get("total_return")),
                    "avg_top_two_way_turnover": avg_to,
                    "mean_valid_stocks": _safe_float(ic_sum.get("mean_valid_stocks")),
                    "min_valid_stocks": ic_sum.get("min_valid_stocks"),
                }
                comparison_rows.append(summary_row)
                all_periods_rows.extend(period_rows)
                all_group_nav_rows.extend(group_nav_rows)
                all_decay_rows.extend(decay_rows)
                all_yearly_rows.extend(yearly_rows)
                all_turnover_rows.extend(turnover_rows)
                all_diagnostics_rows.extend(diag_rows)
                all_valuation_breaks.extend(run_breaks)
                all_unpriceable_events.extend(unpriceable_rows)
                all_rebalance_log.extend(rebal_rows)
                runs.append({
                    "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                    "summary": summary_row, "periods": period_rows, "group_nav": group_nav_rows,
                    "ic_decay": decay_rows, "yearly": yearly_rows, "turnover_cost": turnover_rows,
                    "diagnostics": diag_rows, "valuation_breaks": run_breaks,
                    "leg_status": leg_status_raw, "unpriceable_events": unpriceable_rows,
                    "rebalance_log": rebal_rows, "portfolio_status": portfolio_status,
                })

    # Assign full-period rank ONLY to eligible complete runs; NEVER rank interrupted strategies!
    eligible_rows = [r for r in comparison_rows if r.get("full_period_rank_eligible")]
    eligible_rows.sort(
        key=lambda r: (
            r["ls_cum_return_net"] if r.get("ls_cum_return_net") is not None else float("-inf"),
            r["mean_rank_ic"] if r.get("mean_rank_ic") is not None else float("-inf"),
        ),
        reverse=True,
    )
    for rank_idx, r in enumerate(eligible_rows, 1):
        r["full_period_rank"] = rank_idx

    statuses = [r["status"] for r in comparison_rows]
    overall_status = "no_result" if (not statuses or all(s == "no_result" for s in statuses)) else ("success" if all(s == "success" for s in statuses) else "partial_success")

    return {
        "status": overall_status,
        "backends": {
            "engine": "shared_factor_lab_engine",
            "data": "shared_factor_lab_data" if backends["data_available"] else "logical_table_loader",
            "probe": backends,
        },
        "point_in_time": {
            "snapshot_version": snap_meta.snapshot_version,
            "as_of_date": snap_meta.as_of_date,
            "calendar_through": snap_meta.calendar_through,
            "price_through": snap_meta.price_through,
            "execution_mode": config.execution_mode,
            "observation_start": config.start,
            "observation_end": config.end,
            "obs_date_range": obs_date_range,
            "return_end_range": return_end_range,
            "market_date_range": [all_dates[0], all_dates[-1]] if all_dates else None,
        },
        "benchmark_info": benchmark_info or {
            "benchmark_kind": "same_universe_equal_weight",
            "is_official_index": False,
            "benchmark_label": "同股票池等权基准（非官方指数）",
        },
        "cost_model": {
            "buy_fee": config.cost.buy_fee,
            "sell_fee": config.cost.sell_fee,
            "stamp_duty": config.cost.stamp_duty,
            "slippage_bps": config.cost.slippage_bps,
            "short_borrow_annual": config.cost.short_borrow_annual,
            "round_trip_bps": config.cost.round_trip_bps,
            "limitations": config.cost.note,
        },
        "sample_scope": {
            "same_scope": config.same_scope,
            "same_scope_detail": scope_info,
            "min_stocks": config.min_stocks,
            "quantiles": list(config.quantiles),
            "factors": list(config.factors),
            "pools": [p.name for p in config.pools],
            "neutralization_modes": list(config.neutralization_modes),
        },
        "comparison": comparison_rows,
        "runs": runs,
        "downstream_payloads": downstream_payloads,
        "valuation_breaks": all_valuation_breaks,
        "unpriceable_events": all_unpriceable_events,
        "portfolio_complete": len(all_valuation_breaks) == 0 and len(all_unpriceable_events) == 0,
        "tables": {
            "summary": comparison_rows,
            "periods": all_periods_rows,
            "group_nav": all_group_nav_rows,
            "ic_decay": all_decay_rows,
            "yearly": all_yearly_rows,
            "turnover_cost": all_turnover_rows,
            "diagnostics": all_diagnostics_rows,
            "valuation_breaks": all_valuation_breaks,
            "unpriceable_events": all_unpriceable_events,
            "rebalance_log": all_rebalance_log,
        },
        "warnings": warnings,
        "input_meta": input_meta,
    }


def _rebalance_dates(all_dates: list[str], start: str, end: str, frequency: str) -> list[str]:
    dates = sorted(set(all_dates))
    if not dates:
        return []
    if frequency == "daily":
        return [d for d in dates if start <= d <= end]
    groups: dict[pd.Period, str] = {}
    freq_code = FREQ_PERIOD_MAP[frequency]
    for d in dates:
        p = pd.Period(d, freq=freq_code)
        groups[p] = d
    return [day for _, day in sorted(groups.items()) if start <= day <= end]


def _neutralize_fallback(
    values: pd.Series,
    market_slice: pd.DataFrame,
    mode: str,
    barra_columns: tuple[str, ...],
) -> tuple[pd.Series | None, str | None]:
    if mode == "raw":
        return values.copy(), None
    design_parts: list[pd.DataFrame] = []
    if mode in ("market_cap", "industry_cap"):
        if "float_cap" not in market_slice.columns:
            return None, "missing_float_cap"
        cap = pd.to_numeric(market_slice["float_cap"], errors="coerce")
        valid_cap = cap.where(np.isfinite(cap) & (cap > 0))
        if valid_cap.isna().all():
            return None, "missing_float_cap"
        design_parts.append(pd.DataFrame({"log_cap": np.log(valid_cap)}, index=market_slice.index))
    if mode in ("industry", "industry_cap", "industry_barra"):
        if "industry" not in market_slice.columns or market_slice["industry"].dropna().empty:
            return None, "missing_industry"
        dummies = pd.get_dummies(market_slice["industry"].astype("object"), prefix="ind", dummy_na=False, dtype=float)
        if dummies.shape[1] > 1:
            dummies = dummies.iloc[:, :-1]
        design_parts.append(dummies)
    if mode in ("barra", "industry_barra"):
        cols = [c for c in barra_columns if c in market_slice.columns] or [c for c in market_slice.columns if str(c).lower().startswith("barra_")]
        if not cols:
            return None, "missing_barra"
        design_parts.append(market_slice[cols].apply(pd.to_numeric, errors="coerce"))
    X = pd.concat(design_parts, axis=1)
    combined = pd.concat([values.rename("_y"), X], axis=1).dropna()
    if len(combined) < max(5, X.shape[1] + 2):
        return None, "insufficient_neutralize_samples"
    y_vec = combined["_y"].to_numpy(dtype=float)
    x_mat = np.column_stack([np.ones(len(combined), dtype=float), combined.iloc[:, 1:].to_numpy(dtype=float)])
    try:
        beta, *_ = np.linalg.lstsq(x_mat, y_vec, rcond=None)
        resid = y_vec - x_mat @ beta
    except np.linalg.LinAlgError:
        return None, "neutralize_singular"
    return pd.Series(resid, index=combined.index, dtype=float), None


def _spearman(x: pd.Series, y: pd.Series) -> float | None:
    if len(x) < 2 or x.nunique() < 2 or y.nunique() < 2:
        return None
    rx = x.rank(method="average")
    ry = y.rank(method="average")
    if np.array_equal(rx.to_numpy(), ry.to_numpy()):
        return 1.0
    if np.array_equal(rx.to_numpy() + ry.to_numpy(), np.full(len(rx), len(rx) + 1.0)):
        return -1.0
    val = float(rx.corr(ry))
    return max(-1.0, min(1.0, val)) if np.isfinite(val) else None


def _assign_quantiles(series: pd.Series, q: int) -> pd.Series:
    ranks = series.rank(method="first")
    bins = np.floor((ranks - 1.0) * q / len(series)).astype(int) + 1
    return pd.Series(np.clip(bins, 1, q), index=series.index)


def _compute_turnover(prev_w: dict[str, float], curr_w: dict[str, float]) -> float:
    if not prev_w:
        return 0.0
    return float(sum(abs(curr_w.get(c, 0.0) - prev_w.get(c, 0.0)) for c in (set(prev_w) | set(curr_w))))


def _resolve_pool_codes(pool: PoolSpec, date_str: str, market_slice: pd.DataFrame, pool_df: pd.DataFrame | None) -> tuple[list[str], str | None]:
    listed_codes = sorted(market_slice.index[pd.to_numeric(market_slice["listed"], errors="coerce") == 1].tolist())
    if pool.name == "all_a":
        return listed_codes, None
    if pool.name == "custom":
        listed_set = set(listed_codes)
        return [c for c in pool.codes if c in listed_set], None
    if pool_df is None or pool_df.empty:
        return [], f"缺少股票池 {pool.name} 的历史成份表 (pool_path)"
    sub = pool_df[(pool_df["pool"].astype(str).str.lower() == pool.name) & (pool_df["date"].astype(str) <= date_str)]
    if sub.empty:
        return [], f"股票池 {pool.name} 在 {date_str} 及之前无历史成份快照"
    latest_date = sub["date"].astype(str).max()
    members = set(sub.loc[sub["date"].astype(str) == latest_date, "stock_code"].astype(str))
    return sorted(members & set(listed_codes)), None


def run_factor_lab_research(
    config: LabCLIConfig,
    factors_df: pd.DataFrame | None = None,
    market_df: pd.DataFrame | None = None,
    pool_df: pd.DataFrame | None = None,
    input_meta: dict[str, Any] | None = None,
    *,
    engine_kwargs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute factor-lab via shared FactorLabEngine when ready, else schema-identical presentation fallback."""
    backends = discover_shared_backends()
    if engine_kwargs is not None:
        factors_df = engine_kwargs["factor_df"]
        market_df = engine_kwargs["market_df"]
    if factors_df is None or market_df is None:
        raise LabValidationError("必须提供 factor_df/market_df 或 build_engine_inputs().to_engine_kwargs() 输出")
    if backends["engine_available"]:
        res = _run_via_shared_engine(
            config, factors_df, market_df, pool_df, input_meta or {}, backends,
            prebuilt_engine_kwargs=engine_kwargs,
        )
        if engine_kwargs is not None:
            res["backends"]["data"] = "shared_factor_lab_data"
        return res

    warnings: list[str] = [
        "本报告基于统一逻辑输入契约（ISO日期、带后缀代码、长表因子、复权收盘与在市状态）生成，不代表可执行实盘交易。",
        f"成本假设：买入 {(config.cost.buy_total_rate*10000):.1f} bps，卖出 {(config.cost.sell_total_rate*10000):.1f} bps（双边 {config.cost.round_trip_bps:.1f} bps）；{config.cost.note}",
        "shared/factor_lab_engine 尚未就绪，本次使用展示与命令层内置逻辑契约引擎产出可测结果。",
    ]
    if not backends["data_available"]:
        warnings.append("shared/factor_lab_data 尚未就绪，本次直接读取逻辑契约 CSV/Parquet 表。")

    m_df = market_df.copy()
    m_df["date"] = m_df["date"].astype(str)
    m_df["stock_code"] = m_df["stock_code"].astype(str).str.upper()
    m_df["adj_close"] = pd.to_numeric(m_df["adj_close"], errors="coerce")
    m_df["listed"] = pd.to_numeric(m_df["listed"], errors="coerce")

    aligned_factors, scope_info = _apply_same_scope_factors(factors_df, config)
    f_df = aligned_factors.copy()
    f_df["date"] = f_df["date"].astype(str)
    f_df["stock_code"] = f_df["stock_code"].astype(str).str.upper()
    f_df["factor"] = f_df["factor"].astype(str)
    f_df["value"] = pd.to_numeric(f_df["value"], errors="coerce")

    all_dates = sorted(m_df["date"].unique().tolist())
    date_to_idx = {d: i for i, d in enumerate(all_dates)}
    obs_dates = _rebalance_dates(all_dates, config.start, config.end, config.obs_freq)
    price_through = config.price_through or (all_dates[-1] if all_dates else None)
    calendar_through = config.calendar_through or (all_dates[-1] if all_dates else None)
    as_of_date = config.as_of_date or price_through

    market_by_date = {d: grp.set_index("stock_code") for d, grp in m_df.groupby("date", sort=False)}
    factor_by_name_date = {(fn, d): grp.set_index("stock_code")["value"] for (fn, d), grp in f_df.groupby(["factor", "date"], sort=False)}

    primary_h = config.horizons[0]
    primary_q = config.quantiles[0]
    entry_offset = 1 if config.execution_mode == "next_close_to_close" else 0
    one_way_rate = config.cost.round_trip_bps / 20000.0

    comparison_rows: list[dict[str, Any]] = []
    all_periods_rows: list[dict[str, Any]] = []
    all_group_nav_rows: list[dict[str, Any]] = []
    all_decay_rows: list[dict[str, Any]] = []
    all_yearly_rows: list[dict[str, Any]] = []
    all_turnover_rows: list[dict[str, Any]] = []
    all_diagnostics_rows: list[dict[str, Any]] = []
    all_valuation_breaks: list[dict[str, Any]] = []
    all_unpriceable_events: list[dict[str, Any]] = []
    all_rebalance_log: list[dict[str, Any]] = []
    runs: list[dict[str, Any]] = []
    seen_pool_warn: set[str] = set()

    def _schedule_dates(sig_date: str, horizon: int) -> tuple[str | None, str | None]:
        idx = date_to_idx.get(sig_date)
        if idx is None:
            return None, None
        e_idx = idx + entry_offset
        if e_idx >= len(all_dates):
            return None, None
        entry_d = all_dates[e_idx]
        end_idx = e_idx + horizon
        if end_idx >= len(all_dates):
            return entry_d, None
        end_d = all_dates[end_idx]
        if price_through and end_d > price_through:
            return entry_d, None
        return entry_d, end_d

    for pool in config.pools:
        for fname in config.factors:
            sign = float(config.direction.get(fname, 1))
            for mode in config.neutralization_modes:
                run_key = f"{fname}|{pool.name}|{mode}"
                period_records: list[dict[str, Any]] = []
                diag_records: list[dict[str, Any]] = []
                group_nav_rows: list[dict[str, Any]] = []
                turnover_rows: list[dict[str, Any]] = []
                q_nav_g = {q: 1.0 for q in range(1, primary_q + 1)}
                q_nav_n = {q: 1.0 for q in range(1, primary_q + 1)}
                ls_g_nav = 1.0
                ls_n_nav = 1.0
                prev_w: dict[int, dict[str, float]] = {q: {} for q in range(1, primary_q + 1)}
                neut_errs: set[str] = set()

                for sig_d in obs_dates:
                    entry_d, end_d = _schedule_dates(sig_d, primary_h)
                    m_sig = market_by_date.get(sig_d)
                    if m_sig is None or entry_d is None or end_d is None or entry_d not in market_by_date or end_d not in market_by_date:
                        period_records.append({
                            "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                            "signal_date": sig_d, "entry_date": entry_d, "return_end_date": end_d,
                            "horizon": primary_h, "status": "incomplete", "reason": "return_end_not_available",
                            "is_mature": False, "n_pool": 0, "n_valid": 0, "coverage": 0.0,
                            "rank_ic": None, "pearson_ic": None, "rolling_ic": None,
                        })
                        diag_records.append({
                            "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                            "signal_date": sig_d, "entry_date": entry_d, "return_end_date": end_d,
                            "status": "incomplete", "n_pool": 0, "n_valid": 0, "n_missing_factor": 0,
                            "n_missing_price": 0, "unknown_universe": 0, "coverage": 0.0,
                            "reason": "return_end_not_available",
                        })
                        continue

                    unknown_u = int((~np.isfinite(m_sig["listed"])).sum())
                    pool_codes, p_err = _resolve_pool_codes(pool, sig_d, m_sig, pool_df)
                    if p_err:
                        if p_err not in seen_pool_warn:
                            seen_pool_warn.add(p_err)
                            warnings.append(p_err)
                    n_pool = len(pool_codes)
                    if p_err or n_pool == 0:
                        reason = "pool_unavailable" if p_err else "empty_pool"
                        period_records.append({
                            "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                            "signal_date": sig_d, "entry_date": entry_d, "return_end_date": end_d,
                            "horizon": primary_h, "status": "invalid", "reason": reason,
                            "is_mature": True, "n_pool": n_pool, "n_valid": 0, "coverage": 0.0,
                            "rank_ic": None, "pearson_ic": None, "rolling_ic": None,
                        })
                        diag_records.append({
                            "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                            "signal_date": sig_d, "entry_date": entry_d, "return_end_date": end_d,
                            "status": "invalid", "n_pool": n_pool, "n_valid": 0, "n_missing_factor": 0,
                            "n_missing_price": 0, "unknown_universe": unknown_u, "coverage": 0.0,
                            "reason": reason,
                        })
                        continue

                    f_ser = factor_by_name_date.get((fname, sig_d))
                    f_aligned = (f_ser.reindex(pool_codes) * sign) if f_ser is not None else pd.Series(np.nan, index=pool_codes, dtype=float)
                    buy_p = market_by_date[entry_d]["adj_close"].reindex(pool_codes)
                    sell_p = market_by_date[end_d]["adj_close"].reindex(pool_codes)
                    good_f = np.isfinite(f_aligned)
                    good_p = np.isfinite(buy_p) & (buy_p > 0) & np.isfinite(sell_p) & (sell_p > 0)
                    n_miss_f = int((~good_f).sum())
                    n_miss_p = int((good_f & ~good_p).sum())
                    valid_codes = f_aligned.index[good_f & good_p].tolist()
                    f_val = f_aligned.loc[valid_codes]
                    fwd_ret = (sell_p.loc[valid_codes] / buy_p.loc[valid_codes] - 1.0).astype(float)

                    if mode != "raw":
                        f_neut, n_err = _neutralize_fallback(f_val, m_sig.reindex(valid_codes), mode, config.barra_columns)
                        if n_err or f_neut is None:
                            neut_errs.add(n_err or "neutralize_failed")
                            period_records.append({
                                "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                                "signal_date": sig_d, "entry_date": entry_d, "return_end_date": end_d,
                                "horizon": primary_h, "status": "invalid", "reason": n_err or "neutralize_failed",
                                "is_mature": True, "n_pool": n_pool, "n_valid": 0, "coverage": 0.0,
                                "rank_ic": None, "pearson_ic": None, "rolling_ic": None,
                            })
                            diag_records.append({
                                "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                                "signal_date": sig_d, "entry_date": entry_d, "return_end_date": end_d,
                                "status": "invalid", "n_pool": n_pool, "n_valid": 0, "n_missing_factor": n_miss_f,
                                "n_missing_price": n_miss_p, "unknown_universe": unknown_u, "coverage": 0.0,
                                "reason": n_err or "neutralize_failed",
                            })
                            continue
                        f_val = f_neut
                        fwd_ret = fwd_ret.reindex(f_val.index)

                    n_valid = int(len(f_val))
                    cov = float(n_valid / n_pool) if n_pool > 0 else 0.0
                    if n_valid < max(config.min_stocks, primary_q):
                        period_records.append({
                            "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                            "signal_date": sig_d, "entry_date": entry_d, "return_end_date": end_d,
                            "horizon": primary_h, "status": "invalid", "reason": "insufficient_stocks",
                            "is_mature": True, "n_pool": n_pool, "n_valid": n_valid, "coverage": cov,
                            "rank_ic": None, "pearson_ic": None, "rolling_ic": None,
                        })
                        diag_records.append({
                            "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                            "signal_date": sig_d, "entry_date": entry_d, "return_end_date": end_d,
                            "status": "invalid", "n_pool": n_pool, "n_valid": n_valid, "n_missing_factor": n_miss_f,
                            "n_missing_price": n_miss_p, "unknown_universe": unknown_u, "coverage": cov,
                            "reason": "insufficient_stocks",
                        })
                        continue

                    ric = _spearman(f_val, fwd_ret)
                    pic = _safe_float(f_val.corr(fwd_ret)) if (f_val.nunique() > 1 and fwd_ret.nunique() > 1) else None
                    if ric is None:
                        period_records.append({
                            "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                            "signal_date": sig_d, "entry_date": entry_d, "return_end_date": end_d,
                            "horizon": primary_h, "status": "invalid", "reason": "constant_vector",
                            "is_mature": True, "n_pool": n_pool, "n_valid": n_valid, "coverage": cov,
                            "rank_ic": None, "pearson_ic": None, "rolling_ic": None,
                        })
                        diag_records.append({
                            "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                            "signal_date": sig_d, "entry_date": entry_d, "return_end_date": end_d,
                            "status": "invalid", "n_pool": n_pool, "n_valid": n_valid, "n_missing_factor": n_miss_f,
                            "n_missing_price": n_miss_p, "unknown_universe": unknown_u, "coverage": cov,
                            "reason": "constant_vector",
                        })
                        continue

                    groups = _assign_quantiles(f_val, primary_q)
                    q_rg: dict[int, float] = {}
                    q_rn: dict[int, float] = {}
                    q_to: dict[int, float] = {}
                    for q in range(1, primary_q + 1):
                        members = groups.index[groups == q].tolist()
                        cw = {c: 1.0 / len(members) for c in members} if members else {}
                        to_val = _compute_turnover(prev_w[q], cw)
                        prev_w[q] = cw
                        rg = float(fwd_ret.loc[members].mean()) if members else 0.0
                        rn = rg - to_val * one_way_rate
                        q_rg[q], q_rn[q], q_to[q] = rg, rn, to_val
                        q_nav_g[q] *= (1.0 + rg)
                        q_nav_n[q] *= (1.0 + rn)

                    ls_g = q_rg[primary_q] - q_rg[1]
                    ls_fee = (q_to[primary_q] + q_to[1]) * one_way_rate
                    ls_n = ls_g - ls_fee
                    ls_g_nav *= (1.0 + ls_g)
                    ls_n_nav *= (1.0 + ls_n)

                    nrow = {
                        "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                        "date": end_d, "signal_date": sig_d, "entry_date": entry_d, "return_end_date": end_d,
                        "ls_return_gross": ls_g, "ls_return_net": ls_n,
                        "ls_nav_gross": ls_g_nav, "ls_nav_net": ls_n_nav,
                    }
                    for q in range(1, primary_q + 1):
                        nrow[f"Q{q}_nav_gross"] = q_nav_g[q]
                        nrow[f"Q{q}_nav_net"] = q_nav_n[q]
                    group_nav_rows.append(nrow)

                    turnover_rows.append({
                        "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                        "date": entry_d, "signal_date": sig_d,
                        "long_turnover": q_to[primary_q], "short_turnover": q_to[1],
                        "long_fee_drag": q_to[primary_q] * one_way_rate, "ls_fee_drag": ls_fee,
                        "long_return_gross": q_rg[primary_q], "long_return_net": q_rn[primary_q],
                        "ls_return_gross": ls_g, "ls_return_net": ls_n,
                    })

                    period_records.append({
                        "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                        "signal_date": sig_d, "entry_date": entry_d, "return_end_date": end_d,
                        "horizon": primary_h, "status": "valid", "reason": "", "is_mature": True,
                        "n_pool": n_pool, "n_valid": n_valid, "coverage": cov,
                        "rank_ic": ric, "pearson_ic": pic, "rolling_ic": None,
                    })
                    diag_records.append({
                        "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                        "signal_date": sig_d, "entry_date": entry_d, "return_end_date": end_d,
                        "status": "valid", "n_pool": n_pool, "n_valid": n_valid, "n_missing_factor": n_miss_f,
                        "n_missing_price": n_miss_p, "unknown_universe": unknown_u, "coverage": cov,
                        "reason": "",
                    })

                buf: list[float] = []
                for rec in period_records:
                    if rec["status"] == "valid" and rec["rank_ic"] is not None:
                        buf.append(rec["rank_ic"])
                        if len(buf) >= config.rolling_window:
                            rec["rolling_ic"] = float(np.mean(buf[-config.rolling_window:]))

                # IC decay across horizons
                decay_rows: list[dict[str, Any]] = []
                for h in config.horizons:
                    h_ics: list[float] = []
                    for sig_d in obs_dates:
                        e_d, end_h = _schedule_dates(sig_d, h)
                        m_sig = market_by_date.get(sig_d)
                        if m_sig is None or e_d is None or end_h is None or e_d not in market_by_date or end_h not in market_by_date:
                            continue
                        p_codes, p_err = _resolve_pool_codes(pool, sig_d, m_sig, pool_df)
                        if p_err or not p_codes:
                            continue
                        f_s = factor_by_name_date.get((fname, sig_d))
                        if f_s is None:
                            continue
                        fv = f_s.reindex(p_codes) * sign
                        bp = market_by_date[e_d]["adj_close"].reindex(p_codes)
                        sp = market_by_date[end_h]["adj_close"].reindex(p_codes)
                        mask = np.isfinite(fv) & np.isfinite(bp) & (bp > 0) & np.isfinite(sp) & (sp > 0)
                        fs, rs = fv[mask], (sp[mask] / bp[mask] - 1.0)
                        if mode != "raw":
                            fn_s, err = _neutralize_fallback(fs, m_sig.reindex(fs.index), mode, config.barra_columns)
                            if err or fn_s is None:
                                continue
                            fs, rs = fn_s, rs.reindex(fn_s.index)
                        if len(fs) >= config.min_stocks:
                            ric_h = _spearman(fs, rs)
                            if ric_h is not None:
                                h_ics.append(ric_h)
                    hm = float(np.mean(h_ics)) if h_ics else None
                    hs = float(np.std(h_ics, ddof=1)) if len(h_ics) > 1 else None
                    hir = float(hm / hs) if (hm is not None and hs is not None and hs > 0) else None
                    decay_rows.append({
                        "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                        "horizon": h, "valid_periods": len(h_ics),
                        "mean_rank_ic": hm, "std_rank_ic": hs, "rank_icir": hir,
                    })

                # Yearly breakdown
                yr_map: dict[str, list[dict[str, Any]]] = {}
                for rec in period_records:
                    yr_map.setdefault(str(rec["signal_date"])[:4], []).append(rec)
                nav_by_sig = {r["signal_date"]: r for r in group_nav_rows}
                yearly_rows: list[dict[str, Any]] = []
                for yr in sorted(yr_map):
                    valids = [r for r in yr_map[yr] if r["status"] == "valid"]
                    ics = [r["rank_ic"] for r in valids if r["rank_ic"] is not None]
                    ym = float(np.mean(ics)) if ics else None
                    ys = float(np.std(ics, ddof=1)) if len(ics) > 1 else None
                    yir = float(ym / ys) if (ym is not None and ys is not None and ys > 0) else None
                    lsg = [nav_by_sig[r["signal_date"]]["ls_return_gross"] for r in valids if r["signal_date"] in nav_by_sig]
                    lsn = [nav_by_sig[r["signal_date"]]["ls_return_net"] for r in valids if r["signal_date"] in nav_by_sig]
                    yearly_rows.append({
                        "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                        "year": yr, "valid_periods": len(valids), "mean_rank_ic": ym, "rank_icir": yir,
                        "positive_fraction": float(np.mean([x > 0 for x in ics])) if ics else None,
                        "ls_return_gross": float(np.prod([1.0 + x for x in lsg]) - 1.0) if lsg else None,
                        "ls_return_net": float(np.prod([1.0 + x for x in lsn]) - 1.0) if lsn else None,
                        "mean_valid_stocks": float(np.mean([r["n_valid"] for r in valids])) if valids else None,
                    })

                valids = [r for r in period_records if r["status"] == "valid"]
                ics_arr = np.array([r["rank_ic"] for r in valids], dtype=float)
                mean_ic = float(ics_arr.mean()) if len(ics_arr) else None
                std_ic = (0.0 if len(ics_arr) > 1 and np.all(ics_arr == ics_arr[0]) else float(ics_arr.std(ddof=1))) if len(ics_arr) > 1 else None
                icir = float(mean_ic / std_ic) if (mean_ic is not None and std_ic is not None and std_ic > 0) else None
                monotonicity = _spearman(pd.Series(range(1, primary_q + 1), dtype=float), pd.Series([q_nav_g[q] for q in range(1, primary_q + 1)], dtype=float)) if group_nav_rows else None
                n_val = len(valids)
                n_inv = sum(r["status"] == "invalid" for r in period_records)
                n_inc = sum(r["status"] == "incomplete" for r in period_records)
                run_status = "no_result" if n_val == 0 else ("partial_success" if (n_inv > 0 or n_inc > 0) else "success")
                if neut_errs and n_val == 0:
                    warnings.append(f"{run_key} 不可用: {', '.join(sorted(neut_errs))}")

                summary_row = {
                    "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                    "status": run_status,
                    "valid_periods": n_val, "invalid_periods": n_inv, "incomplete_periods": n_inc,
                    "mean_rank_ic": mean_ic, "std_rank_ic": std_ic, "icir": icir,
                    "nw_tstat": None, "nw_pvalue": None,
                    "positive_fraction": float((ics_arr > 0).mean()) if len(ics_arr) else None,
                    "monotonicity": monotonicity,
                    "top_cum_return_gross": (q_nav_g[primary_q] - 1.0) if group_nav_rows else None,
                    "top_cum_return_net": (q_nav_n[primary_q] - 1.0) if group_nav_rows else None,
                    "ls_cum_return_gross": (ls_g_nav - 1.0) if group_nav_rows else None,
                    "ls_cum_return_net": (ls_n_nav - 1.0) if group_nav_rows else None,
                    "avg_top_two_way_turnover": float(np.mean([t["long_turnover"] for t in turnover_rows])) if turnover_rows else None,
                    "mean_valid_stocks": float(np.mean([r["n_valid"] for r in valids])) if valids else None,
                    "min_valid_stocks": int(min(r["n_valid"] for r in valids)) if valids else None,
                }
                comparison_rows.append(summary_row)
                all_periods_rows.extend(period_records)
                all_group_nav_rows.extend(group_nav_rows)
                all_decay_rows.extend(decay_rows)
                all_yearly_rows.extend(yearly_rows)
                all_turnover_rows.extend(turnover_rows)
                all_diagnostics_rows.extend(diag_records)
                runs.append({
                    "run_key": run_key, "factor": fname, "pool": pool.name, "neutralize": mode,
                    "summary": summary_row, "periods": period_records, "group_nav": group_nav_rows,
                    "ic_decay": decay_rows, "yearly": yearly_rows, "turnover_cost": turnover_rows,
                    "diagnostics": diag_records,
                })

    statuses = [r["status"] for r in comparison_rows]
    overall_status = "no_result" if (not statuses or all(s == "no_result" for s in statuses)) else ("success" if all(s == "success" for s in statuses) else "partial_success")
    priced_ends = [r["return_end_date"] for r in all_periods_rows if r.get("return_end_date")]

    return {
        "status": overall_status,
        "backends": {
            "engine": "presentation_fallback",
            "data": "shared_factor_lab_data" if backends["data_available"] else "logical_table_loader",
            "probe": backends,
        },
        "point_in_time": {
            "snapshot_version": config.snapshot_version,
            "as_of_date": as_of_date,
            "calendar_through": calendar_through,
            "price_through": price_through,
            "execution_mode": config.execution_mode,
            "observation_start": config.start,
            "observation_end": config.end,
            "obs_date_range": [obs_dates[0], obs_dates[-1]] if obs_dates else None,
            "return_end_range": [min(priced_ends), max(priced_ends)] if priced_ends else None,
            "market_date_range": [all_dates[0], all_dates[-1]] if all_dates else None,
        },
        "benchmark_info": {
            "benchmark_kind": "same_universe_equal_weight",
            "is_official_index": False,
            "benchmark_label": "同股票池等权基准（非官方指数）",
        },
        "cost_model": {
            "buy_fee": config.cost.buy_fee,
            "sell_fee": config.cost.sell_fee,
            "stamp_duty": config.cost.stamp_duty,
            "slippage_bps": config.cost.slippage_bps,
            "short_borrow_annual": config.cost.short_borrow_annual,
            "round_trip_bps": config.cost.round_trip_bps,
            "limitations": config.cost.note,
        },
        "sample_scope": {
            "same_scope": config.same_scope,
            "same_scope_detail": scope_info,
            "min_stocks": config.min_stocks,
            "quantiles": list(config.quantiles),
            "factors": list(config.factors),
            "pools": [p.name for p in config.pools],
            "neutralization_modes": list(config.neutralization_modes),
        },
        "comparison": comparison_rows,
        "runs": runs,
        "downstream_payloads": {},
        "valuation_breaks": [],
        "portfolio_complete": True,
        "tables": {
            "summary": comparison_rows,
            "periods": all_periods_rows,
            "group_nav": all_group_nav_rows,
            "ic_decay": all_decay_rows,
            "yearly": all_yearly_rows,
            "turnover_cost": all_turnover_rows,
            "diagnostics": all_diagnostics_rows,
            "valuation_breaks": [],
        },
        "warnings": warnings,
        "input_meta": input_meta or {},
    }
