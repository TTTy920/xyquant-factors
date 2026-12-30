"""Cross-sectional factor neutralization (raw vs industry / market_cap / Barra)."""
from __future__ import annotations

from typing import Any, Mapping

import numpy as np
import pandas as pd

from .contracts import DataContractError, NEUTRALIZATION_MODES


def neutralize_cross_section(
    factor_s: pd.Series,
    *,
    mode: str = "raw",
    industry: pd.Series | None = None,
    float_cap: pd.Series | None = None,
    barra: pd.DataFrame | None = None,
    min_stocks: int = 20,
) -> tuple[pd.Series, dict[str, Any]]:
    """Cross-sectionally neutralize a single date's factor Series via OLS residuals.

    Never mutates input; missing/invalid exposure values are dropped explicitly and
    tracked in diagnostics so raw vs neutralized sample denominators stay transparent.
    """
    if mode not in NEUTRALIZATION_MODES:
        raise DataContractError(f"invalid neutralization mode: {mode}")

    factor = pd.to_numeric(factor_s, errors="coerce").astype(float)
    valid_factor = np.isfinite(factor.to_numpy(dtype=float))
    n_input = int(valid_factor.sum())

    if mode == "raw":
        out = factor.where(np.isfinite(factor), np.nan)
        diag = {
            "n_input": n_input,
            "n_valid": n_input,
            "n_dropped_exposure": 0,
            "n_regressors": 0,
            "r2": None,
            "rank_deficient": False,
            "status": "ok" if n_input >= min_stocks else "insufficient_stocks",
        }
        return out, diag

    need_ind = mode in ("industry", "industry_cap", "industry_barra")
    need_cap = mode in ("market_cap", "industry_cap")
    need_barra = mode in ("barra", "industry_barra")

    if need_ind and industry is None:
        raise DataContractError(f"neutralization mode {mode!r} requires industry exposures")
    if need_cap and float_cap is None:
        raise DataContractError(f"neutralization mode {mode!r} requires float_cap exposures")
    if need_barra and (barra is None or barra.shape[1] == 0):
        raise DataContractError(f"neutralization mode {mode!r} requires non-empty barra exposures")

    idx = factor.index
    mask = pd.Series(valid_factor, index=idx, dtype=bool)

    ind_aligned: pd.Series | None = None
    if need_ind:
        assert industry is not None
        ind_aligned = industry.reindex(idx)
        ind_valid = ind_aligned.notna() & (ind_aligned.astype(str).str.strip() != "")
        mask &= ind_valid

    log_cap: pd.Series | None = None
    if need_cap:
        assert float_cap is not None
        cap_aligned = pd.to_numeric(float_cap.reindex(idx), errors="coerce").astype(float)
        cap_valid = np.isfinite(cap_aligned.to_numpy(dtype=float)) & (cap_aligned.to_numpy(dtype=float) > 0.0)
        mask &= pd.Series(cap_valid, index=idx, dtype=bool)
        with np.errstate(divide="ignore", invalid="ignore"):
            log_cap = pd.Series(np.where(cap_valid, np.log(cap_aligned.to_numpy(dtype=float)), np.nan), index=idx)

    barra_aligned: pd.DataFrame | None = None
    if need_barra:
        assert barra is not None
        barra_aligned = barra.reindex(idx).apply(pd.to_numeric, errors="coerce").astype(float)
        barra_valid = np.isfinite(barra_aligned.to_numpy(dtype=float)).all(axis=1)
        mask &= pd.Series(barra_valid, index=idx, dtype=bool)

    n_valid = int(mask.sum())
    n_dropped_exposure = n_input - n_valid
    out = pd.Series(np.nan, index=idx, dtype=float)

    if n_valid < min_stocks:
        diag = {
            "n_input": n_input,
            "n_valid": n_valid,
            "n_dropped_exposure": n_dropped_exposure,
            "n_regressors": 0,
            "r2": None,
            "rank_deficient": False,
            "status": "insufficient_stocks",
        }
        return out, diag

    y = factor.loc[mask].to_numpy(dtype=float)
    design_cols: list[np.ndarray] = [np.ones((n_valid, 1), dtype=float)]

    if need_ind:
        assert ind_aligned is not None
        cats = ind_aligned.loc[mask].astype(str)
        dummies = pd.get_dummies(cats, drop_first=True, dtype=float)
        if dummies.shape[1] > 0:
            design_cols.append(dummies.to_numpy(dtype=float))

    if need_cap:
        assert log_cap is not None
        c = log_cap.loc[mask].to_numpy(dtype=float)
        c_std = float(c.std(ddof=0))
        if c_std > 0.0:
            design_cols.append(((c - float(c.mean())) / c_std).reshape(-1, 1))

    if need_barra:
        assert barra_aligned is not None
        b_mat = barra_aligned.loc[mask].to_numpy(dtype=float)
        for j in range(b_mat.shape[1]):
            col = b_mat[:, j]
            col_std = float(col.std(ddof=0))
            if col_std > 0.0:
                design_cols.append(((col - float(col.mean())) / col_std).reshape(-1, 1))

    X = np.hstack(design_cols)
    n_regressors = int(X.shape[1])

    if n_valid <= n_regressors:
        diag = {
            "n_input": n_input,
            "n_valid": n_valid,
            "n_dropped_exposure": n_dropped_exposure,
            "n_regressors": n_regressors,
            "r2": None,
            "rank_deficient": True,
            "status": "overparameterized",
        }
        return out, diag

    beta, _, rank, _ = np.linalg.lstsq(X, y, rcond=None)
    y_hat = X @ beta
    resid = y - y_hat

    ss_tot = float(np.sum((y - float(y.mean())) ** 2))
    ss_res = float(np.sum(resid ** 2))
    r2 = float(max(0.0, min(1.0, 1.0 - ss_res / ss_tot))) if ss_tot > 0.0 else None

    out.loc[mask] = resid
    diag = {
        "n_input": n_input,
        "n_valid": n_valid,
        "n_dropped_exposure": n_dropped_exposure,
        "n_regressors": n_regressors,
        "r2": r2,
        "rank_deficient": bool(rank < n_regressors),
        "status": "ok",
    }
    return out, diag


def neutralize_panel(
    factor_wide: pd.DataFrame,
    *,
    mode: str = "raw",
    industry_wide: pd.DataFrame | None = None,
    float_cap_wide: pd.DataFrame | None = None,
    barra_panels: Mapping[str, pd.DataFrame] | None = None,
    min_stocks: int = 20,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Neutralize a date x stock_code factor panel cross-section by cross-section."""
    if mode not in NEUTRALIZATION_MODES:
        raise DataContractError(f"invalid neutralization mode: {mode}")

    if factor_wide.empty:
        empty_diag = pd.DataFrame(
            columns=["date", "n_input", "n_valid", "n_dropped_exposure", "n_regressors", "r2", "rank_deficient", "status"]
        )
        return factor_wide.copy(), empty_diag

    out_rows: list[pd.Series] = []
    diag_rows: list[dict[str, Any]] = []
    barra_keys = list(barra_panels.keys()) if barra_panels else []

    for dt in factor_wide.index:
        fac_s = factor_wide.loc[dt]
        ind_s = industry_wide.loc[dt] if (industry_wide is not None and dt in industry_wide.index) else (
            pd.Series(dtype=object) if industry_wide is not None else None
        )
        cap_s = float_cap_wide.loc[dt] if (float_cap_wide is not None and dt in float_cap_wide.index) else (
            pd.Series(dtype=float) if float_cap_wide is not None else None
        )
        barra_df = None
        if barra_panels is not None:
            b_dict = {}
            for k in barra_keys:
                panel = barra_panels[k]
                b_dict[k] = panel.loc[dt] if dt in panel.index else pd.Series(np.nan, index=fac_s.index, dtype=float)
            barra_df = pd.DataFrame(b_dict)

        res_s, diag = neutralize_cross_section(
            fac_s,
            mode=mode,
            industry=ind_s,
            float_cap=cap_s,
            barra=barra_df,
            min_stocks=min_stocks,
        )
        out_rows.append(res_s)
        diag["date"] = dt
        diag_rows.append(diag)

    out_wide = pd.DataFrame(out_rows, index=factor_wide.index, columns=factor_wide.columns)
    diag_df = pd.DataFrame(diag_rows)[
        ["date", "n_input", "n_valid", "n_dropped_exposure", "n_regressors", "r2", "rank_deficient", "status"]
    ]
    return out_wide, diag_df
