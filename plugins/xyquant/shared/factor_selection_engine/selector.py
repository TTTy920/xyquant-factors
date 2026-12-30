"""Core single-window factor selection pipeline with physical as-of isolation and full candidate audit."""
from __future__ import annotations

from dataclasses import dataclass, replace
import math
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from ..factor_lab_engine import (
    FactorLabEngine,
    SnapshotMeta,
    build_horizon_schedule,
    neutralize_panel,
    select_observation_dates,
)
from .contracts import (
    FrozenSelectionSpec,
    SelectionConfig,
    SelectionContractError,
    SplitSpec,
    build_frozen_spec,
    compute_data_version_digest,
)
from .correlation import (
    cluster_and_deduplicate,
    compute_cross_section_corr_matrix,
    compute_factor_return_corr_matrix,
    run_stepwise_incremental_test,
)
from .isolation import slice_as_of, validate_split_isolation


@dataclass
class SelectionResult:
    """Complete output of a physically isolated single-window factor selection run."""

    frozen_spec: FrozenSelectionSpec
    candidate_audit: pd.DataFrame
    cs_corr_matrix: pd.DataFrame
    ret_corr_matrix: pd.DataFrame
    clusters: dict[int, list[str]]
    incremental_log: pd.DataFrame
    metadata: dict[str, Any]
    all_candidate_directions: dict[str, int]


def _directed_ic_metrics(ic_res: Any, direction: int) -> dict[str, Any]:
    """Adjust raw IC stats by fixed direction (+1 or -1)."""
    s = ic_res.summary
    d = float(direction)
    p_df = ic_res.period_df
    valid_p = p_df.loc[p_df["status"] == "valid"] if not p_df.empty else p_df

    dir_pos_ratio = None
    if not valid_p.empty:
        dir_vals = valid_p["rank_ic"].astype(float).to_numpy() * d
        dir_pos_ratio = float((dir_vals > 0.0).mean())

    yr_df = ic_res.yearly_stability
    yr_pos_frac = None
    yr_min_ic = None
    if not yr_df.empty:
        yr_valid = yr_df.loc[yr_df["valid_periods"] > 0, "mean_rank_ic"].dropna().astype(float) * d
        if not yr_valid.empty:
            yr_pos_frac = float((yr_valid > 0.0).mean())
            yr_min_ic = float(yr_valid.min())

    rec = ic_res.recent_stability
    rec_ic = float(rec["mean_rank_ic"]) * d if rec.get("mean_rank_ic") is not None else None
    rec_icir = float(rec["rank_icir"]) * d if rec.get("rank_icir") is not None else None

    return {
        "valid_periods": int(s["valid_periods"]),
        "mean_coverage": s["mean_coverage"],
        "mean_valid_stocks": s["mean_valid_stocks"],
        "directed_rank_ic": float(s["mean_rank_ic"]) * d if s["mean_rank_ic"] is not None else None,
        "directed_rank_icir": float(s["rank_icir"]) * d if s["rank_icir"] is not None else None,
        "directed_positive_ratio": dir_pos_ratio,
        "directed_nw_tstat": float(s["nw_tstat"]) * d if s["nw_tstat"] is not None else None,
        "yearly_positive_fraction": yr_pos_frac,
        "yearly_min_rank_ic": yr_min_ic,
        "recent_rank_ic": rec_ic,
        "recent_rank_icir": rec_icir,
    }


def _extract_portfolio_metrics(slice_res: Any, q_groups: int) -> dict[str, Any]:
    if q_groups not in slice_res.quantiles:
        return {
            "portfolio_status": "not_computed",
            "monotonicity": None,
            "long_net_ann_return": None,
            "long_net_sharpe": None,
            "long_turnover": None,
        }
    q_res = slice_res.quantiles[q_groups]
    long_net = q_res.portfolio_summary.get("long_net", {})
    long_to = None
    if not q_res.group_summary.empty:
        top_row = q_res.group_summary.loc[q_res.group_summary["group"] == q_groups]
        if not top_row.empty:
            val = top_row["mean_rebalance_one_way_turnover"].iloc[0]
            long_to = float(val) if pd.notna(val) and math.isfinite(float(val)) else None
    return {
        "portfolio_status": q_res.status,
        "monotonicity": q_res.monotonicity.get("gross_spearman"),
        "long_net_ann_return": long_net.get("annual_return"),
        "long_net_sharpe": long_net.get("sharpe"),
        "long_turnover": long_to,
    }


def _compute_weights(
    selected: Sequence[str],
    metrics_by_factor: Mapping[str, Mapping[str, Any]],
    scheme: str,
) -> dict[str, float]:
    if not selected:
        return {}
    if scheme == "equal":
        w = 1.0 / len(selected)
        return {f: w for f in selected}
    key = "directed_rank_icir" if scheme == "icir" else "directed_rank_ic"
    raw = []
    for f in selected:
        v = metrics_by_factor[f].get(key)
        raw.append(max(0.0, float(v)) if (v is not None and math.isfinite(float(v))) else 0.0)
    total = sum(raw)
    if total <= 0.0:
        w = 1.0 / len(selected)
        return {f: w for f in selected}
    return {f: r / total for f, r in zip(selected, raw)}


def run_selection(
    factor_df: pd.DataFrame,
    market_df: pd.DataFrame,
    split: SplitSpec,
    config: SelectionConfig,
    *,
    calendar: Sequence[str] | None = None,
    exposures_df: pd.DataFrame | None = None,
    universes: Mapping[str, Sequence[str] | pd.DataFrame] | None = None,
    benchmark_df: pd.DataFrame | None = None,
    snapshot_meta: SnapshotMeta | None = None,
    authorized_codes: Sequence[str] | None = None,
    factor_categories: Mapping[str, str] | None = None,
    baseline_factors: Sequence[str] = (),
    fixed_directions: Mapping[str, int] | None = None,
    candidate_factors: Sequence[str] | None = None,
) -> SelectionResult:
    """Run physically isolated factor selection on train (and optional val) and freeze FrozenSelectionSpec."""
    # 1. Validate calendar and split isolation
    cal_full = list(calendar) if calendar is not None else sorted(market_df["date"].astype(str).unique().tolist())
    split_warnings = validate_split_isolation(
        cal_full,
        split,
        target_horizon=config.target_horizon,
        allow_short_embargo=config.allow_short_embargo,
    )

    # 2. Physical as-of slicing for train (NEVER sees val or test!)
    train_bundle = slice_as_of(
        split.train_end,
        factor_df,
        market_df,
        calendar=calendar,
        exposures_df=exposures_df,
        universes=universes,
        benchmark_df=benchmark_df,
        snapshot_meta=snapshot_meta,
        barra_columns=config.lab_config.barra_columns,
    )
    train_engine = FactorLabEngine(
        train_bundle["factor_df"],
        train_bundle["market_df"],
        calendar=train_bundle["calendar"],
        exposures_df=train_bundle["exposures_df"],
        universes=train_bundle["universes"],
        benchmark_df=train_bundle["benchmark_df"],
        snapshot_meta=train_bundle["snapshot_meta"],
        authorized_codes=authorized_codes,
    )

    # Optional physical as-of slicing for validation (NEVER sees test!)
    val_engine: FactorLabEngine | None = None
    val_bundle: dict[str, Any] | None = None
    if split.val_start is not None and split.val_end is not None:
        val_bundle = slice_as_of(
            split.val_end,
            factor_df,
            market_df,
            calendar=calendar,
            exposures_df=exposures_df,
            universes=universes,
            benchmark_df=benchmark_df,
            snapshot_meta=snapshot_meta,
            barra_columns=config.lab_config.barra_columns,
        )
        val_engine = FactorLabEngine(
            val_bundle["factor_df"],
            val_bundle["market_df"],
            calendar=val_bundle["calendar"],
            exposures_df=val_bundle["exposures_df"],
            universes=val_bundle["universes"],
            benchmark_df=val_bundle["benchmark_df"],
            snapshot_meta=val_bundle["snapshot_meta"],
            authorized_codes=authorized_codes,
        )

    # 3. Canonical sorted candidate list (guarantees order & sharding invariance)
    baselines_sorted = sorted(set(str(b) for b in baseline_factors))
    if candidate_factors is not None:
        candidates = sorted(set(str(f) for f in candidate_factors) - set(baselines_sorted))
    else:
        candidates = sorted(set(train_engine.available_factors) - set(baselines_sorted))

    crit = config.criteria
    cat_map = {str(k): str(v) for k, v in (factor_categories or {}).items()}
    fixed_dir_map = {str(k): int(v) for k, v in (fixed_directions or {}).items()}
    for fname, dval in fixed_dir_map.items():
        if dval not in (1, -1):
            raise SelectionContractError(f"fixed_directions[{fname!r}] must be +1 or -1")

    train_ic_cfg = replace(
        config.lab_config,
        start=split.train_start,
        end=split.train_end,
        horizons=(config.target_horizon,),
        neutralization_modes=(config.neutralization_mode,),
        universes=(config.universe,),
        quantiles=(),
        direction=1,
        include_legacy_rankic=False,
    )

    audit_records: dict[str, dict[str, Any]] = {}
    train_metrics_map: dict[str, dict[str, Any]] = {}
    train_ic_series_map: dict[str, pd.Series] = {}
    all_candidate_directions: dict[str, int] = {}
    n_attempts = 0

    # Evaluate baseline factors on train first (for direction + correlation/orthogonalization controls)
    baseline_directions: dict[str, int] = {}
    for b in baselines_sorted:
        if b not in train_engine.available_factors:
            raise SelectionContractError(f"Baseline factor {b!r} not found in training data")
        b_res = train_engine.evaluate_factor(b, train_ic_cfg).get(config.universe, config.neutralization_mode)
        b_ic = b_res.ic_by_horizon[config.target_horizon]
        if b in fixed_dir_map:
            b_dir = fixed_dir_map[b]
        else:
            m_ic = b_ic.summary["mean_rank_ic"]
            b_dir = 1 if (m_ic is None or m_ic >= 0.0) else -1
        baseline_directions[b] = b_dir
        valid_b = b_ic.period_df.loc[b_ic.period_df["status"] == "valid"]
        train_ic_series_map[b] = pd.Series(
            valid_b["rank_ic"].astype(float).to_numpy() * float(b_dir),
            index=valid_b["signal_date"].tolist(),
            dtype=float,
        )

    # 4. Stage 1: Category + Single-factor train screening + optional validation confirmation
    stage1_survivors: list[str] = []
    for attempt_idx, fname in enumerate(candidates, start=1):
        n_attempts += 1
        cat = cat_map.get(fname, "uncategorized")
        rec: dict[str, Any] = {
            "factor_name": fname,
            "category": cat,
            "direction": None,
            "status": "eliminated",
            "elimination_stage": "",
            "elimination_reason": "",
            "rank_order": None,
            "score": None,
            "cluster_id": None,
            "redundant_with": "",
            "attempt_index": attempt_idx,
            "total_candidates_tested": len(candidates),
            "resid_rank_ic": None,
            "resid_rank_icir": None,
            "resid_nw_tstat": None,
        }

        if crit.allowed_categories is not None and cat not in crit.allowed_categories:
            rec["elimination_stage"] = "category"
            rec["elimination_reason"] = f"category_not_allowed({cat})"
            audit_records[fname] = rec
            continue

        if fname not in train_engine.available_factors:
            rec["elimination_stage"] = "data"
            rec["elimination_reason"] = "factor_missing_in_train"
            audit_records[fname] = rec
            continue

        # Pass 1: determine fixed direction strictly on train
        ic_only_res = train_engine.evaluate_factor(fname, train_ic_cfg).get(config.universe, config.neutralization_mode)
        ic_h = ic_only_res.ic_by_horizon[config.target_horizon]
        raw_mean_ic = ic_h.summary["mean_rank_ic"]

        if fname in fixed_dir_map:
            direction = fixed_dir_map[fname]
        elif raw_mean_ic is None or not math.isfinite(float(raw_mean_ic)) or float(raw_mean_ic) == 0.0:
            rec["elimination_stage"] = "train_screen"
            rec["elimination_reason"] = "undefined_or_zero_train_ic"
            audit_records[fname] = rec
            continue
        else:
            direction = 1 if float(raw_mean_ic) > 0.0 else -1

        rec["direction"] = direction
        all_candidate_directions[fname] = direction

        # Pass 2: full train evaluation with fixed direction (including quantile layering)
        q_tuple = (config.quantile_groups,) if config.lab_config.quantiles else ()
        train_full_cfg = replace(train_ic_cfg, quantiles=q_tuple, direction=direction)
        full_slice = train_engine.evaluate_factor(fname, train_full_cfg).get(config.universe, config.neutralization_mode)
        ic_full = full_slice.ic_by_horizon[config.target_horizon]
        t_ic = _directed_ic_metrics(ic_full, direction)
        t_port = _extract_portfolio_metrics(full_slice, config.quantile_groups)
        merged_t = {**t_ic, **t_port}
        train_metrics_map[fname] = merged_t

        valid_p = ic_full.period_df.loc[ic_full.period_df["status"] == "valid"]
        train_ic_series_map[fname] = pd.Series(
            valid_p["rank_ic"].astype(float).to_numpy() * float(direction),
            index=valid_p["signal_date"].tolist(),
            dtype=float,
        )

        for k, v in merged_t.items():
            rec[f"train_{k}"] = v

        # Check all single-factor screening criteria
        reasons: list[str] = []
        if t_ic["valid_periods"] < crit.min_valid_periods:
            reasons.append(f"valid_periods({t_ic['valid_periods']}<{crit.min_valid_periods})")
        if crit.min_coverage is not None and (t_ic["mean_coverage"] is None or t_ic["mean_coverage"] < crit.min_coverage):
            reasons.append(f"coverage({t_ic['mean_coverage']}<{crit.min_coverage})")
        if crit.min_mean_valid_stocks is not None and (
            t_ic["mean_valid_stocks"] is None or t_ic["mean_valid_stocks"] < crit.min_mean_valid_stocks
        ):
            reasons.append(f"mean_valid_stocks({t_ic['mean_valid_stocks']}<{crit.min_mean_valid_stocks})")
        if crit.min_abs_rank_ic is not None and (
            t_ic["directed_rank_ic"] is None or t_ic["directed_rank_ic"] < crit.min_abs_rank_ic
        ):
            reasons.append(f"rank_ic({t_ic['directed_rank_ic']}<{crit.min_abs_rank_ic})")
        if crit.min_rank_icir is not None and (
            t_ic["directed_rank_icir"] is None or t_ic["directed_rank_icir"] < crit.min_rank_icir
        ):
            reasons.append(f"rank_icir({t_ic['directed_rank_icir']}<{crit.min_rank_icir})")
        if crit.min_positive_ratio is not None and (
            t_ic["directed_positive_ratio"] is None or t_ic["directed_positive_ratio"] < crit.min_positive_ratio
        ):
            reasons.append(f"positive_ratio({t_ic['directed_positive_ratio']}<{crit.min_positive_ratio})")
        if crit.min_nw_tstat is not None and (
            t_ic["directed_nw_tstat"] is None or t_ic["directed_nw_tstat"] < crit.min_nw_tstat
        ):
            reasons.append(f"nw_tstat({t_ic['directed_nw_tstat']}<{crit.min_nw_tstat})")
        if crit.require_complete_portfolio and q_tuple and t_port["portfolio_status"] != "complete":
            reasons.append(f"portfolio_status({t_port['portfolio_status']})")
        if crit.min_monotonicity is not None and (
            t_port["monotonicity"] is None or t_port["monotonicity"] < crit.min_monotonicity
        ):
            reasons.append(f"monotonicity({t_port['monotonicity']}<{crit.min_monotonicity})")
        if crit.min_long_net_ann_return is not None and (
            t_port["long_net_ann_return"] is None or t_port["long_net_ann_return"] < crit.min_long_net_ann_return
        ):
            reasons.append(f"long_net_ann_return({t_port['long_net_ann_return']}<{crit.min_long_net_ann_return})")
        if crit.min_long_net_sharpe is not None and (
            t_port["long_net_sharpe"] is None or t_port["long_net_sharpe"] < crit.min_long_net_sharpe
        ):
            reasons.append(f"long_net_sharpe({t_port['long_net_sharpe']}<{crit.min_long_net_sharpe})")
        if crit.max_long_turnover is not None and (
            t_port["long_turnover"] is None or t_port["long_turnover"] > crit.max_long_turnover
        ):
            reasons.append(f"long_turnover({t_port['long_turnover']}>{crit.max_long_turnover})")
        if crit.min_yearly_positive_fraction is not None and (
            t_ic["yearly_positive_fraction"] is None
            or t_ic["yearly_positive_fraction"] < crit.min_yearly_positive_fraction
        ):
            reasons.append(
                f"yearly_positive_fraction({t_ic['yearly_positive_fraction']}<{crit.min_yearly_positive_fraction})"
            )
        if crit.min_yearly_rank_ic is not None and (
            t_ic["yearly_min_rank_ic"] is None or t_ic["yearly_min_rank_ic"] < crit.min_yearly_rank_ic
        ):
            reasons.append(f"yearly_min_rank_ic({t_ic['yearly_min_rank_ic']}<{crit.min_yearly_rank_ic})")
        if crit.min_recent_rank_ic is not None and (
            t_ic["recent_rank_ic"] is None or t_ic["recent_rank_ic"] < crit.min_recent_rank_ic
        ):
            reasons.append(f"recent_rank_ic({t_ic['recent_rank_ic']}<{crit.min_recent_rank_ic})")
        if crit.min_recent_rank_icir is not None and (
            t_ic["recent_rank_icir"] is None or t_ic["recent_rank_icir"] < crit.min_recent_rank_icir
        ):
            reasons.append(f"recent_rank_icir({t_ic['recent_rank_icir']}<{crit.min_recent_rank_icir})")

        if reasons:
            rec["elimination_stage"] = "train_screen"
            rec["elimination_reason"] = "; ".join(reasons)
            audit_records[fname] = rec
            continue

        # Optional validation split confirmation (strictly with train-frozen direction!)
        if val_engine is not None and split.val_start is not None and split.val_end is not None:
            val_cfg = replace(
                train_ic_cfg,
                start=split.val_start,
                end=split.val_end,
                direction=direction,
            )
            if fname not in val_engine.available_factors:
                rec["elimination_stage"] = "val_screen"
                rec["elimination_reason"] = "factor_missing_in_val"
                audit_records[fname] = rec
                continue
            v_slice = val_engine.evaluate_factor(fname, val_cfg).get(config.universe, config.neutralization_mode)
            v_ic = _directed_ic_metrics(v_slice.ic_by_horizon[config.target_horizon], direction)
            for k, v in v_ic.items():
                rec[f"val_{k}"] = v
            if v_ic["valid_periods"] < 1 or v_ic["directed_rank_ic"] is None or v_ic["directed_rank_ic"] <= 0.0:
                rec["elimination_stage"] = "val_screen"
                rec["elimination_reason"] = (
                    f"failed_val_confirmation(valid_periods={v_ic['valid_periods']},val_ic={v_ic['directed_rank_ic']})"
                )
                audit_records[fname] = rec
                continue

        # Deterministic score
        w0, w1, w2 = config.score_weights
        sc_icir = float(t_ic["directed_rank_icir"] or 0.0)
        sc_ic = 10.0 * float(t_ic["directed_rank_ic"] or 0.0)
        sc_mono = float(t_port["monotonicity"] or 0.0)
        rec["score"] = float(w0 * sc_icir + w1 * sc_ic + w2 * sc_mono)
        audit_records[fname] = rec
        stage1_survivors.append(fname)

    # Deterministic ranking: (-round(score, 12), factor_name)
    ranked_survivors = sorted(
        stage1_survivors,
        key=lambda f: (-round(float(audit_records[f]["score"]), 12), f),
    )
    for r_idx, fname in enumerate(ranked_survivors, start=1):
        audit_records[fname]["rank_order"] = r_idx

    # 5. Prepare directed (and neutralized) train panels for correlation & orthogonalization
    train_obs_dates = select_observation_dates(
        train_engine.calendar,
        split.train_start,
        split.train_end,
        config.lab_config.obs_freq,
        calendar_through=train_bundle["snapshot_meta"].calendar_through,
        closed_natural_periods=config.lab_config.closed_natural_periods,
    )
    u_mask = train_engine._universe_masks[config.universe]
    barra_panels = (
        train_engine._get_barra_panels(config.lab_config.barra_columns)
        if config.neutralization_mode in ("barra", "industry_barra")
        else None
    )

    directed_panels: dict[str, pd.DataFrame] = {}
    for fname in sorted(set(ranked_survivors) | set(baselines_sorted)):
        f_wide = train_engine._get_factor_wide(fname)
        listed_al = train_engine.listed_wide.reindex(index=f_wide.index, columns=f_wide.columns)
        if u_mask is not None:
            m_al = u_mask.reindex(index=f_wide.index, columns=f_wide.columns, fill_value=False)
            f_univ = f_wide.where(m_al & (listed_al == 1.0), np.nan)
        else:
            f_univ = f_wide.where(listed_al == 1.0, np.nan)

        if config.neutralization_mode != "raw":
            f_proc, _ = neutralize_panel(
                f_univ,
                mode=config.neutralization_mode,
                industry_wide=train_engine.industry_wide,
                float_cap_wide=train_engine.float_cap_wide,
                barra_panels=barra_panels,
                min_stocks=config.lab_config.min_stocks,
            )
        else:
            f_proc = f_univ

        f_dir = baseline_directions[fname] if fname in baseline_directions else all_candidate_directions[fname]
        directed_panels[fname] = f_proc * float(f_dir)

    # 6. Stage 2: Cross-section & factor-return correlation + deterministic clustering/deduplication
    if directed_panels:
        cs_corr = compute_cross_section_corr_matrix(
            directed_panels,
            train_obs_dates,
            min_stocks=config.lab_config.min_stocks,
            min_corr_periods=crit.min_corr_periods,
        )
        ret_corr = compute_factor_return_corr_matrix(
            {k: train_ic_series_map[k] for k in directed_panels.keys()},
            min_corr_periods=crit.min_corr_periods,
        )
    else:
        cs_corr = pd.DataFrame(dtype=float)
        ret_corr = pd.DataFrame(dtype=float)

    stage2_survivors, dedup_elim, clusters, f_to_cluster = cluster_and_deduplicate(
        ranked_survivors,
        cs_corr,
        ret_corr,
        max_cs_corr=crit.max_cs_corr,
        max_ret_corr=crit.max_ret_corr,
        baseline_factors=baselines_sorted,
    )
    for fname, cid in f_to_cluster.items():
        audit_records[fname]["cluster_id"] = cid
    for fname, (rep, rsn) in dedup_elim.items():
        audit_records[fname]["elimination_stage"] = "redundancy"
        audit_records[fname]["redundant_with"] = rep
        audit_records[fname]["elimination_reason"] = rsn

    # 7. Stage 3: Stepwise orthogonal residual incremental test relative to baseline + accepted
    if crit.enable_incremental_test and stage2_survivors:
        train_sched = build_horizon_schedule(
            train_engine.calendar,
            train_obs_dates,
            config.target_horizon,
            price_through=train_bundle["snapshot_meta"].price_through,
            execution_mode=config.lab_config.execution_mode,
        )
        stage3_survivors, inc_rej, inc_log = run_stepwise_incremental_test(
            stage2_survivors,
            directed_panels,
            train_engine.price_wide,
            train_engine.listed_wide,
            train_engine.calendar,
            train_sched,
            train_obs_dates,
            baseline_factors=baselines_sorted,
            universe_mask=u_mask,
            authorized_codes=authorized_codes,
            min_stocks=config.lab_config.min_stocks,
            min_valid_periods=crit.min_valid_periods,
            horizon=config.target_horizon,
            obs_freq=config.lab_config.obs_freq,
            min_incremental_ic=crit.min_incremental_ic,
            min_incremental_icir=crit.min_incremental_icir,
            min_incremental_nw_tstat=crit.min_incremental_nw_tstat,
        )
        for row in inc_log.to_dict(orient="records"):
            fn = row["factor_name"]
            audit_records[fn]["resid_rank_ic"] = row["resid_rank_ic"]
            audit_records[fn]["resid_rank_icir"] = row["resid_rank_icir"]
            audit_records[fn]["resid_nw_tstat"] = row["resid_nw_tstat"]
        for fn, rsn in inc_rej.items():
            audit_records[fn]["elimination_stage"] = "incremental"
            audit_records[fn]["elimination_reason"] = rsn
    else:
        stage3_survivors = list(stage2_survivors)
        inc_log = pd.DataFrame(
            columns=[
                "step", "factor_name", "controls", "n_controls", "valid_periods",
                "resid_rank_ic", "resid_rank_icir", "resid_nw_tstat", "passed", "reason",
            ]
        )

    # 8. Stage 4: Category cap & max_selected (explicit elimination reasons, never silent truncation!)
    final_selected: list[str] = []
    cat_counts: dict[str, int] = {}
    for fname in stage3_survivors:
        cat = audit_records[fname]["category"]
        if crit.max_per_category is not None and cat_counts.get(cat, 0) >= crit.max_per_category:
            audit_records[fname]["elimination_stage"] = "cap"
            audit_records[fname]["elimination_reason"] = f"exceeded_max_per_category({cat}>={crit.max_per_category})"
            continue
        if crit.max_selected is not None and len(final_selected) >= crit.max_selected:
            audit_records[fname]["elimination_stage"] = "cap"
            audit_records[fname]["elimination_reason"] = f"exceeded_max_selected({crit.max_selected})"
            continue
        final_selected.append(fname)
        cat_counts[cat] = cat_counts.get(cat, 0) + 1
        audit_records[fname]["status"] = "selected"
        audit_records[fname]["elimination_stage"] = ""
        audit_records[fname]["elimination_reason"] = ""

    # 9. Compute train-only weights & freeze FrozenSelectionSpec
    final_dirs = {f: all_candidate_directions[f] for f in final_selected}
    final_weights = _compute_weights(final_selected, train_metrics_map, config.weighting_scheme)

    as_of_bundle = val_bundle if val_bundle is not None else train_bundle
    data_digest = compute_data_version_digest(
        as_of_bundle["factor_df"],
        as_of_bundle["market_df"],
        split.selection_as_of,
        snapshot_meta=as_of_bundle["snapshot_meta"],
    )
    frozen_spec = build_frozen_spec(
        selected_factors=final_selected,
        directions=final_dirs,
        weights=final_weights,
        config=config,
        selection_as_of=split.selection_as_of,
        train_range=(split.train_start, split.train_end),
        val_range=(split.val_start, split.val_end) if split.val_start is not None and split.val_end is not None else None,
        data_version_digest=data_digest,
        n_candidates_tested=len(candidates),
        n_attempts=n_attempts,
        baseline_factors=baselines_sorted,
    )

    audit_df = pd.DataFrame([audit_records[f] for f in candidates])
    metadata = {
        "split": {
            "train_start": split.train_start,
            "train_end": split.train_end,
            "val_start": split.val_start,
            "val_end": split.val_end,
            "test_start": split.test_start,
            "test_end": split.test_end,
            "embargo_days": split.embargo_days,
            "selection_as_of": split.selection_as_of,
        },
        "n_candidates_tested": len(candidates),
        "n_selected": len(final_selected),
        "n_eliminated": len(candidates) - len(final_selected),
        "n_attempts": n_attempts,
        "baseline_factors": baselines_sorted,
        "data_version_digest": data_digest,
        "spec_sha256": frozen_spec.spec_sha256,
        "warnings": split_warnings,
    }

    return SelectionResult(
        frozen_spec=frozen_spec,
        candidate_audit=audit_df,
        cs_corr_matrix=cs_corr,
        ret_corr_matrix=ret_corr,
        clusters=clusters,
        incremental_log=inc_log,
        metadata=metadata,
        all_candidate_directions=all_candidate_directions,
    )
