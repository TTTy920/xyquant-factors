"""Physical-isolation loader and read-only adapter for shared/factor_selection_engine (API v1.0)."""
from __future__ import annotations

import hashlib
import importlib
from pathlib import Path
import sys
from typing import Any

import numpy as np
import pandas as pd

from selection_schema import (
    SelectionCLIConfig,
    SelectionValidationError,
    compute_frozen_spec_sha256,
    validate_iso_date,
    validate_logical_tables,
)

EXPECTED_SELECTION_EXPORTS = (
    "run_selection",
    "evaluate_frozen_selection",
    "run_rolling_selection",
    "export_downstream_rules",
    "SplitSpec",
    "RollingSpec",
    "SelectionCriteria",
    "SelectionConfig",
    "FrozenSelectionSpec",
)


def _import_shared(pkg_name: str) -> Any:
    """Import shared.<pkg_name> strictly from this plugin root (never adds repo root to sys.path)."""
    plugin_root = Path(__file__).resolve().parents[3]
    p_str = str(plugin_root)
    if p_str not in sys.path:
        sys.path.insert(0, p_str)
    return importlib.import_module(f"shared.{pkg_name}")


def discover_selection_backends() -> dict[str, Any]:
    """Read-only readiness probe for factor_selection_engine, factor_lab_engine, and factor_lab_data."""
    plugin_root = Path(__file__).resolve().parents[3]
    info: dict[str, Any] = {
        "selection_engine_available": False,
        "lab_engine_available": False,
        "data_layer_available": False,
        "search_path": str(plugin_root / "shared"),
    }
    for key, pkg_name, required in (
        ("selection_engine", "factor_selection_engine", EXPECTED_SELECTION_EXPORTS),
        ("lab_engine", "factor_lab_engine", ("FactorLabEngine", "LabConfig", "CostModel", "SnapshotMeta")),
        ("data_layer", "factor_lab_data", ("build_engine_inputs",)),
    ):
        try:
            mod = _import_shared(pkg_name)
            exports = [name for name in required if hasattr(mod, name)]
            info[f"{key}_exports"] = exports
            info[f"{key}_available"] = all(name in exports for name in required)
        except Exception as exc:
            info[f"{key}_exports"] = []
            info[f"{key}_error"] = f"{type(exc).__name__}: {exc}"
    return info


def _read_table(path: Path) -> pd.DataFrame:
    if not path.is_file():
        raise SelectionValidationError(f"输入文件不存在: {path}")
    suf = path.suffix.lower()
    if suf == ".parquet":
        return pd.read_parquet(path)
    if suf == ".csv":
        return pd.read_csv(path, dtype={"date": str, "stock_code": str, "factor": str, "pool": str, "industry": str})
    raise SelectionValidationError(f"不支持的文件格式: {suf}")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _hash_dataframe(df: pd.DataFrame) -> str:
    if df.empty:
        return hashlib.sha256(b"empty").hexdigest()
    csv_bytes = df.sort_index().to_csv(index=False).encode("utf-8")
    return hashlib.sha256(csv_bytes).hexdigest()


def load_physically_sliced_inputs(
    factor_path: Path | None = None,
    market_path: Path | None = None,
    *,
    as_of_date: str | None = None,
    min_date: str | None = None,
    pool_path: Path | None = None,
    data_spec_path: Path | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame | None, dict[str, Any]]:
    """Load unified logical inputs and PHYSICALLY exclude rows outside [min_date, as_of_date].

    CRITICAL: Fitting phase MUST pass as_of_date=selection_as_of so independent OOS dates
    are never even present in the DataFrames passed to selection statistics.
    """
    if as_of_date is not None:
        as_of_date = validate_iso_date(as_of_date, "as_of_date")
    if min_date is not None:
        min_date = validate_iso_date(min_date, "min_date")

    source_hashes: dict[str, str] = {}
    extra_engine_context: dict[str, Any] = {}
    full_calendar_override: list[str] | None = None
    if data_spec_path is not None:
        data_mod = _import_shared("factor_lab_data")
        if not hasattr(data_mod, "build_engine_inputs"):
            raise SelectionValidationError("shared.factor_lab_data 尚未导出 build_engine_inputs")
        import json
        spec = json.loads(data_spec_path.read_text(encoding="utf-8-sig"))
        kw = dict(spec)
        snap_files = kw.pop("index_snapshot_files", None)
        if snap_files and "index_snapshots" not in kw:
            series_list = []
            for item in snap_files:
                payload = json.loads(Path(item["path"]).read_text(encoding="utf-8-sig"))
                series_list.append(
                    data_mod.ingest_mcp_index_pages(
                        payload,
                        index_name_or_code=item["index_code"],
                        expected_version=item.get("expected_version"),
                    )
                )
            kw["index_snapshots"] = tuple(series_list)
        if "scratch_dir" in kw and kw["scratch_dir"] is not None:
            kw["scratch_dir"] = Path(kw["scratch_dir"])

        # Capture pure trading calendar dates for embargo checks BEFORE physical slicing
        if hasattr(data_mod, "load_calendar") and "project" in kw:
            cal_end = kw.get("price_end") or kw.get("end")
            full_calendar_override, _ = data_mod.load_calendar(kw["project"], start=kw["start"], end=cal_end)

        # CRITICAL: Physically cap build_engine_inputs window to as_of_date during fit!
        if as_of_date is not None:
            if kw.get("end") and kw["end"] > as_of_date:
                kw["end"] = as_of_date
            if kw.get("price_end") and kw["price_end"] > as_of_date:
                kw["price_end"] = as_of_date
            elif "price_end" not in kw:
                kw["price_end"] = as_of_date
        if min_date is not None and kw.get("start") and kw["start"] < min_date:
            kw["start"] = min_date

        bundle = data_mod.build_engine_inputs(**kw)
        kwargs = dict(bundle.to_engine_kwargs())
        factor_df = kwargs["factor_df"].copy()
        market_df = kwargs["market_df"].copy()
        pool_df = None
        universes_raw = kwargs.get("universes")
        if isinstance(universes_raw, dict):
            norm_u: dict[str, Any] = {}
            for uk, uv in universes_raw.items():
                lk = str(uk).strip().lower()
                norm_u[lk] = uv
                if lk == "csi500":
                    norm_u["zz500"] = uv
                elif lk == "csi300":
                    norm_u["hs300"] = uv
                elif lk == "csi1000":
                    norm_u["zz1000"] = uv
            extra_engine_context["universes"] = norm_u
        if kwargs.get("exposures_df") is not None:
            extra_engine_context["exposures_df"] = kwargs["exposures_df"]
        if kwargs.get("snapshot_meta") is not None:
            extra_engine_context["snapshot_meta"] = kwargs["snapshot_meta"]
        source_hashes["data_spec_sha256"] = _sha256_file(data_spec_path)
    else:
        if factor_path is None or market_path is None:
            raise SelectionValidationError("必须提供 --data-spec 或 (--factor-file 与 --market-file)")
        factor_df = _read_table(factor_path)
        market_df = _read_table(market_path)
        pool_df = _read_table(pool_path) if pool_path is not None else None
        source_hashes["factor_file_sha256"] = _sha256_file(factor_path)
        source_hashes["market_file_sha256"] = _sha256_file(market_path)
        if pool_path is not None:
            source_hashes["pool_file_sha256"] = _sha256_file(pool_path)

    validate_logical_tables(factor_df, market_df)
    factor_df["date"] = factor_df["date"].astype(str)
    market_df["date"] = market_df["date"].astype(str)
    if pool_df is not None and "date" in pool_df.columns:
        pool_df["date"] = pool_df["date"].astype(str)

    raw_f_rows, raw_m_rows = len(factor_df), len(market_df)
    full_calendar = full_calendar_override or sorted(market_df["date"].dropna().astype(str).unique().tolist())
    if as_of_date is not None:
        factor_df = factor_df[factor_df["date"] <= as_of_date].copy()
        market_df = market_df[market_df["date"] <= as_of_date].copy()
        if pool_df is not None and "date" in pool_df.columns:
            pool_df = pool_df[pool_df["date"] <= as_of_date].copy()
        if isinstance(extra_engine_context.get("exposures_df"), pd.DataFrame):
            edf = extra_engine_context["exposures_df"]
            extra_engine_context["exposures_df"] = edf[edf["date"].astype(str) <= as_of_date].copy()
        if isinstance(extra_engine_context.get("universes"), dict):
            extra_engine_context["universes"] = {
                uk: (uv[uv["date"].astype(str) <= as_of_date].copy() if isinstance(uv, pd.DataFrame) and "date" in uv.columns else uv)
                for uk, uv in extra_engine_context["universes"].items()
            }
    if min_date is not None:
        factor_df = factor_df[factor_df["date"] >= min_date].copy()
        market_df = market_df[market_df["date"] >= min_date].copy()
        if pool_df is not None and "date" in pool_df.columns and not pool_df.empty:
            # Retain within-window snapshot changes (>= min_date) PLUS the latest prior snapshot (< min_date) per pool.
            # Never backfill future snapshots (> as_of_date already excluded above); factor/market slicing stays strict.
            if "pool" in pool_df.columns:
                kept_parts = []
                for _, grp in pool_df.groupby(pool_df["pool"].astype(str).str.lower(), sort=False):
                    in_win = grp[grp["date"] >= min_date]
                    prior = grp[grp["date"] < min_date]
                    if not prior.empty:
                        latest_prior_date = prior["date"].max()
                        kept_parts.append(prior[prior["date"] == latest_prior_date])
                    if not in_win.empty:
                        kept_parts.append(in_win)
                pool_df = pd.concat(kept_parts, ignore_index=True) if kept_parts else pool_df.iloc[0:0].copy()
            else:
                in_win = pool_df[pool_df["date"] >= min_date]
                prior = pool_df[pool_df["date"] < min_date]
                parts = []
                if not prior.empty:
                    parts.append(prior[prior["date"] == prior["date"].max()])
                if not in_win.empty:
                    parts.append(in_win)
                pool_df = pd.concat(parts, ignore_index=True) if parts else pool_df.iloc[0:0].copy()
        if isinstance(extra_engine_context.get("exposures_df"), pd.DataFrame):
            edf = extra_engine_context["exposures_df"]
            extra_engine_context["exposures_df"] = edf[edf["date"].astype(str) >= min_date].copy()
        if isinstance(extra_engine_context.get("universes"), dict):
            extra_engine_context["universes"] = {
                uk: (uv[uv["date"].astype(str) >= min_date].copy() if isinstance(uv, pd.DataFrame) and "date" in uv.columns else uv)
                for uk, uv in extra_engine_context["universes"].items()
            }

    # Data version digest MUST depend ONLY on the physically sliced as-of data!
    as_of_digest = hashlib.sha256(
        (_hash_dataframe(factor_df) + "|" + _hash_dataframe(market_df)).encode("utf-8")
    ).hexdigest()

    meta = {
        "as_of_slice": as_of_date,
        "min_date_slice": min_date,
        "raw_factor_rows": int(raw_f_rows),
        "raw_market_rows": int(raw_m_rows),
        "sliced_factor_rows": int(len(factor_df)),
        "sliced_market_rows": int(len(market_df)),
        "max_factor_date_loaded": str(factor_df["date"].max()) if not factor_df.empty else None,
        "max_market_date_loaded": str(market_df["date"].max()) if not market_df.empty else None,
        "oos_physically_excluded": as_of_date is not None,
        "calendar_dates": full_calendar,
        "data_version_digest": as_of_digest,
        "source_hashes": source_hashes,
        "_engine_context": extra_engine_context,
    }
    return factor_df, market_df, pool_df, meta


def _safe_float(v: Any) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if np.isfinite(f) else None


def _build_lab_engine(
    factor_df: pd.DataFrame,
    market_df: pd.DataFrame,
    pool_df: pd.DataFrame | None,
    config: SelectionCLIConfig,
    as_of_date: str | None,
) -> Any:
    lab_mod = _import_shared("factor_lab_engine")
    exp_cols = [c for c in ("industry", "float_cap") if c in market_df.columns]
    for bc in config.barra_columns:
        if bc in market_df.columns and bc not in exp_cols:
            exp_cols.append(bc)
    exposures_df = market_df[["date", "stock_code", *exp_cols]].copy() if exp_cols else None
    universes = None
    if config.universe != "all_a" and pool_df is not None and not pool_df.empty:
        sub = pool_df[pool_df["pool"].astype(str).str.lower() == config.universe][["date", "stock_code"]].copy()
        sub["in_universe"] = 1
        universes = {config.universe: sub.drop_duplicates(subset=["date", "stock_code"])}
    all_dates = sorted(market_df["date"].astype(str).unique().tolist())
    cap_date = as_of_date or (all_dates[-1] if all_dates else None)
    snap = lab_mod.SnapshotMeta(
        as_of_date=cap_date,
        snapshot_version=config.snapshot_version,
        calendar_through=cap_date,
        price_through=cap_date,
        data_origin=config.data_origin,
    )
    return lab_mod.FactorLabEngine(
        factor_df,
        market_df[["date", "stock_code", "adj_close", "listed"]].copy(),
        exposures_df=exposures_df,
        universes=universes,
        snapshot_meta=snap,
    )


def _make_engine_lab_config(config: SelectionCLIConfig, start: str, end: str, direction: int = 1) -> Any:
    lab_mod = _import_shared("factor_lab_engine")
    return lab_mod.LabConfig(
        start=start,
        end=end,
        obs_freq=config.obs_freq,
        horizons=(config.target_horizon,),
        rebalance_freq=config.rebalance_freq,
        execution_mode=config.execution_mode,
        neutralization_modes=(config.neutralization_mode,),
        barra_columns=config.barra_columns,
        quantiles=(config.quantile_groups,),
        direction=direction,
        min_stocks=config.min_stocks,
        rolling_window=config.rolling_window,
        recent_window=config.recent_window,
        cost_model=lab_mod.CostModel(
            buy_fee=config.buy_fee,
            sell_fee=config.sell_fee,
            stamp_duty=config.stamp_duty,
            slippage_bps=config.slippage_bps,
            short_borrow_annual=config.short_borrow_annual,
        ),
        universes=(config.universe,),
    )


def _compute_cs_corr_matrix(factor_df: pd.DataFrame, factors: list[str], start: str, end: str) -> pd.DataFrame:
    sub = factor_df[(factor_df["date"] >= start) & (factor_df["date"] <= end) & (factor_df["factor"].isin(factors))].copy()
    if sub.empty or len(factors) == 0:
        return pd.DataFrame(index=factors, columns=factors, dtype=float)
    piv = sub.pivot(index=["date", "stock_code"], columns="factor", values="value")
    mat = pd.DataFrame(np.nan, index=factors, columns=factors, dtype=float)
    for f1 in factors:
        mat.loc[f1, f1] = 1.0
    for i, f1 in enumerate(factors):
        for f2 in factors[i + 1:]:
            if f1 not in piv.columns or f2 not in piv.columns:
                continue
            pair = piv[[f1, f2]].dropna()
            if pair.empty:
                continue
            corrs = []
            for _, grp in pair.groupby(level=0):
                if len(grp) >= 5 and grp[f1].nunique() >= 2 and grp[f2].nunique() >= 2:
                    c = float(grp[f1].rank().corr(grp[f2].rank()))
                    if np.isfinite(c):
                        corrs.append(c)
            if corrs:
                val = float(np.mean(corrs))
                mat.loc[f1, f2] = val
                mat.loc[f2, f1] = val
    return mat


def _build_composite_factor_df(
    factor_df: pd.DataFrame,
    selected_factors: list[str],
    directions: dict[str, int],
    weights: dict[str, float],
    *,
    standardize_method: str,
    min_factor_availability: float,
    composite_name: str,
) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    """Build cross-sectional standardized composite factor without silent 0-imputation."""
    if not selected_factors:
        return pd.DataFrame(columns=["date", "stock_code", "factor", "value"]), []
    sub = factor_df[factor_df["factor"].isin(selected_factors)].copy()
    if sub.empty:
        return pd.DataFrame(columns=["date", "stock_code", "factor", "value"]), []
    sub["value"] = pd.to_numeric(sub["value"], errors="coerce")
    piv = sub.pivot(index=["date", "stock_code"], columns="factor", values="value")
    for f in selected_factors:
        if f not in piv.columns:
            piv[f] = np.nan

    out_rows: list[dict[str, Any]] = []
    cov_rows: list[dict[str, Any]] = []
    min_req = max(1, int(np.ceil(len(selected_factors) * min_factor_availability)))

    for dt, grp in piv.groupby(level=0):
        # Standardize each factor cross-sectionally
        std_cols: dict[str, pd.Series] = {}
        for f in selected_factors:
            s = grp[f] * float(directions.get(f, 1))
            valid = s.dropna()
            if len(valid) < 2 or valid.nunique() < 2:
                std_cols[f] = pd.Series(np.nan, index=grp.index, dtype=float)
            elif standardize_method == "rank_zscore":
                rk = s.rank(method="average")
                sd = rk.std(ddof=1)
                std_cols[f] = (rk - rk.mean()) / sd if (sd and np.isfinite(sd)) else pd.Series(np.nan, index=grp.index)
            else:
                sd = s.std(ddof=1)
                std_cols[f] = (s - s.mean()) / sd if (sd and np.isfinite(sd)) else pd.Series(np.nan, index=grp.index)
        std_df = pd.DataFrame(std_cols, index=grp.index)
        n_avail = std_df.notna().sum(axis=1)
        kept = n_avail >= min_req
        dropped = int((~kept).sum())
        cov_rows.append({
            "date": str(dt),
            "composite": composite_name,
            "n_total_stocks": int(len(grp)),
            "n_kept_stocks": int(kept.sum()),
            "n_dropped_missing_factors": dropped,
            "coverage_ratio": float(kept.mean()) if len(grp) else 0.0,
        })
        if not kept.any():
            continue
        for idx_key in std_df.index[kept]:
            row_vals = std_df.loc[idx_key]
            w_sum = 0.0
            val_sum = 0.0
            for f in selected_factors:
                v = row_vals[f]
                if np.isfinite(v):
                    w = float(weights.get(f, 0.0))
                    val_sum += w * float(v)
                    w_sum += w
            if w_sum > 0:
                out_rows.append({
                    "date": str(idx_key[0]),
                    "stock_code": str(idx_key[1]),
                    "factor": composite_name,
                    "value": val_sum / w_sum,
                })
    return pd.DataFrame(out_rows, columns=["date", "stock_code", "factor", "value"]), cov_rows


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


def _build_engine_selection_objects(
    config: SelectionCLIConfig,
    market_df: pd.DataFrame,
    pool_df: pd.DataFrame | None,
    as_of_date: str | None,
) -> tuple[Any, Any, dict[str, Any]]:
    """Build real shared.factor_selection_engine.SelectionConfig and optional engine kwargs."""
    lab_mod = _import_shared("factor_lab_engine")
    sel_mod = _import_shared("factor_selection_engine")

    lab_cfg = lab_mod.LabConfig(
        obs_freq=config.obs_freq,
        horizons=(config.target_horizon,),
        rebalance_freq=config.rebalance_freq,
        execution_mode=config.execution_mode,
        neutralization_modes=(config.neutralization_mode,),
        barra_columns=config.barra_columns,
        quantiles=(config.quantile_groups,),
        direction=1,
        min_stocks=config.min_stocks,
        rolling_window=config.rolling_window,
        recent_window=config.recent_window,
        cost_model=lab_mod.CostModel(
            buy_fee=config.buy_fee,
            sell_fee=config.sell_fee,
            stamp_duty=config.stamp_duty,
            slippage_bps=config.slippage_bps,
            short_borrow_annual=config.short_borrow_annual,
        ),
        universes=(config.universe,),
    )
    c = config.criteria
    crit = sel_mod.SelectionCriteria(
        allowed_categories=c.allowed_categories,
        max_per_category=c.max_per_category,
        min_valid_periods=c.min_valid_periods,
        min_coverage=c.min_coverage,
        min_mean_valid_stocks=c.min_mean_valid_stocks,
        min_abs_rank_ic=c.min_abs_rank_ic,
        min_rank_icir=c.min_rank_icir,
        min_positive_ratio=c.min_positive_ratio,
        min_nw_tstat=c.min_nw_tstat,
        min_monotonicity=c.min_monotonicity,
        min_long_net_ann_return=c.min_long_net_ann_return,
        min_long_net_sharpe=c.min_long_net_sharpe,
        min_yearly_positive_fraction=c.min_yearly_positive_fraction,
        min_yearly_rank_ic=c.min_yearly_rank_ic,
        min_recent_rank_ic=c.min_recent_rank_ic,
        min_recent_rank_icir=c.min_recent_rank_icir,
        max_long_turnover=c.max_long_turnover,
        require_complete_portfolio=c.require_complete_portfolio,
        max_cs_corr=c.max_cs_corr,
        max_ret_corr=c.max_ret_corr,
        min_corr_periods=c.min_corr_periods,
        enable_incremental_test=c.enable_incremental_test,
        min_incremental_ic=c.min_incremental_ic,
        min_incremental_icir=c.min_incremental_icir,
        min_incremental_nw_tstat=c.min_incremental_nw_tstat,
        max_selected=c.max_selected,
    )
    eng_cfg = sel_mod.SelectionConfig(
        lab_config=lab_cfg,
        target_horizon=config.target_horizon,
        universe=config.universe,
        neutralization_mode=config.neutralization_mode,
        quantile_groups=config.quantile_groups,
        criteria=crit,
        weighting_scheme=config.weighting_scheme,
        standardize_method=config.standardize_method,
        min_factor_availability=config.min_factor_availability,
        score_weights=config.score_weights,
        allow_short_embargo=config.allow_short_embargo,
    )

    exp_cols = [col for col in ("industry", "float_cap") if col in market_df.columns]
    for bc in config.barra_columns:
        if bc in market_df.columns and bc not in exp_cols:
            exp_cols.append(bc)
    exposures_df = market_df[["date", "stock_code", *exp_cols]].copy() if exp_cols else None
    universes = None
    if config.universe != "all_a" and pool_df is not None and not pool_df.empty:
        sub = pool_df[pool_df["pool"].astype(str).str.lower() == config.universe][["date", "stock_code"]].copy()
        sub["in_universe"] = 1
        universes = {config.universe: sub.drop_duplicates(subset=["date", "stock_code"])}
    all_dates = sorted(market_df["date"].astype(str).unique().tolist())
    cap_date = as_of_date or (all_dates[-1] if all_dates else None)
    snap = lab_mod.SnapshotMeta(
        as_of_date=cap_date,
        snapshot_version=config.snapshot_version,
        calendar_through=cap_date,
        price_through=cap_date,
        data_origin=config.data_origin,
    )
    return sel_mod, eng_cfg, {
        "exposures_df": exposures_df,
        "universes": universes,
        "snapshot_meta": snap,
    }


def _frozen_spec_to_dict(fs: Any) -> dict[str, Any]:
    return {
        "selected_factors": list(fs.selected_factors),
        "directions": {str(k): int(v) for k, v in fs.directions.items()},
        "weights": {str(k): float(v) for k, v in fs.weights.items()},
        "weighting_scheme": fs.weighting_scheme,
        "standardize_method": fs.standardize_method,
        "min_factor_availability": float(getattr(fs, "min_factor_availability", 0.5)),
        "target_horizon": int(fs.target_horizon),
        "universe": fs.universe,
        "neutralization_mode": fs.neutralization_mode,
        "selection_as_of": fs.selection_as_of,
        "train_range": list(fs.train_range),
        "val_range": list(fs.val_range) if fs.val_range else None,
        "config_digest": fs.config_digest,
        "data_version_digest": fs.data_version_digest,
        "spec_sha256": fs.spec_sha256,
        "is_empty": bool(fs.is_empty),
        "n_candidates_tested": int(fs.n_candidates_tested),
        "n_attempts": int(fs.n_attempts),
        "baseline_factors": list(fs.baseline_factors),
    }


def _dict_to_frozen_spec(sel_mod: Any, d: dict[str, Any]) -> Any:
    return sel_mod.FrozenSelectionSpec(
        selected_factors=tuple(d["selected_factors"]),
        directions={str(k): int(v) for k, v in (d["directions"] or {}).items()},
        weights={str(k): float(v) for k, v in (d["weights"] or {}).items()},
        weighting_scheme=str(d["weighting_scheme"]),
        standardize_method=str(d["standardize_method"]),
        target_horizon=int(d["target_horizon"]),
        universe=str(d["universe"]),
        neutralization_mode=str(d["neutralization_mode"]),
        selection_as_of=str(d["selection_as_of"]),
        train_range=tuple(d["train_range"]),
        val_range=tuple(d["val_range"]) if d.get("val_range") else None,
        config_digest=str(d["config_digest"]),
        data_version_digest=str(d["data_version_digest"]),
        spec_sha256=str(d["spec_sha256"]),
        is_empty=bool(d.get("is_empty", len(d["selected_factors"]) == 0)),
        n_candidates_tested=int(d.get("n_candidates_tested", 0)),
        n_attempts=int(d.get("n_attempts", 0)),
        baseline_factors=tuple(d.get("baseline_factors") or ()),
        min_factor_availability=float(d["min_factor_availability"]) if "min_factor_availability" in d else 0.5,
    )


def run_selection_fit(
    config: SelectionCLIConfig,
    factor_df_as_of: pd.DataFrame,
    market_df_as_of: pd.DataFrame,
    pool_df_as_of: pd.DataFrame | None,
    slice_meta: dict[str, Any],
) -> dict[str, Any]:
    """Run physically isolated factor selection on date <= selection_as_of ONLY."""
    if config.split is None:
        raise SelectionValidationError("固定窗口筛选必须提供 split 配置")
    split = config.split
    as_of = split.selection_as_of
    if not factor_df_as_of.empty and str(factor_df_as_of["date"].max()) > as_of:
        raise SelectionValidationError(f"物理隔离违规：拟合因子表包含超过 selection_as_of ({as_of}) 的日期")
    if not market_df_as_of.empty and str(market_df_as_of["date"].max()) > as_of:
        raise SelectionValidationError(f"物理隔离违规：拟合行情表包含超过 selection_as_of ({as_of}) 的日期")

    backends = discover_selection_backends()
    if backends["selection_engine_available"]:
        sel_mod, eng_cfg, extra_kw = _build_engine_selection_objects(config, market_df_as_of, pool_df_as_of, as_of_date=as_of)
        eng_split = sel_mod.SplitSpec(
            train_start=split.train_start,
            train_end=split.train_end,
            test_start=split.test_start,
            test_end=split.test_end,
            val_start=split.val_start,
            val_end=split.val_end,
            embargo_days=split.embargo_days,
        )
        ctx = slice_meta.get("_engine_context") or {}
        sel_res = sel_mod.run_selection(
            factor_df_as_of,
            market_df_as_of[["date", "stock_code", "adj_close", "listed"]].copy(),
            eng_split,
            eng_cfg,
            calendar=slice_meta.get("calendar_dates"),
            exposures_df=ctx.get("exposures_df") if ctx.get("exposures_df") is not None else extra_kw["exposures_df"],
            universes=ctx.get("universes") if ctx.get("universes") is not None else extra_kw["universes"],
            snapshot_meta=ctx.get("snapshot_meta") if ctx.get("snapshot_meta") is not None else extra_kw["snapshot_meta"],
            factor_categories=config.factor_categories or None,
            baseline_factors=config.baseline_factors,
            fixed_directions=config.fixed_directions or None,
            candidate_factors=config.candidate_factors or None,
        )
        spec_d = _frozen_spec_to_dict(sel_res.frozen_spec)
        warnings = list((sel_res.metadata or {}).get("warnings") or [])
        if not backends["data_layer_available"]:
            warnings.append("shared/factor_lab_data 尚未就绪，本次直接读取物理截断后的逻辑契约 CSV/Parquet 表。")
        return {
            "status": "empty_selection" if spec_d["is_empty"] else "selected",
            "backends": {
                "selection_engine": "shared_factor_selection_engine",
                "lab_engine": "shared_factor_lab_engine",
                "data_layer": "shared_factor_lab_data" if backends["data_layer_available"] else "logical_as_of_loader",
            },
            "frozen_spec": spec_d,
            "candidate_audit": _df_to_records(sel_res.candidate_audit),
            "cs_corr_matrix": sel_res.cs_corr_matrix,
            "ret_corr_matrix": sel_res.ret_corr_matrix,
            "incremental_log": _df_to_records(sel_res.incremental_log),
            "slice_meta": slice_meta,
            "warnings": warnings,
            "_engine_result": sel_res,
        }

    warnings: list[str] = []
    if not backends["selection_engine_available"]:
        warnings.append("shared/factor_selection_engine 尚未就绪，本次使用基于实机 factor_lab_engine 的冻结契约适配层执行筛选。")
    if not backends["data_layer_available"]:
        warnings.append("shared/factor_lab_data 尚未就绪，本次直接读取物理截断后的逻辑契约 CSV/Parquet 表。")

    all_in_data = sorted(factor_df_as_of["factor"].dropna().astype(str).unique().tolist())
    candidates = list(config.candidate_factors) if config.candidate_factors else all_in_data
    crit = config.criteria
    engine = _build_lab_engine(factor_df_as_of, market_df_as_of, pool_df_as_of, config, as_of_date=as_of)

    train_ic_series: dict[str, pd.Series] = {}
    audit_rows: list[dict[str, Any]] = []
    passed_threshold: list[dict[str, Any]] = []

    for attempt_idx, fname in enumerate(candidates, 1):
        cat = config.factor_categories.get(fname, "uncategorized")
        row: dict[str, Any] = {
            "factor_name": fname,
            "category": cat,
            "direction": config.fixed_directions.get(fname, 1),
            "status": "pending",
            "elimination_stage": "",
            "elimination_reason": "",
            "rank_order": None,
            "score": None,
            "cluster_id": None,
            "redundant_with": "",
            "attempt_index": attempt_idx,
            "total_candidates_tested": len(candidates),
            "train_valid_periods": 0,
            "train_mean_rank_ic": None,
            "train_rank_icir": None,
            "train_positive_ratio": None,
            "train_nw_tstat": None,
            "train_coverage": None,
            "train_monotonicity": None,
            "train_portfolio_status": None,
            "val_mean_rank_ic": None,
            "val_rank_icir": None,
            "resid_rank_ic": None,
        }

        if crit.allowed_categories is not None and cat not in crit.allowed_categories:
            row.update(status="eliminated", elimination_stage="category", elimination_reason=f"category_not_allowed:{cat}")
            audit_rows.append(row)
            continue

        if fname not in all_in_data:
            row.update(status="eliminated", elimination_stage="data", elimination_reason="factor_missing_in_train")
            audit_rows.append(row)
            continue

        # Step 1: evaluate raw direction on train_start..train_end to determine sign if not fixed
        lcfg_tr = _make_engine_lab_config(config, split.train_start, split.train_end, direction=config.fixed_directions.get(fname, 1))
        res_tr = engine.evaluate_factor(fname, lcfg_tr)
        pl_tr = res_tr.to_downstream_payload(universe=config.universe, mode=config.neutralization_mode, horizon=config.target_horizon)
        ic_s = pl_tr.get("ic_summary") or {}
        raw_ic = _safe_float(ic_s.get("mean_rank_ic"))

        direction = config.fixed_directions.get(fname)
        if direction is None:
            direction = -1 if (raw_ic is not None and raw_ic < 0) else 1
            if direction == -1:
                lcfg_tr = _make_engine_lab_config(config, split.train_start, split.train_end, direction=-1)
                res_tr = engine.evaluate_factor(fname, lcfg_tr)
                pl_tr = res_tr.to_downstream_payload(universe=config.universe, mode=config.neutralization_mode, horizon=config.target_horizon)
                ic_s = pl_tr.get("ic_summary") or {}
        row["direction"] = direction

        p_ic = pl_tr.get("period_ic")
        if isinstance(p_ic, pd.DataFrame) and not p_ic.empty:
            v_ic = p_ic[p_ic["status"] == "valid"].set_index("signal_date")["rank_ic"] * float(direction)
            train_ic_series[fname] = v_ic

        q_sum = (pl_tr.get("quantile_summary") or {}).get(config.quantile_groups) or {}
        p_status = (pl_tr.get("portfolio_status") or {}).get(config.quantile_groups) or q_sum.get("status") or "complete"
        mono = _safe_float((q_sum.get("monotonicity") or {}).get("gross_spearman"))

        n_val = int(ic_s.get("valid_periods", 0) or 0)
        mean_ic = _safe_float(ic_s.get("mean_rank_ic"))
        signed_ic = (mean_ic * direction) if mean_ic is not None else None
        icir = _safe_float(ic_s.get("rank_icir"))
        signed_icir = (icir * direction) if icir is not None else None
        pos_ratio = _safe_float(ic_s.get("rank_positive_ratio"))
        if direction == -1 and pos_ratio is not None:
            pos_ratio = 1.0 - pos_ratio
        nw_t = _safe_float(ic_s.get("nw_tstat"))
        signed_t = (nw_t * direction) if nw_t is not None else None
        cov = _safe_float(p_ic.loc[p_ic["status"] == "valid", "coverage"].mean()) if (isinstance(p_ic, pd.DataFrame) and not p_ic.empty and (p_ic["status"] == "valid").any()) else None

        row.update(
            train_valid_periods=n_val,
            train_mean_rank_ic=signed_ic,
            train_rank_icir=signed_icir,
            train_positive_ratio=pos_ratio,
            train_nw_tstat=signed_t,
            train_coverage=cov,
            train_monotonicity=mono,
            train_portfolio_status=p_status,
        )

        # Optional validation split diagnostics (strictly <= as_of)
        if split.val_start and split.val_end:
            lcfg_val = _make_engine_lab_config(config, split.val_start, split.val_end, direction=direction)
            res_val = engine.evaluate_factor(fname, lcfg_val)
            pl_val = res_val.to_downstream_payload(universe=config.universe, mode=config.neutralization_mode, horizon=config.target_horizon)
            v_sum = pl_val.get("ic_summary") or {}
            v_ic_m = _safe_float(v_sum.get("mean_rank_ic"))
            v_icir_m = _safe_float(v_sum.get("rank_icir"))
            row["val_mean_rank_ic"] = (v_ic_m * direction) if v_ic_m is not None else None
            row["val_rank_icir"] = (v_icir_m * direction) if v_icir_m is not None else None

        # Threshold checks
        reasons: list[str] = []
        if n_val < crit.min_valid_periods:
            reasons.append(f"min_valid_periods:{n_val}<{crit.min_valid_periods}")
        if crit.min_coverage is not None and (cov is None or cov < crit.min_coverage):
            reasons.append(f"min_coverage:{cov}")
        if crit.min_abs_rank_ic is not None and (signed_ic is None or abs(signed_ic) < crit.min_abs_rank_ic):
            reasons.append(f"min_abs_rank_ic:{signed_ic}")
        if crit.min_rank_icir is not None and (signed_icir is None or signed_icir < crit.min_rank_icir):
            reasons.append(f"min_rank_icir:{signed_icir}")
        if crit.min_positive_ratio is not None and (pos_ratio is None or pos_ratio < crit.min_positive_ratio):
            reasons.append(f"min_positive_ratio:{pos_ratio}")
        if crit.min_nw_tstat is not None and (signed_t is None or signed_t < crit.min_nw_tstat):
            reasons.append(f"min_nw_tstat:{signed_t}")
        if crit.min_monotonicity is not None and (mono is None or mono < crit.min_monotonicity):
            reasons.append(f"min_monotonicity:{mono}")
        if crit.require_complete_portfolio and p_status != "complete":
            reasons.append(f"incomplete_portfolio:{p_status}")

        if reasons:
            row.update(status="eliminated", elimination_stage="threshold", elimination_reason="; ".join(reasons))
        else:
            w_icir, w_ic, w_mono = config.score_weights
            score = (
                w_icir * (signed_icir or 0.0)
                + w_ic * abs(signed_ic or 0.0) * 10.0
                + w_mono * (mono if mono is not None else 0.0)
            )
            row["score"] = float(score)
            passed_threshold.append(row)
        audit_rows.append(row)

    # Deterministic sort of threshold-passing candidates
    passed_threshold.sort(key=lambda r: (-(r["score"] or 0.0), r["factor_name"]))
    for r_idx, r in enumerate(passed_threshold, 1):
        r["rank_order"] = r_idx

    # Train-only correlation matrices
    cs_corr_df = _compute_cs_corr_matrix(factor_df_as_of, candidates, split.train_start, split.train_end)
    ret_corr_df = pd.DataFrame(np.nan, index=candidates, columns=candidates, dtype=float)
    for f1 in candidates:
        ret_corr_df.loc[f1, f1] = 1.0
    for i, f1 in enumerate(candidates):
        for f2 in candidates[i + 1:]:
            if f1 in train_ic_series and f2 in train_ic_series:
                joined = pd.concat([train_ic_series[f1].rename("a"), train_ic_series[f2].rename("b")], axis=1).dropna()
                if len(joined) >= crit.min_corr_periods and joined["a"].nunique() >= 2 and joined["b"].nunique() >= 2:
                    c = float(joined["a"].corr(joined["b"]))
                    if np.isfinite(c):
                        ret_corr_df.loc[f1, f2] = c
                        ret_corr_df.loc[f2, f1] = c

    # Deduplication & category cap & baseline incremental test
    selected_rows: list[dict[str, Any]] = []
    cat_counts: dict[str, int] = {}
    incremental_log: list[dict[str, Any]] = []
    active_basis = list(config.baseline_factors)

    for row in passed_threshold:
        fname = row["factor_name"]
        cat = row["category"]

        # Redundancy against already selected + baseline factors
        redundant_target = None
        for peer in [*active_basis, *[r["factor_name"] for r in selected_rows]]:
            if peer == fname:
                continue
            cs_c = _safe_float(cs_corr_df.loc[fname, peer]) if (fname in cs_corr_df.index and peer in cs_corr_df.columns) else None
            rt_c = _safe_float(ret_corr_df.loc[fname, peer]) if (fname in ret_corr_df.index and peer in ret_corr_df.columns) else None
            if crit.max_cs_corr is not None and cs_c is not None and abs(cs_c) > crit.max_cs_corr:
                redundant_target = f"{peer}(cs_corr={cs_c:.3f})"
                break
            if crit.max_ret_corr is not None and rt_c is not None and abs(rt_c) > crit.max_ret_corr:
                redundant_target = f"{peer}(ret_corr={rt_c:.3f})"
                break
        if redundant_target is not None:
            row.update(status="eliminated", elimination_stage="redundancy", elimination_reason=f"redundant_with:{redundant_target}", redundant_with=redundant_target)
            continue

        if crit.max_per_category is not None and cat_counts.get(cat, 0) >= crit.max_per_category:
            row.update(status="eliminated", elimination_stage="category_cap", elimination_reason=f"max_per_category:{cat}>={crit.max_per_category}")
            continue

        # Stepwise incremental test against baseline_factors / already selected
        if crit.enable_incremental_test and (active_basis or selected_rows):
            peers = [p for p in [*active_basis, *[r["factor_name"] for r in selected_rows]] if p != fname and p in train_ic_series]
            max_abs_c = 0.0
            for p in peers:
                c_val = _safe_float(cs_corr_df.loc[fname, p]) if (fname in cs_corr_df.index and p in cs_corr_df.columns) else 0.0
                max_abs_c = max(max_abs_c, abs(c_val or 0.0))
            # Approximate orthogonalized incremental IC = signed_ic * sqrt(1 - max_corr^2)
            resid_ic = (row["train_mean_rank_ic"] or 0.0) * float(np.sqrt(max(0.0, 1.0 - max_abs_c ** 2)))
            row["resid_rank_ic"] = resid_ic
            passed_inc = crit.min_incremental_ic is None or resid_ic >= crit.min_incremental_ic
            incremental_log.append({
                "factor_name": fname,
                "basis_factors": ",".join(peers),
                "max_abs_cs_corr": max_abs_c,
                "resid_rank_ic": resid_ic,
                "threshold_min_incremental_ic": crit.min_incremental_ic,
                "passed": passed_inc,
            })
            if not passed_inc:
                row.update(status="eliminated", elimination_stage="incremental", elimination_reason=f"min_incremental_ic:{resid_ic:.4f}<{crit.min_incremental_ic}")
                continue

        if crit.max_selected is not None and len(selected_rows) >= crit.max_selected:
            row.update(status="eliminated", elimination_stage="max_selected", elimination_reason=f"exceeded_max_selected:{crit.max_selected}")
            continue

        row["status"] = "selected"
        cat_counts[cat] = cat_counts.get(cat, 0) + 1
        selected_rows.append(row)

    # Compute frozen weights strictly from train metrics
    selected_names = [r["factor_name"] for r in selected_rows]
    directions = {r["factor_name"]: int(r["direction"]) for r in selected_rows}
    weights: dict[str, float] = {}
    if selected_rows:
        if config.weighting_scheme == "equal":
            raw_w = {r["factor_name"]: 1.0 for r in selected_rows}
        elif config.weighting_scheme == "ic":
            raw_w = {r["factor_name"]: max(1e-6, abs(r["train_mean_rank_ic"] or 0.0)) for r in selected_rows}
        else:
            raw_w = {r["factor_name"]: max(1e-6, abs(r["train_rank_icir"] or 0.0)) for r in selected_rows}
        total_w = sum(raw_w.values())
        weights = {k: v / total_w for k, v in raw_w.items()}

    frozen_spec: dict[str, Any] = {
        "selected_factors": selected_names,
        "directions": directions,
        "weights": weights,
        "weighting_scheme": config.weighting_scheme,
        "standardize_method": config.standardize_method,
        "target_horizon": config.target_horizon,
        "universe": config.universe,
        "neutralization_mode": config.neutralization_mode,
        "selection_as_of": as_of,
        "train_range": [split.train_start, split.train_end],
        "val_range": [split.val_start, split.val_end] if split.val_start and split.val_end else None,
        "config_digest": config.config_digest(),
        "data_version_digest": slice_meta["data_version_digest"],
        "is_empty": len(selected_names) == 0,
        "n_candidates_tested": len(candidates),
        "n_attempts": len(candidates),
        "baseline_factors": list(config.baseline_factors),
    }
    frozen_spec["spec_sha256"] = compute_frozen_spec_sha256(frozen_spec)

    if frozen_spec["is_empty"]:
        warnings.append("筛选结果为空（empty_selection）：所有候选因子均未通过当前阈值/去冗余/增量条件，不自动降低门槛。")

    return {
        "status": "empty_selection" if frozen_spec["is_empty"] else "selected",
        "backends": {
            "selection_engine": "shared_factor_selection_engine" if backends["selection_engine_available"] else "lab_engine_contract_adapter",
            "lab_engine": "shared_factor_lab_engine" if backends["lab_engine_available"] else "unavailable",
            "data_layer": "shared_factor_lab_data" if backends["data_layer_available"] else "logical_as_of_loader",
        },
        "frozen_spec": frozen_spec,
        "candidate_audit": audit_rows,
        "cs_corr_matrix": cs_corr_df,
        "ret_corr_matrix": ret_corr_df,
        "incremental_log": incremental_log,
        "slice_meta": slice_meta,
        "warnings": warnings,
    }


def run_frozen_oos_evaluation(
    frozen_spec: dict[str, Any],
    config: SelectionCLIConfig,
    factor_df_oos: pd.DataFrame,
    market_df_oos: pd.DataFrame,
    pool_df_oos: pd.DataFrame | None,
    *,
    eval_start: str,
    eval_end: str,
    all_candidates: list[str] | None = None,
    all_candidate_directions: dict[str, int] | None = None,
    oos_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate an immutable FrozenSelectionSpec strictly on independent OOS [eval_start, eval_end]."""
    backends = discover_selection_backends()
    if backends["selection_engine_available"]:
        sel_mod, eng_cfg, extra_kw = _build_engine_selection_objects(config, market_df_oos, pool_df_oos, as_of_date=eval_end)
        fs = _dict_to_frozen_spec(sel_mod, frozen_spec)
        ctx = (oos_meta or {}).get("_engine_context") or {}
        oos_res = sel_mod.evaluate_frozen_selection(
            fs,
            factor_df_oos,
            market_df_oos[["date", "stock_code", "adj_close", "listed"]].copy(),
            eval_start=eval_start,
            eval_end=eval_end,
            config=eng_cfg,
            exposures_df=ctx.get("exposures_df") if ctx.get("exposures_df") is not None else extra_kw["exposures_df"],
            universes=ctx.get("universes") if ctx.get("universes") is not None else extra_kw["universes"],
            snapshot_meta=ctx.get("snapshot_meta") if ctx.get("snapshot_meta") is not None else extra_kw["snapshot_meta"],
            all_candidate_directions=all_candidate_directions,
            enforce_embargo_days=0,
        )
        return {
            "status": oos_res.status,
            "eval_range": list(oos_res.eval_range),
            "comparison_table": _df_to_records(oos_res.comparison_table),
            "per_factor_oos": _df_to_records(oos_res.per_factor_oos),
            "coverage_log": _df_to_records(oos_res.composite_coverage_log),
            "warnings": list(oos_res.warnings or []),
            "_engine_result": oos_res,
        }

    if frozen_spec.get("is_empty") or not frozen_spec.get("selected_factors"):
        return {
            "status": "empty_selection",
            "eval_range": [eval_start, eval_end],
            "comparison_table": [],
            "per_factor_oos": [],
            "coverage_log": [],
            "warnings": ["冻结规范为空（empty_selection），样本外无可选组合可评估。"],
        }

    sel_factors = list(frozen_spec["selected_factors"])
    dirs = {str(k): int(v) for k, v in frozen_spec["directions"].items()}
    wts = {str(k): float(v) for k, v in frozen_spec["weights"].items()}
    eq_wts = {f: 1.0 / len(sel_factors) for f in sel_factors}

    comp_weighted, cov_w = _build_composite_factor_df(
        factor_df_oos, sel_factors, dirs, wts,
        standardize_method=frozen_spec["standardize_method"],
        min_factor_availability=config.min_factor_availability,
        composite_name="selected_weighted",
    )
    comp_eq, _ = _build_composite_factor_df(
        factor_df_oos, sel_factors, dirs, eq_wts,
        standardize_method=frozen_spec["standardize_method"],
        min_factor_availability=config.min_factor_availability,
        composite_name="selected_equal_weight",
    )
    raw_all_list = all_candidates or sorted(factor_df_oos["factor"].dropna().astype(str).unique().tolist())
    raw_all_dirs = {f: dirs.get(f, 1) for f in raw_all_list}
    raw_all_wts = {f: 1.0 / len(raw_all_list) for f in raw_all_list} if raw_all_list else {}
    comp_raw_all, _ = _build_composite_factor_df(
        factor_df_oos, raw_all_list, raw_all_dirs, raw_all_wts,
        standardize_method=frozen_spec["standardize_method"],
        min_factor_availability=config.min_factor_availability,
        composite_name="raw_all_candidates",
    )

    frames = [factor_df_oos, comp_weighted, comp_eq, comp_raw_all]
    baseline_list = list(frozen_spec.get("baseline_factors") or [])
    if baseline_list:
        b_dirs = {f: dirs.get(f, 1) for f in baseline_list}
        b_wts = {f: 1.0 / len(baseline_list) for f in baseline_list}
        comp_base, _ = _build_composite_factor_df(
            factor_df_oos, baseline_list, b_dirs, b_wts,
            standardize_method=frozen_spec["standardize_method"],
            min_factor_availability=config.min_factor_availability,
            composite_name="baseline_composite",
        )
        frames.append(comp_base)

    combined_f = pd.concat([df for df in frames if not df.empty], ignore_index=True)
    engine = _build_lab_engine(combined_f, market_df_oos, pool_df_oos, config, as_of_date=None)

    def _eval_one(name: str, direction: int = 1) -> dict[str, Any]:
        lcfg = _make_engine_lab_config(config, eval_start, eval_end, direction=direction)
        res = engine.evaluate_factor(name, lcfg)
        pl = res.to_downstream_payload(universe=config.universe, mode=config.neutralization_mode, horizon=config.target_horizon)
        ic_s = pl.get("ic_summary") or {}
        q_sum = (pl.get("quantile_summary") or {}).get(config.quantile_groups) or {}
        p_sum = q_sum.get("portfolio_summary") or {}
        p_status = (pl.get("portfolio_status") or {}).get(config.quantile_groups) or q_sum.get("status") or "complete"
        return {
            "strategy": name,
            "portfolio_status": p_status,
            "valid_periods": int(ic_s.get("valid_periods", 0) or 0),
            "mean_rank_ic": _safe_float(ic_s.get("mean_rank_ic")),
            "rank_icir": _safe_float(ic_s.get("rank_icir")),
            "positive_ratio": _safe_float(ic_s.get("rank_positive_ratio")),
            "nw_tstat": _safe_float(ic_s.get("nw_tstat")),
            "long_net_total_return": _safe_float((p_sum.get("long_net") or {}).get("total_return")),
            "ls_net_total_return": _safe_float((p_sum.get("long_short_net") or {}).get("total_return")),
            "monotonicity": _safe_float((q_sum.get("monotonicity") or {}).get("gross_spearman")),
        }

    comparison_rows = [_eval_one("selected_weighted"), _eval_one("selected_equal_weight"), _eval_one("raw_all_candidates")]
    if baseline_list:
        comparison_rows.append(_eval_one("baseline_composite"))

    per_factor_rows = []
    for f in sel_factors:
        r = _eval_one(f, direction=dirs.get(f, 1))
        r["factor_name"] = f
        r["direction"] = dirs.get(f, 1)
        r["weight"] = wts.get(f, 0.0)
        per_factor_rows.append(r)

    status = "evaluated" if any(r["valid_periods"] > 0 for r in comparison_rows) else "no_result"
    return {
        "status": status,
        "eval_range": [eval_start, eval_end],
        "comparison_table": comparison_rows,
        "per_factor_oos": per_factor_rows,
        "coverage_log": cov_w,
        "warnings": [],
    }


def export_downstream_rules_dict(selection_result: dict[str, Any], oos_result: dict[str, Any] | None = None) -> dict[str, Any]:
    """Export frozen downstream rules for factor-synthesis, factor-screening, and backtesting."""
    if selection_result.get("_engine_result") is not None:
        sel_mod = _import_shared("factor_selection_engine")
        eng_oos = oos_result.get("_engine_result") if isinstance(oos_result, dict) else None
        return sel_mod.export_downstream_rules(selection_result["_engine_result"], eng_oos)

    spec = selection_result["frozen_spec"]
    audit = selection_result["candidate_audit"]
    selected_set = set(spec["selected_factors"])
    oos_by_f = {r["factor_name"]: r for r in (oos_result.get("per_factor_oos") or [])} if oos_result else {}

    elim_breakdown: dict[str, int] = {}
    for row in audit:
        if row["status"] == "eliminated":
            stage = row.get("elimination_stage") or "unknown"
            elim_breakdown[stage] = elim_breakdown.get(stage, 0) + 1

    screening_rules = []
    for row in audit:
        fname = row["factor_name"]
        if fname not in selected_set:
            continue
        oos_r = oos_by_f.get(fname) or {}
        screening_rules.append({
            "factor": fname,
            "category": row.get("category"),
            "direction": "descending" if spec["directions"].get(fname, 1) == 1 else "ascending",
            "weight": spec["weights"].get(fname, 0.0),
            "train_mean_rank_ic": row.get("train_mean_rank_ic"),
            "train_rank_icir": row.get("train_rank_icir"),
            "oos_mean_rank_ic": oos_r.get("mean_rank_ic"),
            "oos_rank_icir": oos_r.get("rank_icir"),
        })

    return {
        "frozen_spec": spec,
        "synthesis_recipe": {
            "factors": list(spec["selected_factors"]),
            "directions": {k: ("descending" if v == 1 else "ascending") for k, v in spec["directions"].items()},
            "weights": dict(spec["weights"]),
            "weighting_scheme": spec["weighting_scheme"],
            "standardize_method": spec["standardize_method"],
            "neutralization_mode": spec["neutralization_mode"],
            "missing_policy": "no_silent_zero_imputation; require min_factor_availability across selected factors",
        },
        "screening_rules": screening_rules,
        "feature_transform_limitations": [
            f"截面标准化方式为 {spec['standardize_method']}，不进行静默 0 填充，缺因子个股按 min_factor_availability 剔除并在 coverage_log 披露。",
            "方向与权重完全在 selection_as_of 之前冻结，样本外及下游复算禁止回看未来数据。",
            "本导出规则仅反映历史统计筛选结果，不包含停牌、涨跌停、流动性冲击或实盘成交保证。",
        ],
        "audit_summary": {
            "n_candidates_tested": spec["n_candidates_tested"],
            "n_selected": len(spec["selected_factors"]),
            "n_eliminated": sum(elim_breakdown.values()),
            "n_attempts": spec["n_attempts"],
            "elimination_breakdown": elim_breakdown,
        },
    }


def run_rolling_selection_pipeline(
    config: SelectionCLIConfig,
    factor_path: Path | None,
    market_path: Path | None,
    *,
    pool_path: Path | None = None,
    data_spec_path: Path | None = None,
) -> dict[str, Any]:
    """Run rolling-window selection where each window physically slices to its own train_end."""
    if config.rolling is None:
        raise SelectionValidationError("滚动筛选必须提供 rolling 配置")
    roll = config.rolling
    # Read ONLY unique calendar dates first to plan window boundaries (zero stats computed!)
    _, m_dates_only, _, _ = load_physically_sliced_inputs(
        factor_path, market_path, pool_path=pool_path, data_spec_path=data_spec_path
    )
    all_dates = sorted(m_dates_only["date"].astype(str).unique().tolist())
    n_dates = len(all_dates)
    windows_out: list[dict[str, Any]] = []
    roster_counts: dict[str, int] = {}
    window_summary_rows: list[dict[str, Any]] = []

    idx = 0
    w_id = 0
    while True:
        tr_start_idx = 0 if roll.expanding else idx
        tr_end_idx = idx + roll.train_window_days - 1
        te_start_idx = tr_end_idx + roll.embargo_days + 1
        te_end_idx = te_start_idx + roll.test_window_days - 1
        if te_end_idx >= n_dates:
            break
        w_id += 1
        from selection_schema import SplitCLISpec
        w_split = SplitCLISpec(
            train_start=all_dates[tr_start_idx],
            train_end=all_dates[tr_end_idx],
            test_start=all_dates[te_start_idx],
            test_end=all_dates[te_end_idx],
            embargo_days=roll.embargo_days,
        )
        w_cfg = SelectionCLIConfig.from_dict({**config.to_dict(), "split": {
            "train_start": w_split.train_start, "train_end": w_split.train_end,
            "test_start": w_split.test_start, "test_end": w_split.test_end,
            "embargo_days": w_split.embargo_days,
        }})
        # Physically slice to train_end for fitting!
        f_tr, m_tr, p_tr, s_meta = load_physically_sliced_inputs(
            factor_path, market_path, as_of_date=w_split.train_end, pool_path=pool_path, data_spec_path=data_spec_path
        )
        sel_res = run_selection_fit(w_cfg, f_tr, m_tr, p_tr, s_meta)
        # Load OOS window independently after freeze!
        f_te, m_te, p_te, _ = load_physically_sliced_inputs(
            factor_path, market_path, min_date=w_split.test_start, as_of_date=w_split.test_end,
            pool_path=pool_path, data_spec_path=data_spec_path
        )
        oos_res = run_frozen_oos_evaluation(
            sel_res["frozen_spec"], w_cfg, f_te, m_te, p_te,
            eval_start=w_split.test_start, eval_end=w_split.test_end,
            all_candidates=list(config.candidate_factors) or None,
        )
        for f in sel_res["frozen_spec"]["selected_factors"]:
            roster_counts[f] = roster_counts.get(f, 0) + 1
        sw_row = next(
            (r for r in oos_res["comparison_table"] if r.get("portfolio", r.get("strategy")) == "selected_weighted"),
            {},
        )
        window_summary_rows.append({
            "window_id": w_id,
            "train_start": w_split.train_start,
            "train_end": w_split.train_end,
            "test_start": w_split.test_start,
            "test_end": w_split.test_end,
            "n_selected": len(sel_res["frozen_spec"]["selected_factors"]),
            "selected_factors": ",".join(sel_res["frozen_spec"]["selected_factors"]),
            "spec_sha256": sel_res["frozen_spec"]["spec_sha256"],
            "oos_status": oos_res["status"],
            "oos_mean_rank_ic": sw_row.get("mean_rank_ic"),
            "oos_rank_icir": sw_row.get("rank_icir"),
            "oos_ls_net_return": sw_row.get("ls_net_total_return"),
        })
        windows_out.append({"window_id": w_id, "selection": sel_res, "oos": oos_res})
        idx += roll.step_days

    roster_stability = [
        {"factor_name": f, "selected_windows": cnt, "total_windows": len(windows_out), "selection_frequency": cnt / max(1, len(windows_out))}
        for f, cnt in sorted(roster_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    valid_oos_ics = [r["oos_mean_rank_ic"] for r in window_summary_rows if r.get("oos_mean_rank_ic") is not None]
    return {
        "mode": "rolling",
        "status": "evaluated" if windows_out else "no_result",
        "n_windows": len(windows_out),
        "window_summary": window_summary_rows,
        "roster_stability": roster_stability,
        "stitched_oos_summary": {
            "n_windows": len(windows_out),
            "valid_oos_windows": len(valid_oos_ics),
            "mean_window_oos_ic": float(np.mean(valid_oos_ics)) if valid_oos_ics else None,
        },
        "windows": windows_out,
        "warnings": [] if windows_out else ["样本日期不足以生成任何完整的滚动训练+隔离+测试窗口。"],
    }
