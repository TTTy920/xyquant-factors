"""Point-in-time evaluation and paired forward returns for two indicator series."""

import numpy as np
import pandas as pd


STATES = ("upDown", "downUp", "neutral", "global")
DIVERGENCE_STATES = STATES[:2]
BOND_CODES = ("H00985", "CBA00101")
INDUSTRIES = dict(zip(
    "801010 801030 801040 801050 801080 801110 801120 801130 801140 801150 "
    "801160 801170 801180 801200 801210 801230 801710 801720 801730 801740 "
    "801750 801760 801770 801780 801790 801880 801890 801950 801960 801970 801980".split(),
    "农林牧渔 基础化工 钢铁 有色金属 电子 家用电器 食品饮料 纺织服饰 轻工制造 医药生物 "
    "公用事业 交通运输 房地产 商贸零售 社会服务 综合 建筑材料 建筑装饰 电力设备 国防军工 "
    "计算机 传媒 通信 银行 非银金融 汽车 机械设备 煤炭 石油石化 环保 美容护理".split(),
    strict=True,
))
INDUSTRY_ORDER = (
    "传媒 电力设备 电子 房地产 纺织服饰 非银金融 钢铁 公用事业 国防军工 环保 机械设备 基础化工 "
    "计算机 家用电器 建筑材料 建筑装饰 交通运输 煤炭 美容护理 农林牧渔 汽车 轻工制造 商贸零售 "
    "社会服务 石油石化 食品饮料 通信 医药生物 银行 有色金属 综合"
).split()
EQUITY_ASSETS = {
    "000300": "沪深300", "932000": "中证2000", "399371": "国证价值",
    "399370": "国证成长", "000985": "中证全指", **INDUSTRIES,
}
ASSETS = {"H00985": "中证全指全收益", "CBA00101": "中债新综合财富（总值）", **EQUITY_ASSETS}
PANEL_CODES = {
    "credit": BOND_CODES,
    "scale": ("000300", "932000"),
    "style": ("399371", "399370"),
    **{name: (code, "000985") for code, name in INDUSTRIES.items()},
}
SIGNAL_VALUES = ("indicator_a", "indicator_b", "ma_a", "ma_b")
SIGNAL_CHANGES = ("change_a", "change_b")
PERIOD_FREQUENCY = {"daily": "D", "weekly": "W-SUN", "monthly": "M"}


def _day(value):
    return value.strftime("%Y-%m-%d") if pd.notna(value) else None


def _percent(value):
    return round(100 * float(value), 6) if np.isfinite(value) else None


def _validate_index(index, name):
    if (not isinstance(index, pd.DatetimeIndex) or index.tz is not None or index.hasnans
            or not index.equals(index.normalize()) or not index.is_unique or not index.is_monotonic_increasing):
        raise ValueError(f"{name}须按北京时间日期升序排列，且日期不能重复或为空")


def _prices(frame, calendar, codes):
    if not frame.columns.is_unique:
        raise ValueError("行情存在重复指数代码")
    selected = frame.reindex(index=calendar, columns=list(codes)).apply(pd.to_numeric, errors="raise")
    return selected.where(selected.gt(0) & np.isfinite(selected)).astype(float)


def _signal_timeline(signal_rows, calendar, end):
    rows = signal_rows.loc[:end, [*SIGNAL_VALUES, "available_at"]].copy()
    rows[list(SIGNAL_VALUES)] = rows[list(SIGNAL_VALUES)].apply(pd.to_numeric, errors="raise").astype(float)
    rows[list(SIGNAL_CHANGES)] = rows[["ma_a", "ma_b"]].diff().to_numpy()
    available = pd.to_datetime(rows["available_at"], errors="raise")
    if available.dt.tz is not None:
        available = available.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    # Signal construction includes the availability of both moving averages in this timestamp.
    valid = np.isfinite(rows[list(SIGNAL_CHANGES)]).all(axis=1) & available.notna()
    a, b = rows["change_a"], rows["change_b"]
    rows["state"] = np.select(
        [~valid, a.gt(0) & b.lt(0), a.lt(0) & b.gt(0)],
        ["unavailable", "upDown", "downUp"], default="neutral",
    )
    opens = calendar + pd.Timedelta(hours=9, minutes=30)
    # An announcement stamped at the open cannot be assumed executable at that open.
    asof_position = opens.searchsorted(available, side="right")
    executable = valid & (asof_position < len(calendar))
    rows["confirmation"] = pd.Series(pd.NaT, index=rows.index, dtype="datetime64[ns]")
    rows.loc[executable, "confirmation"] = calendar[asof_position[executable]]
    rows["available_at"] = available
    rows["status"] = np.select([~valid, ~executable], ["unavailable", "unconfirmed"], default="confirmed")

    # Multiple releases before one open can only produce one executable observation.
    candidates = rows.loc[executable].sort_values("confirmation", kind="stable")
    superseded = candidates["confirmation"].duplicated(keep="last")
    rows.loc[candidates.index[superseded], "status"] = "superseded"
    candidates = candidates.loc[~superseded].copy()
    max_previous = candidates.index.to_series().cummax().shift()
    stale = candidates.index.to_series().lt(max_previous)
    rows.loc[candidates.index[stale], "status"] = "stale"
    accepted = candidates.loc[~stale].copy()

    position = rows.index.get_indexer(accepted.index)
    missing_before = rows["state"].eq("unavailable").cumsum().to_numpy()[position]
    missing_gap = pd.Series(missing_before, index=accepted.index).diff().fillna(0).gt(0)
    accepted["segment"] = (accepted["state"].ne(accepted["state"].shift()) | missing_gap).cumsum()
    return rows, accepted


def _forward_returns(opens, closes, bonds, windows):
    stock = {window: closes.shift(1 - window) / opens - 1 for window in windows}
    credit = {window: bonds.shift(-window) / bonds - 1 for window in windows}
    return stock, credit


def _paired_stats(frame, pair, dates):
    matched = frame.loc[dates, list(pair)].dropna()
    left, right = matched[pair[0]], matched[pair[1]]
    spread = left - right
    return [
        *map(_percent, (left.mean(), right.mean(), spread.mean(), left.median(), right.median(), spread.median())),
        len(matched),
    ]


def _panel_summary(stock, credit, samples):
    panels, leaders = {}, {}
    for state, dates in samples.items():
        panels[state], leaders[state] = {}, {}
        for window, equity in stock.items():
            panels[state][str(window)] = {
                key: _paired_stats(credit[window] if key == "credit" else equity, pair, dates)
                for key, pair in PANEL_CODES.items()
            }
            common = equity.loc[dates, [*INDUSTRIES, "000985"]].dropna()
            ordered = common[list(INDUSTRIES)].sub(common["000985"], axis=0).mean().sort_values(
                ascending=False, kind="stable",
            )
            leaders[state][str(window)] = {
                "names": [INDUSTRIES[code] for code in ordered.index[(ordered.iloc[0] - ordered) * 100 < 0.005]],
                "n": len(common),
            }
    return panels, {"industryLeaders": leaders}


def _return_map(values):
    return {code: _percent(values[code]) for code in ASSETS}


def _episode_records(accepted, calendar, closes, bonds, stock, credit, start, frequency):
    closing_prices = pd.concat([bonds, closes], axis=1)
    episodes, episode_for_date = [], {}
    for segment, span in accepted.groupby("segment", sort=False):
        direction = span["state"].iat[0]
        confirmed_first, confirmed_last = span["confirmation"].iloc[[0, -1]]
        if direction not in DIVERGENCE_STATES or confirmed_first < start:
            continue
        first, last = span.index[[0, -1]]
        episode_id = first.strftime("D%Y%m%d")
        episode_for_date.update(dict.fromkeys(span.index, episode_id))
        opening_offset = calendar.get_loc(confirmed_first)
        observed_from = first.to_period(PERIOD_FREQUENCY[frequency]).start_time
        interval_start = calendar.searchsorted(observed_from, side="left") - 1
        interval_end = calendar.searchsorted(last, side="right") - 1
        interval = dict.fromkeys(ASSETS)
        if 0 <= interval_start <= interval_end:
            endpoint = closing_prices.iloc[interval_end]
            interval = _return_map(endpoint / closing_prices.iloc[interval_start] - 1)
        forward = []
        for window in stock:
            stock_end, credit_end = opening_offset + window - 1, opening_offset + window
            values = pd.concat([credit[window].loc[confirmed_first], stock[window].loc[confirmed_first]])
            forward.append({
                "window": window, "stock_start": _day(confirmed_first), "credit_start": _day(confirmed_first),
                "stock_end": _day(calendar[stock_end]) if stock_end < len(calendar) else None,
                "credit_end": _day(calendar[credit_end]) if credit_end < len(calendar) else None,
                "returns": _return_map(values),
            })
        episodes.append({
            "episode_id": episode_id, "state": direction, "period_start": _day(first), "period_end": _day(last),
            "confirmation_start": _day(confirmed_first), "confirmation_end": _day(confirmed_last),
            "period_count": len(span), "status": "ongoing" if segment == accepted["segment"].iat[-1] else "ended",
            "interval_start": _day(calendar[interval_start]) if interval_start >= 0 else None,
            "interval_end": _day(calendar[interval_end]) if interval_end >= 0 else None,
            "interval_returns": interval, "forward": forward,
        })
    return episodes, episode_for_date


def evaluate(signal_rows, market, start, end, windows, *, frequency="daily"):
    """Return paired panels, actionable episodes and coverage for a study bounded by confirmation dates."""
    start, end = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
    windows = list(windows)
    if pd.isna(start) or pd.isna(end) or start.tz is not None or end.tz is not None or end < start:
        raise ValueError("回测开始和截止日期须为北京时间日期，且开始日不能晚于截止日")
    if not windows or any(type(window) is not int or window < 1 for window in windows) or len(set(windows)) != len(windows):
        raise ValueError("收益窗口须为不重复的正整数交易日数")
    if frequency not in PERIOD_FREQUENCY:
        raise ValueError("观察频率须为 daily、weekly 或 monthly")
    _validate_index(signal_rows.index, "指标观察期")
    for frame in market:
        _validate_index(frame.index, "交易日")
    opens, closes, bonds = market
    calendar = opens.index[opens.index <= end]
    if calendar.empty:
        raise ValueError("指定截止日前没有 A 股行情")
    opens = _prices(opens, calendar, EQUITY_ASSETS)
    closes = _prices(closes, calendar, EQUITY_ASSETS)
    bonds = _prices(bonds, calendar, BOND_CODES)

    audit, accepted = _signal_timeline(signal_rows, calendar, end)
    eligible = accepted.loc[accepted["confirmation"].ge(start)]
    first_observations = accepted.drop_duplicates("segment", keep="first")
    samples = {
        state: pd.DatetimeIndex(first_observations.loc[
            first_observations["confirmation"].ge(start) & first_observations["state"].eq(state), "confirmation",
        ]) for state in DIVERGENCE_STATES
    }
    samples["neutral"] = pd.DatetimeIndex(eligible.loc[eligible["state"].eq("neutral"), "confirmation"])
    samples["global"] = pd.DatetimeIndex(eligible["confirmation"])
    stock_returns, bond_returns = _forward_returns(opens, closes, bonds, windows)
    panels, summary = _panel_summary(stock_returns, bond_returns, samples)
    episodes, episode_for_date = _episode_records(
        accepted, calendar, closes, bonds, stock_returns, bond_returns, start, frequency,
    )
    onset_periods = {episode["period_start"] for episode in episodes}
    signals = []
    for row in audit.itertuples():
        period, confirmation = _day(row.Index), _day(row.confirmation)
        signals.append({
            "period_end": period, "confirmation": confirmation, "state": row.state, "status": row.status,
            "available_at": row.available_at.isoformat(sep=" ", timespec="seconds") if pd.notna(row.available_at) else None,
            "episode_id": episode_for_date.get(row.Index), "event": period in onset_periods,
        })
    study_rows = audit.loc[audit["confirmation"].ge(start) | (audit["confirmation"].isna() & (audit.index >= start))]
    return {
        "dates": [_day(start), _day(end)], "windows": windows, "states": list(STATES), "panels": panels,
        "industries": INDUSTRY_ORDER, "assets": ASSETS, "summary": summary, "episodes": episodes, "signals": signals,
        "coverage": {
            "first_confirmation": _day(eligible["confirmation"].min()),
            "last_confirmation": _day(eligible["confirmation"].max()),
            "eligible_periods": len(eligible), "divergent_periods": int(eligible["state"].isin(DIVERGENCE_STATES).sum()),
            "neutral_periods": len(samples["neutral"]), "events": {state: len(samples[state]) for state in DIVERGENCE_STATES},
            "unavailable_periods": int(study_rows["status"].eq("unavailable").sum()),
            "unconfirmed_periods": int(study_rows["status"].eq("unconfirmed").sum()),
            "superseded_periods": int(study_rows["status"].eq("superseded").sum()),
            "stale_periods": int(study_rows["status"].eq("stale").sum()),
        },
    }
