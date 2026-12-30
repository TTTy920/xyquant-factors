"""Predeclared descriptive rules for a same-date group return profile."""

import numpy as np
import pandas as pd


MIN_COMPLETE_DATES = 5
MIN_SPREAD = 0.0001
STEP_TOLERANCE = 1e-12
THRESHOLD_DOMINANCE = 0.70


def classify_profile(profile):
    """Classify a complete, ascending-group profile in decimal returns."""
    values = np.asarray(profile, dtype=float)
    if len(values) < 2 or not np.isfinite(values).all():
        return {"shape": "insufficient", "turn_group": None}
    if np.ptp(values) < MIN_SPREAD:
        return {"shape": "flat", "turn_group": None}
    steps = np.diff(values)
    magnitude = np.abs(steps)
    largest = int(np.argmax(magnitude))
    increasing = steps >= -STEP_TOLERANCE
    decreasing = steps <= STEP_TOLERANCE
    if len(values) >= 3 and (increasing.all() or decreasing.all()):
        if magnitude[largest] >= THRESHOLD_DOMINANCE * magnitude.sum():
            return {
                "shape": "threshold_up" if steps[largest] > 0 else "threshold_down",
                "turn_group": largest + 2,
            }
    if increasing.all() or decreasing.all():
        return {
            "shape": "monotonic_up" if increasing.all() else "monotonic_down",
            "turn_group": None,
        }
    for label, turn, left, right, direction in (
        ("u_shape", int(np.argmin(values)), decreasing, increasing, 1),
        ("inverted_u", int(np.argmax(values)), increasing, decreasing, -1),
    ):
        if (
            0 < turn < len(values) - 1
            and left[:turn].all()
            and right[turn:].all()
            and min(direction * (values[0] - values[turn]),
                    direction * (values[-1] - values[turn])) >= MIN_SPREAD
        ):
            return {"shape": label, "turn_group": turn + 1}
    return {"shape": "mixed", "turn_group": None}


def summarize_shape(daily: pd.DataFrame, group_count: int) -> dict:
    """Restrict profile comparisons to dates on which every group has returns."""
    wide = daily.pivot(index="date", columns="group", values="excess_return")
    complete = wide.reindex(columns=range(1, group_count + 1)).dropna()
    profile = complete.mean(axis=0)
    result = {"shape": "insufficient", "turn_group": None}
    if len(complete) >= MIN_COMPLETE_DATES:
        result = classify_profile(profile)
    return {
        **result,
        "shape_date_count": len(complete),
        "shape_min_dates": MIN_COMPLETE_DATES,
        "shape_min_spread": MIN_SPREAD,
        "shape_group_profile": tuple(float(item) if pd.notna(item) else None for item in profile),
    }
