"""Descriptive chronological stability diagnostics on date-weighted returns."""

import numpy as np
import pandas as pd

from .isolation import _nonnegative_integer
from .statistics import _daily_returns


def stability(spec, inputs):
    """Summarize disjoint date windows and sensitivity to omitting one window."""
    window_dates = _nonnegative_integer(spec.get("window_dates", 20), "window_dates")
    min_windows = _nonnegative_integer(spec.get("min_windows", 2), "min_windows")
    if window_dates < 1 or min_windows < 2:
        raise ValueError("window_dates must be positive and min_windows must be at least 2")
    daily, family, warnings = _daily_returns(spec, inputs)
    summaries = []
    windows = []
    for hypothesis in family:
        cohort = daily.loc[daily["hypothesis"].eq(hypothesis)]
        dates = cohort["date"].tolist()
        values = cohort["value"].to_numpy(dtype=float)
        n = len(values)
        window_means = []
        omitted_means = []
        total = float(values.sum())
        for offset in range(0, n, window_dates):
            block = values[offset:offset + window_dates]
            mean = float(block.mean())
            complete = len(block) == window_dates
            windows.append({
                "hypothesis": hypothesis,
                "start": dates[offset],
                "end": dates[offset + len(block) - 1],
                "n_dates": len(block),
                "mean_return": mean,
                "complete": complete,
            })
            if complete:
                window_means.append(mean)
                if n > len(block):
                    omitted_means.append((total - float(block.sum())) / (n - len(block)))
        enough = len(window_means) >= min_windows
        summaries.append({
            "hypothesis": hypothesis,
            "n_dates": n,
            "complete_windows": len(window_means),
            "status": "ok" if enough else "insufficient_windows",
            "positive_date_share": float(np.mean(values > 0)) if n else None,
            "positive_window_share": float(np.mean(np.asarray(window_means) > 0)) if enough else None,
            "negative_window_share": float(np.mean(np.asarray(window_means) < 0)) if enough else None,
            "window_mean_sd": float(np.std(window_means, ddof=1)) if enough else None,
            "worst_window_mean": min(window_means) if enough else None,
            "best_window_mean": max(window_means) if enough else None,
            "leave_one_window_out_low": min(omitted_means) if enough else None,
            "leave_one_window_out_high": max(omitted_means) if enough else None,
        })
    return {
        "summary": {"window_dates": window_dates, "min_windows": min_windows, "hypotheses": summaries},
        "tables": {"windows": pd.DataFrame(windows), "stability": pd.DataFrame(summaries)},
        "warnings": warnings,
    }
