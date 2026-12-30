"""Downstream synthesis bridge consuming frozen factor-selection rules without silent transformation."""
from __future__ import annotations

from fractions import Fraction
import importlib
from pathlib import Path
import sys
from typing import Any

import numpy as np
import pandas as pd

from synthesis_core import SynthesisError, configure, synthesize

LEGACY_MAX_FACTORS = 10


class BridgeContractError(ValueError):
    """Raised when frozen selection rules or synthesis handoff violate contract."""


def verify_frozen_spec_integrity(spec: dict[str, Any]) -> dict[str, Any]:
    """Verify frozen_spec immutability via shared.factor_selection_engine.verify_frozen_spec."""
    if not isinstance(spec, dict):
        raise BridgeContractError("frozen_spec 必须为 JSON 对象")
    for key in ("selected_factors", "directions", "weights", "selection_as_of", "spec_sha256", "min_factor_availability"):
        if key not in spec or spec[key] is None:
            raise BridgeContractError(f"frozen_spec 缺少必需字段 {key}（历史规范请重新冻结或显式迁移，禁止静默默填）")

    plugin_root = Path(__file__).resolve().parents[3]
    try:
        if str(plugin_root) not in sys.path:
            sys.path.insert(0, str(plugin_root))
        sel_mod = importlib.import_module("shared.factor_selection_engine")
        fs = sel_mod.FrozenSelectionSpec(
            selected_factors=tuple(spec["selected_factors"]),
            directions={str(k): int(v) for k, v in (spec["directions"] or {}).items()},
            weights={str(k): float(v) for k, v in (spec["weights"] or {}).items()},
            weighting_scheme=str(spec["weighting_scheme"]),
            standardize_method=str(spec["standardize_method"]),
            target_horizon=int(spec["target_horizon"]),
            universe=str(spec["universe"]),
            neutralization_mode=str(spec["neutralization_mode"]),
            selection_as_of=str(spec["selection_as_of"]),
            train_range=tuple(spec["train_range"]),
            val_range=tuple(spec["val_range"]) if spec.get("val_range") else None,
            config_digest=str(spec["config_digest"]),
            data_version_digest=str(spec["data_version_digest"]),
            spec_sha256=str(spec["spec_sha256"]),
            is_empty=bool(spec.get("is_empty", len(spec["selected_factors"]) == 0)),
            n_candidates_tested=int(spec.get("n_candidates_tested", 0)),
            n_attempts=int(spec.get("n_attempts", 0)),
            baseline_factors=tuple(spec.get("baseline_factors") or ()),
            min_factor_availability=float(spec["min_factor_availability"]),
        )
        sel_mod.verify_frozen_spec(fs)
    except ImportError as exc:
        raise BridgeContractError("缺少 shared.factor_selection_engine，无法校验 frozen_spec 摘要") from exc
    except Exception as exc:
        raise BridgeContractError(f"frozen_spec 完整性校验失败: {exc}") from exc
    return spec


def _standardize_series(values: pd.Series, direction: int, method: str) -> pd.Series:
    directed = pd.to_numeric(values, errors="coerce").astype(float) * float(direction)
    valid = directed.dropna()
    if len(valid) < 2 or valid.nunique() < 2:
        return pd.Series(np.nan, index=directed.index, dtype=float)
    if method == "rank_zscore":
        rk = directed.rank(method="average")
        sd = float(rk.std(ddof=0))
        return (rk - float(rk.mean())) / sd if (sd > 0.0 and np.isfinite(sd)) else pd.Series(np.nan, index=directed.index, dtype=float)
    if method == "zscore":
        sd = float(directed.std(ddof=0))
        return (directed - float(directed.mean())) / sd if (sd > 0.0 and np.isfinite(sd)) else pd.Series(np.nan, index=directed.index, dtype=float)
    raise BridgeContractError(f"不支持的标准化口径: {method}（禁止静默替换）")


def synthesize_from_frozen_rules(
    downstream_rules: dict[str, Any],
    factor_df: pd.DataFrame,
    *,
    dates: list[str] | None = None,
    universe_by_date: dict[str, list[str]] | None = None,
    scoring_mode: str = "exact_selection_recipe",
    min_stocks: int = 20,
    min_factor_availability: float | None = None,
) -> dict[str, Any]:
    """Build per-date composite scores from verified frozen selection rules with value reconciliation.

    - 0 factors: raises BridgeContractError (no silent fallback).
    - 1 factor: returns mode='single_factor_direct_screen' so caller screens directly without synthesis.
    - 2..10 factors: computes exact_selection_recipe AND reconciles value-by-value against legacy synthesis_core.
    - >10 factors: NEVER truncates! Refuses synthesis_percentile mode; uses exact_selection_recipe across all N factors.
    """
    if scoring_mode not in ("exact_selection_recipe", "synthesis_percentile"):
        raise BridgeContractError(f"不支持的 scoring_mode: {scoring_mode}")
    spec = verify_frozen_spec_integrity(downstream_rules.get("frozen_spec") or downstream_rules)
    recipe = downstream_rules.get("synthesis_recipe") or {}
    selected = list(spec["selected_factors"])
    if not selected or spec.get("is_empty"):
        raise BridgeContractError("冻结筛选规范为空（empty_selection），无法执行下游合成或选股")

    if len(selected) == 1:
        fname = selected[0]
        direction = int(spec["directions"][fname])
        return {
            "mode": "single_factor_direct_screen",
            "selected_factors": selected,
            "single_factor": fname,
            "single_direction": "descending" if direction == 1 else "ascending",
            "spec_sha256": spec["spec_sha256"],
            "exceeds_legacy_10_factor_limit": False,
            "scores_by_date": {},
            "reconciliation": [],
            "coverage_log": [],
            "warnings": ["冻结规范仅包含 1 个因子，按契约跳过多因子合成，直连单因子选股。"],
        }

    exceeds_limit = len(selected) > LEGACY_MAX_FACTORS
    if exceeds_limit and scoring_mode == "synthesis_percentile":
        raise BridgeContractError(
            f"冻结规范包含 {len(selected)} 个因子，超过原 factor-synthesis 10 因子上限；"
            "禁止截断，请改用 scoring_mode='exact_selection_recipe' 等价计算路径。"
        )

    std_method = str(recipe.get("standardize_method") or spec.get("standardize_method") or "rank_zscore")
    if "standardize_method" in recipe and spec.get("standardize_method") and recipe["standardize_method"] != spec["standardize_method"]:
        raise BridgeContractError(
            f"synthesis_recipe.standardize_method ({recipe['standardize_method']}) 与 frozen_spec ({spec['standardize_method']}) 冲突"
        )

    # Strictly validate min_factor_availability presence & consistency (NEVER silent default!)
    recipe_avail = recipe.get("min_factor_availability")
    spec_avail = spec.get("min_factor_availability")
    if recipe_avail is None:
        raise BridgeContractError("synthesis_recipe 缺少必需字段 min_factor_availability（禁止静默回退默认值）")
    if isinstance(recipe_avail, bool) or not isinstance(recipe_avail, (int, float)) or not np.isfinite(recipe_avail) or not (0.0 < float(recipe_avail) <= 1.0):
        raise BridgeContractError(f"synthesis_recipe.min_factor_availability 非法: {recipe_avail}")
    recipe_avail = float(recipe_avail)
    if spec_avail is not None and abs(float(spec_avail) - recipe_avail) > 1e-12:
        raise BridgeContractError(
            f"synthesis_recipe.min_factor_availability ({recipe_avail}) 与 frozen_spec ({spec_avail}) 冲突"
        )
    if min_factor_availability is not None and abs(float(min_factor_availability) - recipe_avail) > 1e-12:
        raise BridgeContractError(
            f"调用参数 min_factor_availability ({min_factor_availability}) 与冻结规则 ({recipe_avail}) 冲突"
        )
    avail_thresh = recipe_avail

    # Strictly verify recipe factors, directions & weights match frozen_spec (NEVER silently alter weights!)
    if "factors" in recipe and list(recipe["factors"]) != selected:
        raise BridgeContractError("synthesis_recipe.factors 与 frozen_spec.selected_factors 不一致")
    if "weights" in recipe:
        rec_w = recipe["weights"] or {}
        if set(rec_w.keys()) != set(selected):
            raise BridgeContractError("synthesis_recipe.weights 键集合与 frozen_spec 不一致")
        for f in selected:
            if abs(float(rec_w[f]) - float(spec["weights"][f])) > 1e-12:
                raise BridgeContractError(f"因子 {f} 权重与 frozen_spec 冲突（禁止静默改权重）")

    directions = {f: int(spec["directions"][f]) for f in selected}
    weights = {f: float(spec["weights"][f]) for f in selected}

    # Prepare legacy synthesis_core Factor specs when 2 <= len <= 10 for value reconciliation
    legacy_specs = None
    if not exceeds_limit:
        dir_map = {f: ("descending" if directions[f] == 1 else "ascending") for f in selected}
        # Exact decimal strings preserving frozen weights
        w_map = {f: f"{weights[f]:.12f}".rstrip("0").rstrip(".") or "0" for f in selected}
        legacy_specs = configure(selected, dir_map, weights=w_map)

    sub = factor_df[factor_df["factor"].isin(selected)].copy()
    sub["date"] = sub["date"].astype(str)
    sub["stock_code"] = sub["stock_code"].astype(str).str.upper()
    sub["value"] = pd.to_numeric(sub["value"], errors="coerce")

    target_dates = sorted(set(dates)) if dates is not None else sorted(sub["date"].unique().tolist())
    total_weight_all = sum(weights.values())
    if not np.isfinite(total_weight_all) or total_weight_all <= 0:
        raise BridgeContractError("冻结权重总和必须为正有限数")

    scores_by_date: dict[str, dict[str, float]] = {}
    reconciliation_rows: list[dict[str, Any]] = []
    coverage_rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    if exceeds_limit:
        warnings.append(
            f"冻结规范含 {len(selected)} 个因子（超过原合成 10 因子上限），已启用等价全量合成路径且未截断任何因子。"
        )

    grouped = {d: grp for d, grp in sub.groupby("date", sort=False)}
    for dt in target_dates:
        grp = grouped.get(dt)
        if grp is None or grp.empty:
            coverage_rows.append({
                "date": dt, "n_pool": len((universe_by_date or {}).get(dt, [])),
                "n_recipe_valid": 0, "n_common_all_factors": 0, "n_dropped_missing": 0,
                "status": "no_factor_data",
            })
            continue
        piv = grp.pivot(index="stock_code", columns="factor", values="value")
        for f in selected:
            if f not in piv.columns:
                piv[f] = np.nan
        if universe_by_date is not None:
            pool_codes = sorted(set(universe_by_date.get(dt, [])))
            piv = piv.reindex(pool_codes)
        else:
            pool_codes = sorted(piv.index.tolist())

        # Exact selection recipe composite: weight-weighted availability ratio >= min_factor_availability (matches engine!)
        std_cols = {f: _standardize_series(piv[f], directions[f], std_method) for f in selected}
        std_df = pd.DataFrame(std_cols, index=piv.index)
        recipe_scores: dict[str, float] = {}
        for code in std_df.index:
            row_v = std_df.loc[code]
            w_sum, val_sum = 0.0, 0.0
            for f in selected:
                v = row_v[f]
                if np.isfinite(v):
                    w = weights[f]
                    val_sum += w * float(v)
                    w_sum += w
            avail_weight_ratio = w_sum / total_weight_all
            if w_sum > 0 and avail_weight_ratio + 1e-12 >= avail_thresh:
                recipe_scores[str(code)] = float(val_sum / w_sum)

        # Legacy synthesis_core percentile reconciliation on common valid stocks (when 2 <= len <= 10)
        legacy_scores: dict[str, float] = {}
        common_codes = sorted(piv.dropna(subset=selected).index.tolist())
        if legacy_specs is not None and len(common_codes) >= max(2, min(min_stocks, len(common_codes))):
            try:
                panels = {
                    f: {str(c): float(piv.loc[c, f]) for c in common_codes}
                    for f in selected
                }
                leg_out = synthesize(panels, legacy_specs, minimum=max(2, min(min_stocks, len(common_codes))))
                if isinstance(leg_out, dict) and leg_out.get("scores"):
                    raw_scores = leg_out["scores"]
                    if isinstance(raw_scores, dict):
                        legacy_scores = {str(k): float(v) for k, v in raw_scores.items()}
                    else:
                        legacy_scores = {str(r["code"]): float(r["score"]) for r in raw_scores}
            except SynthesisError:
                legacy_scores = {}

        if scoring_mode == "synthesis_percentile":
            active_scores = legacy_scores
        else:
            active_scores = recipe_scores

        if active_scores:
            scores_by_date[dt] = active_scores

        # Per-stock reconciliation on common codes
        if recipe_scores and legacy_scores:
            both = sorted(set(recipe_scores) & set(legacy_scores))
            if both:
                rec_s = pd.Series({c: recipe_scores[c] for c in both})
                leg_s = pd.Series({c: legacy_scores[c] for c in both})
                rec_rk = rec_s.rank(ascending=False, method="average")
                leg_rk = leg_s.rank(ascending=False, method="average")
                spearman_rho = float(rec_rk.corr(leg_rk)) if (rec_rk.nunique() > 1 and leg_rk.nunique() > 1) else None
                for c in both:
                    reconciliation_rows.append({
                        "date": dt,
                        "stock_code": c,
                        "recipe_score": recipe_scores[c],
                        "synthesis_percentile_score": legacy_scores[c],
                        "recipe_rank": float(rec_rk[c]),
                        "synthesis_rank": float(leg_rk[c]),
                        "rank_diff": float(rec_rk[c] - leg_rk[c]),
                        "cross_section_spearman": spearman_rho,
                    })

        coverage_rows.append({
            "date": dt,
            "n_pool": len(pool_codes),
            "n_recipe_valid": len(recipe_scores),
            "n_common_all_factors": len(common_codes),
            "n_dropped_missing": len(pool_codes) - len(recipe_scores),
            "status": "ok" if len(active_scores) >= min_stocks else "insufficient_stocks",
        })

    return {
        "mode": "multi_factor_synthesis_to_screen",
        "scoring_mode": scoring_mode,
        "standardize_method": std_method,
        "min_factor_availability": avail_thresh,
        "selected_factors": selected,
        "directions": directions,
        "weights": weights,
        "spec_sha256": spec["spec_sha256"],
        "exceeds_legacy_10_factor_limit": exceeds_limit,
        "scores_by_date": scores_by_date,
        "reconciliation": reconciliation_rows,
        "coverage_log": coverage_rows,
        "warnings": warnings,
    }
