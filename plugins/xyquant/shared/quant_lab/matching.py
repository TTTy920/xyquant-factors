"""Prospective, date-local comparison pairs for Quant Lab hypotheses."""
from __future__ import annotations

from math import isfinite, log

import numpy as np
import pandas as pd


_PAIR_COLUMNS = [
    "date", "treated_code", "control_code", "industry",
    "treated_cap", "control_cap", "log_cap_distance",
]
_DIAGNOSTIC_COLUMNS = [
    "date", "stock_code", "role", "industry", "cap", "status",
]


def match_controls(spec, inputs):
    """Greedy same-industry nearest log-cap pairing without replacement.

    candidates contains date, stock_code, role (treated/control), industry,
    and cap. The caller must provide signal-time covariates. Matching uses no
    outcome columns. The size-ratio limit is symmetric and inclusive.
    """
    cutoff = pd.Timestamp(spec["as_of"])
    if pd.isna(cutoff) or cutoff.tz is not None or cutoff != cutoff.normalize():
        raise ValueError("as_of must be a timezone-naive session date")
    ratio = spec.get("max_cap_ratio", 1.5)
    if type(ratio) not in (int, float) or not isfinite(ratio) or ratio < 1:
        raise ValueError("max_cap_ratio must be finite and at least 1")
    frame = inputs.get("candidates")
    columns = ["date", "stock_code", "role", "industry", "cap"]
    if not isinstance(frame, pd.DataFrame) or not frame.columns.is_unique or not set(columns) <= set(frame):
        raise ValueError("candidates requires date, stock_code, role, industry and cap")
    dates = pd.DatetimeIndex(pd.to_datetime(frame["date"], errors="raise"))
    if dates.tz is not None or dates.hasnans or not dates.equals(dates.normalize()):
        raise ValueError("candidates.date must contain timezone-naive session dates")
    observed = dates <= cutoff
    frame = frame.loc[observed, columns].assign(date=dates[observed])
    if frame.duplicated(["date", "stock_code"]).any():
        raise ValueError("duplicate matching candidate keys")
    if not frame["role"].isin(["treated", "control"]).all():
        raise ValueError("role must be treated or control")
    if not frame["stock_code"].map(lambda value: isinstance(value, str) and bool(value.strip())).all():
        raise ValueError("matching stock_code must be a nonempty string")

    pairs = []
    diagnostics = []
    cap = pd.to_numeric(frame["cap"], errors="raise").astype(float)
    valid_cap = np.isfinite(cap) & cap.gt(0)
    valid_industry = frame["industry"].map(lambda value: isinstance(value, str) and bool(value.strip())).astype(bool)
    frame = frame.assign(cap=cap, status=np.select(
        [~valid_industry & ~valid_cap, ~valid_industry, ~valid_cap],
        ["missing_industry_and_cap", "missing_industry", "missing_cap"], default="unmatched",
    )).sort_values(["date", "stock_code"])
    for date, daily in frame.groupby("date", sort=True):
        statuses = daily.set_index("stock_code")["status"].to_dict()
        valid = daily.loc[daily["status"].eq("unmatched")]
        for industry, sector in valid.groupby("industry", sort=True):
            controls = sector.loc[sector["role"].eq("control")]
            control_codes = controls["stock_code"].to_list()
            control_caps = controls["cap"].to_list()
            control_logs = np.array([log(cap) for cap in control_caps])
            remaining = len(control_codes)
            for treated in sector.loc[sector["role"].eq("treated")].itertuples(index=False):
                if remaining == 0:
                    statuses[treated.stock_code] = "no_available_control"
                    continue
                distances = np.abs(log(treated.cap) - control_logs)
                # The sector preserves stock-code order, so the first
                # minimum applies the lexical tie-break. Consumed controls
                # have infinite distance and cannot win while any remain.
                nearest = int(distances.argmin())
                code, control_cap = control_codes[nearest], control_caps[nearest]
                if max(treated.cap, control_cap) / min(treated.cap, control_cap) > ratio:
                    statuses[treated.stock_code] = "outside_cap_caliper"
                    continue
                control_logs[nearest] = np.inf
                remaining -= 1
                statuses[code] = statuses[treated.stock_code] = "matched"
                pairs.append((date, treated.stock_code, code, industry, treated.cap, control_cap, distances[nearest]))
        diagnostics.extend(
            (date, row.stock_code, row.role, row.industry, row.cap, statuses[row.stock_code])
            for row in daily.itertuples(index=False)
        )
    return {
        "summary": {"pairs": len(pairs), "max_cap_ratio": ratio},
        "tables": {
            "matches": pd.DataFrame(pairs, columns=_PAIR_COLUMNS).sort_values(["date", "treated_code"]),
            "matching_candidates": pd.DataFrame(diagnostics, columns=_DIAGNOSTIC_COLUMNS),
        },
        "warnings": [],
    }
