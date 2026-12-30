"""Cross-sectional & factor-return correlation, deterministic clustering/dedup, orthogonalization, and incremental tests."""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from ..factor_lab_engine import (
    compute_cross_section_ic,
    compute_ic_series,
    summarize_ic_series,
)


def compute_cross_section_corr_matrix(
    directed_panels: Mapping[str, pd.DataFrame],
    obs_dates: Sequence[str],
    *,
    min_stocks: int = 20,
    min_corr_periods: int = 10,
) -> pd.DataFrame:
    """Average cross-sectional Spearman rank correlation across training observation dates.

    Pairs with fewer than min_corr_periods valid dates yield NaN (never silently 0.0).
    """
    names = sorted(directed_panels.keys())
    n = len(names)
    mat = np.full((n, n), np.nan, dtype=float)
    for i in range(n):
        mat[i, i] = 1.0

    for i in range(n):
        p_i = directed_panels[names[i]]
        for j in range(i + 1, n):
            p_j = directed_panels[names[j]]
            corrs: list[float] = []
            for dt in obs_dates:
                if dt not in p_i.index or dt not in p_j.index:
                    continue
                res = compute_cross_section_ic(p_i.loc[dt], p_j.loc[dt], min_stocks=min_stocks)
                if res["status"] == "valid" and res["rank_ic"] is not None:
                    corrs.append(float(res["rank_ic"]))
            if len(corrs) >= min_corr_periods:
                val = float(np.mean(corrs))
                mat[i, j] = val
                mat[j, i] = val

    return pd.DataFrame(mat, index=names, columns=names, dtype=float)


def compute_factor_return_corr_matrix(
    directed_ic_series: Mapping[str, pd.Series],
    *,
    min_corr_periods: int = 10,
) -> pd.DataFrame:
    """Pairwise Pearson correlation of directed per-period RankIC time series on training dates.

    Pairs with fewer than min_corr_periods overlapping finite dates yield NaN.
    """
    names = sorted(directed_ic_series.keys())
    n = len(names)
    mat = np.full((n, n), np.nan, dtype=float)
    for i in range(n):
        mat[i, i] = 1.0

    for i in range(n):
        s_i = directed_ic_series[names[i]]
        for j in range(i + 1, n):
            s_j = directed_ic_series[names[j]]
            aligned = pd.DataFrame({"a": s_i, "b": s_j}).dropna()
            if len(aligned) >= min_corr_periods and aligned["a"].nunique() >= 2 and aligned["b"].nunique() >= 2:
                val = float(aligned["a"].corr(aligned["b"]))
                if math.isfinite(val):
                    val = max(-1.0, min(1.0, val))
                    mat[i, j] = val
                    mat[j, i] = val

    return pd.DataFrame(mat, index=names, columns=names, dtype=float)


def _pair_corr_status(
    f_a: str,
    f_b: str,
    cs_corr: pd.DataFrame,
    ret_corr: pd.DataFrame,
    max_cs_corr: float | None,
    max_ret_corr: float | None,
) -> tuple[str, float | None, float | None]:
    """Return ('ok' | 'redundant' | 'insufficient_samples', cs_val, ret_val)."""
    cs_val: float | None = None
    ret_val: float | None = None

    if max_cs_corr is not None:
        if f_a in cs_corr.index and f_b in cs_corr.columns:
            v = cs_corr.loc[f_a, f_b]
            cs_val = float(v) if pd.notna(v) and math.isfinite(float(v)) else None
        if cs_val is None:
            return "insufficient_samples", cs_val, ret_val
        if abs(cs_val) > max_cs_corr:
            return "redundant", cs_val, ret_val

    if max_ret_corr is not None:
        if f_a in ret_corr.index and f_b in ret_corr.columns:
            v = ret_corr.loc[f_a, f_b]
            ret_val = float(v) if pd.notna(v) and math.isfinite(float(v)) else None
        if ret_val is None:
            return "insufficient_samples", cs_val, ret_val
        if abs(ret_val) > max_ret_corr:
            return "redundant", cs_val, ret_val

    return "ok", cs_val, ret_val


def cluster_and_deduplicate(
    ranked_factors: Sequence[str],
    cs_corr: pd.DataFrame,
    ret_corr: pd.DataFrame,
    *,
    max_cs_corr: float | None = 0.7,
    max_ret_corr: float | None = 0.7,
    baseline_factors: Sequence[str] = (),
) -> tuple[list[str], dict[str, tuple[str, str]], dict[int, list[str]], dict[str, int]]:
    """Deterministic correlation clustering and greedy deduplication in ranked_factors order.

    Returns:
      - kept: list of surviving factor names in deterministic rank order
      - eliminated: dict[factor_name -> (redundant_with_or_reason_tag, detailed_reason)]
      - clusters: dict[cluster_id -> sorted list of member factor names]
      - factor_to_cluster: dict[factor_name -> cluster_id]
    """
    ordered = list(ranked_factors)
    # 1. Connected-component clustering over candidates (order-invariant: sorted cluster IDs)
    adj: dict[str, set[str]] = {f: set() for f in ordered}
    for i, f_a in enumerate(ordered):
        for f_b in ordered[i + 1 :]:
            st, _, _ = _pair_corr_status(f_a, f_b, cs_corr, ret_corr, max_cs_corr, max_ret_corr)
            if st == "redundant":
                adj[f_a].add(f_b)
                adj[f_b].add(f_a)

    visited: set[str] = set()
    raw_components: list[list[str]] = []
    for f in sorted(ordered):
        if f in visited:
            continue
        comp: list[str] = []
        stack = [f]
        while stack:
            cur = stack.pop()
            if cur in visited:
                continue
            visited.add(cur)
            comp.append(cur)
            stack.extend(sorted(adj[cur] - visited))
        raw_components.append(sorted(comp))
    raw_components.sort(key=lambda c: c[0])

    clusters: dict[int, list[str]] = {}
    factor_to_cluster: dict[str, int] = {}
    for cid, comp in enumerate(raw_components, start=1):
        clusters[cid] = comp
        for f in comp:
            factor_to_cluster[f] = cid

    # 2. Deterministic greedy deduplication against baseline_factors first, then kept factors
    kept: list[str] = []
    eliminated: dict[str, tuple[str, str]] = {}
    baselines_sorted = sorted(set(str(b) for b in baseline_factors))

    for f in ordered:
        rejected = False
        for base in baselines_sorted:
            if base == f:
                continue
            st, cs_v, rt_v = _pair_corr_status(f, base, cs_corr, ret_corr, max_cs_corr, max_ret_corr)
            if st == "redundant":
                eliminated[f] = (base, f"redundant_with_baseline:{base}(cs_corr={cs_v},ret_corr={rt_v})")
                rejected = True
                break
            if st == "insufficient_samples":
                eliminated[f] = (base, f"insufficient_corr_samples_with_baseline:{base}")
                rejected = True
                break
        if rejected:
            continue

        for rep in kept:
            st, cs_v, rt_v = _pair_corr_status(f, rep, cs_corr, ret_corr, max_cs_corr, max_ret_corr)
            if st == "redundant":
                eliminated[f] = (rep, f"redundant_with:{rep}(cs_corr={cs_v},ret_corr={rt_v})")
                rejected = True
                break
            if st == "insufficient_samples":
                eliminated[f] = (rep, f"insufficient_corr_samples_with:{rep}")
                rejected = True
                break
        if not rejected:
            kept.append(f)

    return kept, eliminated, clusters, factor_to_cluster


def orthogonalize_factor_panel(
    candidate_wide: pd.DataFrame,
    control_panels: Mapping[str, pd.DataFrame],
    obs_dates: Sequence[str],
    *,
    min_stocks: int = 20,
) -> pd.DataFrame:
    """Cross-sectionally orthogonalize candidate_wide against control_panels via OLS residuals."""
    if not control_panels:
        return candidate_wide.copy()

    control_names = sorted(control_panels.keys())
    cols = list(candidate_wide.columns)
    out_rows: list[pd.Series] = []

    for dt in obs_dates:
        if dt not in candidate_wide.index:
            out_rows.append(pd.Series(np.nan, index=cols, dtype=float))
            continue
        y_s = pd.to_numeric(candidate_wide.loc[dt], errors="coerce").astype(float)
        mask = pd.Series(np.isfinite(y_s.to_numpy(dtype=float)), index=cols, dtype=bool)

        ctrl_series: list[pd.Series] = []
        missing_date = False
        for cname in control_names:
            c_panel = control_panels[cname]
            if dt not in c_panel.index:
                missing_date = True
                break
            cs = pd.to_numeric(c_panel.loc[dt].reindex(cols), errors="coerce").astype(float)
            mask &= pd.Series(np.isfinite(cs.to_numpy(dtype=float)), index=cols, dtype=bool)
            ctrl_series.append(cs)

        if missing_date:
            out_rows.append(pd.Series(np.nan, index=cols, dtype=float))
            continue

        n_valid = int(mask.sum())
        if n_valid < min_stocks:
            out_rows.append(pd.Series(np.nan, index=cols, dtype=float))
            continue

        y = y_s.loc[mask].to_numpy(dtype=float)
        design_cols: list[np.ndarray] = [np.ones((n_valid, 1), dtype=float)]
        for cs in ctrl_series:
            arr = cs.loc[mask].to_numpy(dtype=float)
            std = float(arr.std(ddof=0))
            if std > 0.0:
                design_cols.append(((arr - float(arr.mean())) / std).reshape(-1, 1))

        X = np.hstack(design_cols)
        if n_valid <= X.shape[1]:
            out_rows.append(pd.Series(np.nan, index=cols, dtype=float))
            continue

        beta, _, _, _ = np.linalg.lstsq(X, y, rcond=None)
        resid = y - X @ beta
        res_s = pd.Series(np.nan, index=cols, dtype=float)
        res_s.loc[mask] = resid
        out_rows.append(res_s)

    return pd.DataFrame(out_rows, index=list(obs_dates), columns=cols, dtype=float)


def run_stepwise_incremental_test(
    ranked_candidates: Sequence[str],
    directed_panels: Mapping[str, pd.DataFrame],
    price_wide: pd.DataFrame,
    listed_wide: pd.DataFrame,
    calendar: Sequence[str],
    schedule: pd.DataFrame,
    obs_dates: Sequence[str],
    *,
    baseline_factors: Sequence[str] = (),
    universe_mask: pd.DataFrame | None = None,
    authorized_codes: Sequence[str] | None = None,
    min_stocks: int = 20,
    min_valid_periods: int = 20,
    horizon: int = 5,
    obs_freq: str = "daily",
    min_incremental_ic: float | None = 0.005,
    min_incremental_icir: float | None = None,
    min_incremental_nw_tstat: float | None = None,
) -> tuple[list[str], dict[str, str], pd.DataFrame]:
    """Stepwise orthogonal residual incremental test relative to baseline + already-accepted factors."""
    controls: dict[str, pd.DataFrame] = {}
    for b in sorted(set(str(x) for x in baseline_factors)):
        if b in directed_panels:
            controls[b] = directed_panels[b]

    accepted: list[str] = []
    rejected: dict[str, str] = {}
    log_rows: list[dict[str, Any]] = []

    for step_idx, cand in enumerate(ranked_candidates, start=1):
        cand_panel = directed_panels[cand]
        ctrl_names = sorted(controls.keys())
        if ctrl_names:
            eval_panel = orthogonalize_factor_panel(cand_panel, controls, obs_dates, min_stocks=min_stocks)
        else:
            eval_panel = cand_panel

        period_df = compute_ic_series(
            eval_panel,
            price_wide,
            listed_wide,
            calendar,
            schedule,
            universe_mask=universe_mask,
            min_stocks=min_stocks,
            authorized_codes=authorized_codes,
        )
        ic_res = summarize_ic_series(period_df, horizon=horizon, obs_freq=obs_freq)
        s = ic_res.summary

        valid_p = int(s["valid_periods"])
        r_ic = s["mean_rank_ic"]
        r_icir = s["rank_icir"]
        r_nw_t = s["nw_tstat"]

        reason = ""
        passed = True
        if valid_p < min_valid_periods or r_ic is None:
            passed = False
            reason = f"insufficient_orthogonal_samples(valid_periods={valid_p}<{min_valid_periods})"
        elif min_incremental_ic is not None and r_ic < min_incremental_ic:
            passed = False
            reason = f"failed_incremental_ic({r_ic:.6f}<{min_incremental_ic})"
        elif min_incremental_icir is not None and (r_icir is None or r_icir < min_incremental_icir):
            passed = False
            reason = f"failed_incremental_icir({r_icir}<{min_incremental_icir})"
        elif min_incremental_nw_tstat is not None and (r_nw_t is None or r_nw_t < min_incremental_nw_tstat):
            passed = False
            reason = f"failed_incremental_nw_tstat({r_nw_t}<{min_incremental_nw_tstat})"

        if passed:
            accepted.append(cand)
            controls[cand] = cand_panel
        else:
            rejected[cand] = reason

        log_rows.append(
            {
                "step": step_idx,
                "factor_name": cand,
                "controls": ",".join(ctrl_names),
                "n_controls": len(ctrl_names),
                "valid_periods": valid_p,
                "resid_rank_ic": r_ic,
                "resid_rank_icir": r_icir,
                "resid_nw_tstat": r_nw_t,
                "passed": passed,
                "reason": reason,
            }
        )

    log_df = pd.DataFrame(
        log_rows,
        columns=[
            "step",
            "factor_name",
            "controls",
            "n_controls",
            "valid_periods",
            "resid_rank_ic",
            "resid_rank_icir",
            "resid_nw_tstat",
            "passed",
            "reason",
        ],
    )
    return accepted, rejected, log_df
