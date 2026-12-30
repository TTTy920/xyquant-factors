"""Replay RC10 rule strategies and measure one-at-a-time ablations."""

from __future__ import annotations

from copy import deepcopy
import json
from math import sqrt

import numpy as np
import pandas as pd

from .contracts import iso_date, json_copy, validate_inputs
from .robustness import stability


def _baseline_strategy(spec):
    if not isinstance(spec, dict):
        raise ValueError("spec must be a JSON object")
    iso_date(spec.get("as_of"), "as_of")
    strategy = spec.get("strategy")
    if not isinstance(strategy, dict) or not all(
        isinstance(strategy.get(key), dict) for key in ("rule", "backtest")
    ):
        raise ValueError("strategy requires the original RC10 rule and backtest objects")
    start = iso_date(strategy["backtest"].get("start"), "strategy.backtest.start")
    end = iso_date(strategy["backtest"].get("end"), "strategy.backtest.end")
    if not start <= end <= spec["as_of"]:
        raise ValueError("strategy backtest window must be ordered and at or before as_of")
    window_dates = spec.get("stability_window_dates", 20)
    if type(window_dates) is not int or window_dates < 1:
        raise ValueError("stability_window_dates must be a positive integer")
    return json_copy(strategy)


def _performance(daily):
    returns = pd.to_numeric(daily["daily_return"], errors="raise")
    growth = (1 + returns).cumprod()
    peak = growth.cummax().clip(lower=1)
    volatility = returns.std()
    total_return = float(growth.iloc[-1] - 1)
    return {
        "sessions": len(daily),
        "total_return": total_return,
        "net_sharpe": float(sqrt(252) * returns.mean() / volatility) if volatility > 0 else None,
        "max_drawdown": float((growth / peak - 1).min()),
        "fees": float(daily["fees"].sum()),
        "total_turnover": float(daily["turnover"].sum()),
        "average_turnover": float(daily["turnover"].mean()),
    }


def _replay(spec, inputs, strategy):
    from .adapters import run_strategy_backtest

    result = run_strategy_backtest({**strategy, "as_of": spec["as_of"]}, inputs)
    daily = result["tables"]["daily"]
    if daily.empty:
        raise ValueError("RC10 produced an empty daily ledger")
    dates = pd.to_datetime(daily["date"], errors="raise")
    if dates.isna().any() or not dates.is_monotonic_increasing or dates.duplicated().any():
        raise ValueError("RC10 ledger dates must be unique and chronological")
    if dates.iloc[-1] > pd.Timestamp(strategy["backtest"]["end"]):
        raise ValueError("RC10 ledger extends beyond the strategy window")
    accounting = daily[["daily_return", "turnover", "fees"]].to_numpy(dtype=float, na_value=np.nan)
    if not np.isfinite(accounting).all():
        raise ValueError("RC10 ledger has invalid daily returns, turnover or fees")
    years = [{"year": int(year), **_performance(rows)} for year, rows in daily.groupby(dates.dt.year)]
    yearly_returns = pd.Series([row["total_return"] for row in years], dtype=float)
    windows = stability(
        {"as_of": spec["as_of"], "window_dates": spec.get("stability_window_dates", 20)},
        {"returns": pd.DataFrame({"date": dates, "return": accounting[:, 0]}), "calendar": dates.to_frame("date")},
    )
    window_summary = windows["summary"]["hypotheses"][0].copy()
    del window_summary["hypothesis"]
    return {
        "tables": result["tables"],
        "warnings": [*result["warnings"], *windows["warnings"]],
        "dates": tuple(dates),
        "metrics": _performance(daily),
        "years": years,
        "stability": {
            "years": len(years),
            "positive_year_fraction": float(yearly_returns.gt(0).mean()),
            "worst_year_return": float(yearly_returns.min()),
            "yearly_return_std": float(yearly_returns.std()) if len(years) > 1 else None,
            **window_summary,
        },
        "stability_windows": windows["tables"]["windows"].drop(columns="hypothesis"),
    }


def _run_attempt(spec, inputs, strategy, attempt_id, kind, name, reference=None):
    attempt = {
        "attempt_id": attempt_id,
        "kind": kind,
        "name": name,
        "strategy_json": json.dumps(strategy, ensure_ascii=False, sort_keys=True, allow_nan=False),
    }
    try:
        run = _replay(spec, inputs, strategy)
        if reference is not None and run["dates"] != reference["dates"]:
            raise ValueError("daily sessions differ from original strategy")
    except (ValueError, TypeError, KeyError, RuntimeError, ArithmeticError) as exc:
        # Even a failed strategy consumes its slot and remains visible in the ledger.
        return {**attempt, "status": "failed", "error": str(exc), "error_type": type(exc).__name__}, None
    if reference is not None:
        del run["tables"]
        del run["dates"]
    return {**attempt, "status": "ok", "error": None}, run


def _result(summary, attempts, runs, baseline):
    comparison = []
    attempt_audit = []
    yearly = []
    stability_rows = []
    stability_windows = []
    warnings = []
    tables = {}
    if baseline is not None:
        tables.update(baseline["tables"])
    for attempt, run in zip(attempts, runs):
        # A persists step summaries even when later steps replace the returned tables.
        audit = {key: value for key, value in attempt.items() if key != "strategy_json"}
        attempt_audit.append(audit)
        if run is None:
            continue
        attempt_id = attempt["attempt_id"]
        metrics = run["metrics"]
        comparison.append({
            "attempt_id": attempt_id,
            **metrics,
            "net_return_delta": metrics["total_return"] - baseline["metrics"]["total_return"],
        })
        audit["total_return"] = metrics["total_return"]
        audit["net_sharpe"] = metrics["net_sharpe"]
        yearly.extend({"attempt_id": attempt_id, **row} for row in run["years"])
        stability_rows.append({"attempt_id": attempt_id, **run["stability"]})
        stability_windows.append(run["stability_windows"].assign(attempt_id=attempt_id))
        warnings.extend(f"{attempt_id}: {message}" for message in run["warnings"])
    failed = sum(row["status"] == "failed" for row in attempts)
    if failed:
        warnings.append(f"{failed} strategy replay(s) failed. See attempts for details.")
    if stability_rows and stability_rows[0]["years"] < 2:
        warnings.append("Multiple calendar years are required to estimate yearly return dispersion.")
    tables.update(
        attempts=pd.DataFrame(attempts), comparison=pd.DataFrame(comparison),
        yearly=pd.DataFrame(yearly), stability=pd.DataFrame(stability_rows),
        stability_windows=pd.concat(stability_windows, ignore_index=True) if stability_windows else pd.DataFrame(),
    )
    return {
        "summary": {**summary, "failed_attempts": failed, "attempt_audit": attempt_audit},
        "tables": tables,
        "warnings": warnings,
    }


def diagnose_strategy(spec, inputs):
    """Compare the unmodified original recipe against each single-component removal."""
    strategy = _baseline_strategy(spec)
    validate_inputs(inputs)
    attempt, baseline = _run_attempt(spec, inputs, strategy, "baseline", "baseline", "original")
    attempts, runs = [attempt], [baseline]
    if baseline is not None:
        for component in ("score", "conditions"):
            for index, item in enumerate(strategy["rule"].get(component, [])):
                name = f"{component}.{index} ({item['id']})"
                trial = deepcopy(strategy)
                del trial["rule"][component][index]
                attempt, run = _run_attempt(
                    spec, inputs, trial, f"ablation-{len(attempts)}", "ablation", name, baseline,
                )
                attempts.append(attempt)
                runs.append(run)
    summary = {
        "as_of": spec["as_of"],
        "strategy": strategy if baseline is not None else None,
        "status": "diagnosed" if baseline is not None else "baseline_failed",
        "ablation_attempts": len(attempts) - 1,
    }
    return _result(summary, attempts, runs, baseline)
