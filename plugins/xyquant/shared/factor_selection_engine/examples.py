"""Self-contained synthetic usage examples for factor_selection_engine."""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..factor_lab_engine import CostModel, LabConfig, SnapshotMeta
from .contracts import RollingSpec, SelectionConfig, SelectionCriteria, SplitSpec
from .evaluator import evaluate_frozen_selection
from .rolling import export_downstream_rules, run_rolling_selection
from .selector import run_selection


def build_synthetic_multifactor_dataset(
    n_days: int = 160,
    n_stocks: int = 30,
    seed: int = 2025,
) -> tuple[pd.DataFrame, pd.DataFrame, list[str], dict[str, str]]:
    """Build a synthetic multi-factor dataset with strong, inverse, redundant, and noise factors."""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2024-01-02", periods=n_days).strftime("%Y-%m-%d").tolist()
    codes = [f"0000{i:02d}.SZ" if i <= 15 else f"6000{i:02d}.SH" for i in range(1, n_stocks + 1)]

    s_a = rng.normal(0.0, 1.0, size=(n_days, n_stocks))
    s_b = rng.normal(0.0, 1.0, size=(n_days, n_stocks))
    s_dup = 0.95 * s_a + rng.normal(0.0, 0.15, size=(n_days, n_stocks))
    s_inv = -s_b + rng.normal(0.0, 0.2, size=(n_days, n_stocks))
    s_noise = rng.normal(0.0, 1.0, size=(n_days, n_stocks))

    prices = np.full((n_days, n_stocks), 10.0, dtype=float)
    for t in range(1, n_days):
        ret = 0.004 * s_a[t - 1] + 0.003 * s_b[t - 1] + rng.normal(0.0, 0.015, size=n_stocks)
        prices[t] = prices[t - 1] * (1.0 + ret)

    f_rows, m_rows = [], []
    mats = {
        "alpha_strong": s_a,
        "alpha_orth": s_b,
        "alpha_dup": s_dup,
        "alpha_inverse": s_inv,
        "alpha_noise": s_noise,
    }
    for t, d in enumerate(dates):
        for j, c in enumerate(codes):
            m_rows.append({"date": d, "stock_code": c, "adj_close": float(prices[t, j]), "listed": 1})
            for fname, mat in mats.items():
                f_rows.append({"date": d, "stock_code": c, "factor": fname, "value": float(mat[t, j])})

    categories = {
        "alpha_strong": "momentum",
        "alpha_orth": "value",
        "alpha_dup": "momentum",
        "alpha_inverse": "reversal",
        "alpha_noise": "quality",
    }
    return pd.DataFrame(f_rows), pd.DataFrame(m_rows), dates, categories


def run_quickstart_selection() -> dict[str, object]:
    """End-to-end fixed-split selection -> freeze -> independent OOS evaluation -> downstream export."""
    factor_df, market_df, cal, categories = build_synthetic_multifactor_dataset()
    split = SplitSpec(
        train_start=cal[0],
        train_end=cal[99],
        test_start=cal[105],
        test_end=cal[-1],
        embargo_days=5,
    )
    lab_cfg = LabConfig(
        obs_freq="daily",
        horizons=(1,),
        rebalance_freq="weekly",
        quantiles=(5,),
        min_stocks=10,
        cost_model=CostModel(0.0003, 0.0003, 0.0005, 5.0),
    )
    sel_cfg = SelectionConfig(
        lab_config=lab_cfg,
        target_horizon=1,
        quantile_groups=5,
        criteria=SelectionCriteria(
            min_valid_periods=20,
            min_abs_rank_ic=0.03,
            min_rank_icir=0.1,
            min_positive_ratio=0.5,
            max_cs_corr=0.7,
            max_ret_corr=0.7,
            min_incremental_ic=0.01,
        ),
    )
    sel_res = run_selection(
        factor_df,
        market_df,
        split,
        sel_cfg,
        calendar=cal,
        factor_categories=categories,
        snapshot_meta=SnapshotMeta(snapshot_version="demo-sel-v1", data_origin="synthetic"),
    )
    oos_res = evaluate_frozen_selection(
        sel_res.frozen_spec,
        factor_df,
        market_df,
        eval_start=split.test_start,
        eval_end=split.test_end,
        config=sel_cfg,
        calendar=cal,
        all_candidate_directions=sel_res.all_candidate_directions,
        enforce_embargo_days=split.embargo_days,
    )
    return export_downstream_rules(sel_res, oos_res)
