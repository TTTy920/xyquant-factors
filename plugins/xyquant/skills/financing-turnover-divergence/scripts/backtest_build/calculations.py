import math
from decimal import ROUND_HALF_UP, Decimal
from itertools import groupby
from statistics import NormalDist

import numpy as np
import pandas as pd

from .sources import (
    ASSETS, BOND_CODES, DIRECTIONS, EQUITY_CODES, INDUSTRIES, INDUSTRY_ORDER,
    SIGNAL_FIELDS, SMA_WINDOW, START, WINDOWS, Sources,
)


STATE_LABELS = {**DIRECTIONS, "neutral": "未发生背离", "unavailable": "不可判定"}
PANEL_CODES = {
    "credit": BOND_CODES,
    "scale": ["000300", "932000"],
    "style": ["399371", "399370"],
    **{name: [code, "000985"] for code, name in INDUSTRIES.items()},
}
HEATMAP_PRECISION = Decimal("0.01")
DISPLAY_TIE_LIMIT = float(HEATMAP_PRECISION) / 2
ALPHA = 0.05


def classify(changes, confirmed, cutoff):
    a, b = changes.financing, changes.turnover
    states = pd.Series("neutral", index=changes.index)
    valid = a.notna() & b.notna()
    states.loc[~valid] = "unavailable"
    states.loc[a.gt(0) & b.lt(0)] = "upDown"
    states.loc[a.lt(0) & b.gt(0)] = "downUp"
    in_scope = confirmed.between(START, cutoff)
    onset = states.ne(states.shift())
    masks = {name: states.eq(name) & onset & in_scope for name in DIRECTIONS}
    masks["neutral"] = states.eq("neutral") & in_scope
    masks["global"] = valid & in_scope
    return states, masks


def returns_by_window(opens, closes, bond_prices):
    days = pd.Series(opens.index, index=opens.index)
    entries = opens.shift(-1)
    joint_closes = bond_prices.shift(-1)
    shares = {
        window: (closes.shift(-window) / entries - 1, days.shift(-1), days.shift(-window))
        for window in WINDOWS
    }
    bonds = {
        window: (bond_prices.shift(-(window + 1)) / joint_closes - 1, days.shift(-1), days.shift(-(window + 1)))
        for window in WINDOWS
    }
    return shares, bonds


def panel_stats(shares, bonds, masks):
    panels = {}
    for state, mask in masks.items():
        windows = {}
        for window in WINDOWS:
            rows = {}
            for panel, (left, right) in PANEL_CODES.items():
                data = bonds if panel == "credit" else shares
                pair = data[window][0].loc[mask, [left, right]].dropna()
                if pair.empty:
                    raise ValueError(f"{state} / {window}日 / {panel} 没有配对收益")
                a, b = pair[left], pair[right]
                spread = a - b
                statistics = [a.mean(), b.mean(), spread.mean(), a.median(), b.median(), spread.median()]
                rows[panel] = [*[round(100 * number, 6) for number in statistics], len(spread)]
            windows[str(window)] = rows
        panels[state] = windows
    return panels


def industry_leaders(shares, masks):
    leaders = {state: {} for state in DIRECTIONS}
    for state, windows in leaders.items():
        for window, (values, _, _) in shares.items():
            matched = values.loc[masks[state], [*INDUSTRIES, "000985"]].dropna()
            if matched.empty:
                raise ValueError(f"{state} / {window}日没有 31 个行业共同覆盖的收益样本")
            excess = matched[list(INDUSTRIES)].sub(matched["000985"], axis=0).mean()
            ordered = excess.sort_values(ascending=False, kind="stable")
            gaps = 100 * (ordered.iloc[0] - ordered)
            windows[str(window)] = {
                "names": [INDUSTRIES[code] for code in gaps.index[gaps.lt(DISPLAY_TIE_LIMIT)]],
                "n": len(matched),
            }
    return leaders


def hac_test(returns, event_mask, control_mask, lag):
    valid = np.isfinite(returns)
    event_mask = event_mask & valid
    control_mask = control_mask & valid
    event_returns = returns[event_mask]
    control_returns = returns[control_mask]
    event_n, control_n = len(event_returns), len(control_returns)
    if min(event_n, control_n) < 2:
        raise ValueError("检验需要至少两个背离和未背离样本")
    event_mean, control_mean = float(event_returns.mean()), float(control_returns.mean())
    effect = event_mean - control_mean
    # Preserve excluded trading dates in the lag indexing, as in the existing HAC estimates.
    scores = np.zeros(len(returns))
    scores[event_mask] = (event_returns - event_mean) / event_n
    scores[control_mask] = -(control_returns - control_mean) / control_n
    variance = float(scores @ scores)
    for offset in range(1, lag + 1):
        weight = 1 - offset / (lag + 1)
        variance += 2 * weight * float(scores[offset:] @ scores[:-offset])
    if not math.isfinite(variance) or variance <= 0:
        raise ValueError("HAC 方差无有效估计")
    standard_error = math.sqrt(variance)
    normal_critical = NormalDist().inv_cdf(1 - ALPHA / 2)
    return {
        "eventN": event_n, "controlN": control_n,
        "eventMean": event_mean, "controlMean": control_mean,
        "effect": effect, "low": effect - normal_critical * standard_error,
        "high": effect + normal_critical * standard_error,
        "p": math.erfc(abs(effect / standard_error) / math.sqrt(2)), "lag": lag,
    }


def holm(tests, field):
    largest = 0.0
    for rank, test in enumerate(sorted(tests, key=lambda row: row["p"])):
        largest = max(largest, min(1.0, (len(tests) - rank) * test["p"]))
        test[field] = largest


def test_effects(shares, bonds, masks):
    by_family = {key: [] for key in ["credit", "scale", "style", "industry"]}
    for panel, (left, right) in PANEL_CODES.items():
        family = panel if panel in by_family else "industry"
        data = bonds if panel == "credit" else shares
        for window in WINDOWS:
            prices = data[window][0]
            spread = (100 * (prices[left] - prices[right])).to_numpy()
            for state in DIRECTIONS:
                test = hac_test(spread, masks[state].to_numpy(), masks["neutral"].to_numpy(), max(SMA_WINDOW, window))
                by_family[family].append({"panel": panel, "state": state, "days": window, **test})
    tests = [test for family in by_family.values() for test in family]
    holm(tests, "pOverall")
    for family in by_family.values():
        holm(family, "pAdjusted")
    return {"alpha": ALPHA, "tests": tests}


def summarize_comparison(shares, bonds, states, masks, old_states, old_masks, panels):
    eligible = masks["global"] | old_masks["global"]
    changed = states.ne(old_states)
    for state in masks:
        changed |= masks[state].ne(old_masks[state])
    changed_days = int((changed & eligible).sum())
    changed_cells, max_change = 0, Decimal(0)
    if changed_days:
        old_panels = panel_stats(shares, bonds, old_masks)
        for state, windows in panels.items():
            for window, rows in windows.items():
                for key, row in rows.items():
                    previous = old_panels[state][window][key]
                    for number, old_number in zip(row[:6], previous[:6], strict=True):
                        shown = Decimal(str(number)).quantize(HEATMAP_PRECISION, rounding=ROUND_HALF_UP)
                        old_shown = Decimal(str(old_number)).quantize(HEATMAP_PRECISION, rounding=ROUND_HALF_UP)
                        delta = abs(shown - old_shown)
                        changed_cells += int(delta != 0)
                        max_change = max(delta, max_change)
    return {
        "eligibleDays": int(masks["global"].sum()),
        "changedDays": changed_days,
        "upDownEvents": int(masks["upDown"].sum()),
        "downUpEvents": int(masks["downUp"].sum()),
        "changedCells": changed_cells,
        "maxDisplayChange": float(max_change),
    }


def episode_details(closing_prices, shares, bonds, levels, averages, changes, confirmed, states, masks, cutoff):
    calendar = closing_prices.index
    episodes, forward, episode_ids = [], [], {}
    for direction, days in groupby(calendar, key=states.get):
        if direction not in DIRECTIONS:
            continue
        span = list(days)
        first = span[0]
        if not masks[direction].at[first]:
            continue
        confirmed_span = [day for day in span if masks["global"].at[day]]
        last = confirmed_span[-1]
        identifier = first.strftime("D%Y%m%d")
        label = STATE_LABELS[direction]
        episode_ids.update(dict.fromkeys(confirmed_span, identifier))
        price_start = calendar[calendar.get_loc(first) - 1]
        performance = closing_prices.loc[last] / closing_prices.loc[price_start] - 1
        status = "样本末仍在延续" if span[-1] == calendar[-1] else "样本内结束"
        episodes.append([
            identifier, label, first, last, len(confirmed_span), confirmed.at[first], confirmed.at[last],
            status, price_start, last, *performance.tolist(),
        ])
        for window in WINDOWS:
            stock_return, stock_start, stock_end = shares[window]
            bond_return, bond_start, bond_end = bonds[window]
            forward.append([
                identifier, label, first, window,
                stock_start.at[first], stock_end.at[first], bond_start.at[first], bond_end.at[first],
                *bond_return.loc[first, BOND_CODES], *stock_return.loc[first, EQUITY_CODES],
            ])

    daily = []
    starting_days = masks["upDown"] | masks["downUp"]
    for day in calendar:
        confirmation = confirmed.at[day]
        if pd.isna(confirmation):
            label = "样本末未确认"
        elif confirmation < START:
            label = "样本前预热"
        else:
            label = STATE_LABELS[states.at[day]]
        daily.append([
            day, confirmation, *levels.loc[day], *averages.loc[day], *changes.loc[day],
            label, episode_ids.get(day), "是" if starting_days.at[day] else None,
        ])
    if len(episodes) != int(starting_days.sum()) or len(forward) != len(episodes) * len(WINDOWS):
        raise ValueError("事件区间和观察窗口明细数量不一致")
    eligible_dates = calendar[masks["global"]]
    return {
        "assetColumns": [{"code": code, "name": name} for code, name in ASSETS.items()],
        "episodes": episodes,
        "forward": forward,
        "signals": daily,
        "metadata": {
            "start": START, "cutoff": cutoff, "averageWindow": SMA_WINDOW,
            "lastEligibleObservation": eligible_dates[-1], "lastObservation": calendar[-1],
            "lastObservationState": STATE_LABELS[states.iloc[-1]],
            "eventCounts": {label: int(masks[state].sum()) for state, label in DIRECTIONS.items()},
            "eligibleDays": len(eligible_dates), "divergentDays": len(episode_ids),
            "neutralDays": int(masks["neutral"].sum()),
        },
    }


def backtest(sources: Sources):
    levels = sources.signals[SIGNAL_FIELDS]
    averages = levels.rolling(SMA_WINDOW, min_periods=SMA_WINDOW).mean()
    old = levels.shift(SMA_WINDOW)
    # Rolling windows differ only by the incoming and outgoing observation.
    changes = ((levels - old) / SMA_WINDOW).where(averages.notna()) / averages.shift()
    confirmed = pd.Series(levels.index, index=levels.index).shift(-1)
    states, masks = classify(changes, confirmed, sources.cutoff)
    old_states, old_masks = classify(levels / old - 1, confirmed, sources.cutoff)
    shares, bonds = returns_by_window(sources.opens, sources.closes, sources.bonds)
    panels = panel_stats(shares, bonds, masks)
    effects = test_effects(shares, bonds, masks)
    comparison = summarize_comparison(shares, bonds, states, masks, old_states, old_masks, panels)
    closing_prices = sources.bonds.join(sources.closes)[list(ASSETS)]
    detail = episode_details(
        closing_prices, shares, bonds, levels, averages, changes, confirmed, states, masks, sources.cutoff,
    )
    panel = {
        "dates": [START, sources.cutoff], "states": list(masks), "windows": list(WINDOWS),
        "industries": INDUSTRY_ORDER, "panels": panels,
        "styleEffect": {
            "alpha": ALPHA,
            "tests": [
                {key: value for key, value in test.items() if key not in ("panel", "pOverall")}
                for test in effects["tests"] if test["panel"] == "style"
            ],
        },
        "effects": effects, "comparison": comparison,
        "summary": {"industryLeaders": industry_leaders(shares, masks)},
    }
    return panel, detail
