"""Self-contained runnable usage examples for factor_lab_engine."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .contracts import CostModel, LabConfig, SnapshotMeta
from .engine import FactorLabEngine


def build_synthetic_dataset(
    n_days: int = 120,
    n_stocks: int = 40,
    seed: int = 42,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, list[str], dict[str, list[str]]]:
    """Generate a deterministic synthetic A-share dataset matching the unified logical contract."""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2025-01-02", periods=n_days).strftime("%Y-%m-%d").tolist()
    codes = [f"{i:06d}.SZ" if i % 2 == 0 else f"60{i:04d}.SH" for i in range(1, n_stocks + 1)]
    industries = ["Tech", "Finance", "Consumer", "Healthcare"]
    stock_ind = {c: industries[idx % len(industries)] for idx, c in enumerate(codes)}
    stock_cap = {c: float(1e9 * (1.0 + (idx % 10))) for idx, c in enumerate(codes)}

    prices = np.full((n_days, n_stocks), 10.0, dtype=float)
    factor_vals = np.zeros((n_days, n_stocks), dtype=float)
    barra_beta = rng.normal(1.0, 0.2, size=(n_days, n_stocks))

    # Persistent factor that predicts forward returns with realistic noise
    signal = rng.normal(0.0, 1.0, size=n_stocks)
    for t in range(n_days):
        signal = 0.85 * signal + rng.normal(0.0, 0.5, size=n_stocks)
        factor_vals[t] = signal
        if t > 0:
            daily_ret = 0.002 * factor_vals[t - 1] + rng.normal(0.0, 0.015, size=n_stocks)
            prices[t] = prices[t - 1] * (1.0 + daily_ret)

    factor_rows = []
    market_rows = []
    exp_rows = []
    for t, d in enumerate(dates):
        for j, c in enumerate(codes):
            factor_rows.append({"date": d, "stock_code": c, "factor": "alpha_demo", "value": float(factor_vals[t, j])})
            market_rows.append({"date": d, "stock_code": c, "adj_close": float(prices[t, j]), "listed": 1})
            exp_rows.append(
                {
                    "date": d,
                    "stock_code": c,
                    "industry": stock_ind[c],
                    "float_cap": stock_cap[c] * (prices[t, j] / 10.0),
                    "barra_beta": float(barra_beta[t, j]),
                }
            )

    factor_df = pd.DataFrame(factor_rows)
    market_df = pd.DataFrame(market_rows)
    exposures_df = pd.DataFrame(exp_rows)
    universes = {"top20": codes[:20]}
    return factor_df, market_df, exposures_df, dates, universes


def run_quickstart_example() -> dict[str, object]:
    """Run an end-to-end research example returning downstream-ready payload."""
    factor_df, market_df, exposures_df, calendar, universes = build_synthetic_dataset()
    engine = FactorLabEngine(
        factor_df,
        market_df,
        calendar=calendar,
        exposures_df=exposures_df,
        universes=universes,
        snapshot_meta=SnapshotMeta(
            as_of_date=calendar[-1],
            snapshot_version="demo-v1",
            calendar_through=calendar[-1],
            price_through=calendar[-1],
            data_origin="synthetic_example",
        ),
    )

    config = LabConfig(
        obs_freq="weekly",
        horizons=(1, 5, 10, 20),
        rebalance_freq="monthly",
        neutralization_modes=("raw", "industry_cap", "industry_barra"),
        barra_columns=("barra_beta",),
        quantiles=(5, 10),
        min_stocks=10,
        universes=("all_a", "top20"),
        cost_model=CostModel(buy_fee=0.0003, sell_fee=0.0003, stamp_duty=0.0005, slippage_bps=5.0),
        include_legacy_rankic=True,
    )

    result = engine.evaluate_factor("alpha_demo", config)
    return result.to_downstream_payload(universe="all_a", mode="industry_cap", horizon=5)


if __name__ == "__main__":
    payload = run_quickstart_example()
    print("Factor:", payload["factor_name"], "| Mode:", payload["neutralization_mode"])
    print("IC Summary (h=5):", payload["ic_summary"])
    print("5-Group Monotonicity:", payload["quantile_summary"][5]["monotonicity"])
    print("Benchmark Info:", payload["metadata"]["benchmark_info"])
