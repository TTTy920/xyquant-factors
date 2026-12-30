"""Rolling factor selection + OOS evaluation and downstream Phase 3 rule export."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import pandas as pd

from ..factor_lab_engine import (
    SnapshotMeta,
    summarize_ic_series,
    validate_calendar,
)
from .contracts import RollingSpec, SelectionConfig, SplitSpec, verify_frozen_spec
from .evaluator import OOSEvaluationResult, evaluate_frozen_selection
from .isolation import generate_rolling_windows
from .selector import SelectionResult, run_selection


@dataclass
class RollingWindowResult:
    """Single rolling window's isolated selection + freeze-verified OOS evaluation."""

    window_index: int
    split: SplitSpec
    selection: SelectionResult
    oos: OOSEvaluationResult


@dataclass
class RollingSelectionResult:
    """Aggregated rolling selection + stitched OOS evaluation."""

    windows: list[RollingWindowResult]
    window_summary: pd.DataFrame
    roster_stability: pd.DataFrame
    stitched_oos_ic: pd.DataFrame
    stitched_oos_summary: dict[str, Any]
    warnings: list[str]


def run_rolling_selection(
    factor_df: pd.DataFrame,
    market_df: pd.DataFrame,
    rolling: RollingSpec,
    config: SelectionConfig,
    *,
    start: str | None = None,
    end: str | None = None,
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
) -> RollingSelectionResult:
    """Run rolling/expanding physically isolated selection followed by freeze-verified OOS evaluation."""
    cal = (
        validate_calendar(calendar)
        if calendar is not None
        else validate_calendar(sorted(market_df["date"].astype(str).unique().tolist()))
    )
    splits = generate_rolling_windows(
        cal,
        rolling,
        start=start,
        end=end,
        target_horizon=config.target_horizon,
        allow_short_embargo=config.allow_short_embargo,
    )

    warnings: list[str] = []
    if not splits:
        warnings.append("Calendar too short to generate any rolling selection windows.")
        return RollingSelectionResult(
            windows=[],
            window_summary=pd.DataFrame(),
            roster_stability=pd.DataFrame(),
            stitched_oos_ic=pd.DataFrame(),
            stitched_oos_summary={},
            warnings=warnings,
        )

    window_results: list[RollingWindowResult] = []
    summary_rows: list[dict[str, Any]] = []
    stitched_frames: list[pd.DataFrame] = []
    selection_counts: dict[str, int] = {}

    for idx, split in enumerate(splits, start=1):
        sel_res = run_selection(
            factor_df,
            market_df,
            split,
            config,
            calendar=cal,
            exposures_df=exposures_df,
            universes=universes,
            benchmark_df=benchmark_df,
            snapshot_meta=snapshot_meta,
            authorized_codes=authorized_codes,
            factor_categories=factor_categories,
            baseline_factors=baseline_factors,
            fixed_directions=fixed_directions,
            candidate_factors=candidate_factors,
        )
        oos_res = evaluate_frozen_selection(
            sel_res.frozen_spec,
            factor_df,
            market_df,
            eval_start=split.test_start,
            eval_end=split.test_end,
            config=config,
            calendar=cal,
            exposures_df=exposures_df,
            universes=universes,
            benchmark_df=benchmark_df,
            snapshot_meta=snapshot_meta,
            authorized_codes=authorized_codes,
            all_candidate_directions=sel_res.all_candidate_directions,
            enforce_embargo_days=split.embargo_days,
        )
        window_results.append(RollingWindowResult(window_index=idx, split=split, selection=sel_res, oos=oos_res))

        for fname in sel_res.frozen_spec.selected_factors:
            selection_counts[fname] = selection_counts.get(fname, 0) + 1

        sel_ic_sum = oos_res.selected_composite["ic_summary"] if oos_res.selected_composite else {}
        ew_ic_sum = oos_res.equal_weight_composite["ic_summary"] if oos_res.equal_weight_composite else {}
        raw_ic_sum = oos_res.raw_all_composite["ic_summary"] if oos_res.raw_all_composite else {}

        summary_rows.append(
            {
                "window_index": idx,
                "train_start": split.train_start,
                "train_end": split.train_end,
                "test_start": split.test_start,
                "test_end": split.test_end,
                "n_selected": len(sel_res.frozen_spec.selected_factors),
                "selected_factors": ",".join(sel_res.frozen_spec.selected_factors),
                "spec_sha256": sel_res.frozen_spec.spec_sha256[:12],
                "oos_status": oos_res.status,
                "oos_selected_rank_ic": sel_ic_sum.get("mean_rank_ic"),
                "oos_selected_icir": sel_ic_sum.get("rank_icir"),
                "oos_ew_rank_ic": ew_ic_sum.get("mean_rank_ic"),
                "oos_raw_all_rank_ic": raw_ic_sum.get("mean_rank_ic"),
            }
        )

        if oos_res.selected_composite is not None:
            p_df = oos_res.selected_composite["period_ic"].copy()
            p_df["window_index"] = idx
            stitched_frames.append(p_df)

    n_win = len(window_results)
    roster_rows = [
        {
            "factor_name": fname,
            "windows_selected": cnt,
            "total_windows": n_win,
            "selection_frequency": float(cnt / n_win),
        }
        for fname, cnt in sorted(selection_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    roster_df = pd.DataFrame(
        roster_rows, columns=["factor_name", "windows_selected", "total_windows", "selection_frequency"]
    )
    window_summary_df = pd.DataFrame(summary_rows)

    if stitched_frames:
        stitched_df = pd.concat(stitched_frames, ignore_index=True).sort_values(
            ["signal_date", "window_index"], kind="mergesort"
        )
        # Keep first window if overlapping test steps ever occur, without silent data loss (logged in window_index)
        dedup_stitched = stitched_df.drop_duplicates(subset=["signal_date"], keep="first")
        stitched_summary = summarize_ic_series(
            dedup_stitched,
            horizon=config.target_horizon,
            obs_freq=config.lab_config.obs_freq,
        ).summary
    else:
        stitched_df = pd.DataFrame()
        stitched_summary = {}

    return RollingSelectionResult(
        windows=window_results,
        window_summary=window_summary_df,
        roster_stability=roster_df,
        stitched_oos_ic=stitched_df,
        stitched_oos_summary=stitched_summary,
        warnings=warnings,
    )


def export_downstream_rules(
    selection_result: SelectionResult,
    oos_result: OOSEvaluationResult | None = None,
) -> dict[str, Any]:
    """Export frozen rules, synthesis recipe, and explicit feature-transform limitations for Phase 3."""
    spec = selection_result.frozen_spec
    verify_frozen_spec(spec)
    audit = selection_result.candidate_audit

    oos_by_factor: dict[str, dict[str, Any]] = {}
    if oos_result is not None and not oos_result.per_factor_oos.empty:
        for row in oos_result.per_factor_oos.to_dict(orient="records"):
            oos_by_factor[str(row["factor_name"])] = row

    audit_by_factor = {str(r["factor_name"]): r for r in audit.to_dict(orient="records")} if not audit.empty else {}

    screening_rules: list[dict[str, Any]] = []
    for fname in spec.selected_factors:
        a_row = audit_by_factor.get(fname, {})
        o_row = oos_by_factor.get(fname, {})
        screening_rules.append(
            {
                "factor_name": fname,
                "category": a_row.get("category", "uncategorized"),
                "direction": spec.directions[fname],
                "weight": spec.weights[fname],
                "train_directed_rank_ic": a_row.get("train_directed_rank_ic"),
                "train_directed_rank_icir": a_row.get("train_directed_rank_icir"),
                "oos_directed_rank_ic": o_row.get("directed_rank_ic"),
                "oos_directed_rank_icir": o_row.get("directed_rank_icir"),
            }
        )

    elim_breakdown: dict[str, int] = {}
    if not audit.empty:
        elim = audit.loc[audit["status"] == "eliminated", "elimination_stage"]
        for stage, cnt in elim.value_counts().items():
            elim_breakdown[str(stage)] = int(cnt)

    return {
        "frozen_spec": spec.to_dict(),
        "synthesis_recipe": {
            "factors": list(spec.selected_factors),
            "directions": dict(spec.directions),
            "weights": dict(spec.weights),
            "weighting_scheme": spec.weighting_scheme,
            "standardize_method": spec.standardize_method,
            "min_factor_availability": float(spec.min_factor_availability),
            "neutralization_mode": spec.neutralization_mode,
            "target_horizon": spec.target_horizon,
            "universe": spec.universe,
            "missing_policy": "no_silent_zero_imputation_or_truncation",
        },
        "screening_rules": screening_rules,
        "feature_transform_limitations": [
            f"Cross-sectional standardization ({spec.standardize_method}) is computed per-date only and requires >= min_stocks valid securities.",
            (
                "Missing factor values are NOT imputed to 0; stocks below "
                f"min_factor_availability ({float(spec.min_factor_availability):.4g} weight fraction) are excluded as NaN and logged."
            ),
            "Directions and weights are frozen at selection_as_of; downstream synthesis/screening must preserve spec_sha256 without refitting on test.",
            "Portfolio costs assume close-to-close proportional turnover costs and ignore limit-up/down, suspension, and market impact.",
            "Unpriceable held securities halt affected portfolio NAV chains rather than zero-filling or renormalizing.",
        ],
        "audit_summary": {
            "n_candidates_tested": spec.n_candidates_tested,
            "n_selected": len(spec.selected_factors),
            "n_eliminated": spec.n_candidates_tested - len(spec.selected_factors),
            "n_attempts": spec.n_attempts,
            "elimination_breakdown": elim_breakdown,
        },
        "oos_comparison": oos_result.comparison_table.to_dict(orient="records") if (oos_result and not oos_result.comparison_table.empty) else [],
    }
