"""Read-only views over a published divergence backtest."""

from datetime import date
from typing import Any, Literal

Topic = Literal["credit", "scale", "style", "industry"]
MarketState = Literal["upDown", "downUp", "neutral", "global"]
Direction = Literal["upDown", "downUp"]
Snapshot = dict[str, Any]

DIRECTIONS = ("upDown", "downUp")
STATE_LABELS = {
    "upDown": "融资升、成交额降",
    "downUp": "融资降、成交额升",
    "neutral": "未发生背离",
    "global": "全局",
}
STATE_SELECTION = {
    "upDown": "每段融资均线上升且成交额均线下降的背离区间，仅纳入首次确认日",
    "downUp": "每段融资均线下降且成交额均线上升的背离区间，仅纳入首次确认日",
    "neutral": "逐日纳入未发生背离的可判定日期",
    "global": "全部可判定日期，含持续发生背离的日期",
}
TOPIC_LABELS = {
    "credit": "股债",
    "scale": "大小盘",
    "style": "价值与成长",
    "industry": "申万一级行业",
}
ASSET_CODES = {
    "credit": ("H00985", "CBA00101"),
    "scale": ("000300", "932000"),
    "style": ("399371", "399370"),
}
WINNER_LABELS = {
    "credit": ("股票", "债券"),
    "scale": ("大盘", "小盘"),
    "style": ("价值", "成长"),
}
WINDOW_PERIODS = (
    ("短期", (1, 3, 5, 10)),
    ("中期", (20, 40, 60)),
    ("较长期", (120,)),
)
SIGNAL_FIELDS = (
    "id", "label", "frequency", "moving_average_days", "financing", "turnover", "confirmation", "rule",
)
MAX_EPISODES = 50


def _release(snapshot: Snapshot) -> dict[str, Any]:
    return {"data_version": snapshot["version"], "source_cutoff": snapshot["source_cutoff"]}


def _assets(snapshot: Snapshot) -> dict[str, dict[str, str]]:
    return {asset["code"]: {"code": asset["code"], "name": asset["name"]} for asset in snapshot["detail"]["assetColumns"]}


def _pair(assets: dict[str, dict[str, str]], codes: tuple[str, str]) -> dict[str, Any]:
    left, right = codes
    return {"left": assets[left], "right": assets[right]}


def _sector_options(snapshot: Snapshot) -> list[dict[str, str]]:
    industries = set(snapshot["panel"]["industries"])
    return [asset for asset in _assets(snapshot).values() if asset["name"] in industries]


def _selected_windows(panel: dict[str, Any], windows: list[int] | None) -> list[int]:
    available = panel["windows"]
    if windows is None:
        return available
    if not windows or len(windows) > len(available):
        raise ValueError("收益窗口列表不能为空，最多可选择八个窗口。")
    if any(type(window) is not int or window not in available for window in windows):
        raise ValueError("收益窗口必须使用概览提供的交易日数。")
    if len(set(windows)) != len(windows):
        raise ValueError("收益窗口不能重复。")
    return windows


def _window_winner(panel: dict[str, Any], topic: str, state: str, days: int) -> str:
    if topic == "industry":
        names = panel["summary"]["industryLeaders"][state][str(days)]["names"]
        if len(names) == 1:
            return names[0]
        return "、".join(names) + "并列第一"
    spread = panel["panels"][state][str(days)][topic][2]
    if abs(spread) < 0.005:
        return "持平"
    left, right = WINNER_LABELS[topic]
    return left if spread > 0 else right


def _period_winner(panel: dict[str, Any], topic: str, state: str, days: tuple[int, ...]) -> str:
    winners = {_window_winner(panel, topic, state, window) for window in days}
    if len(winners) == 1:
        return next(iter(winners))
    if topic == "industry":
        return "领先行业不同"
    if len(winners) == 2 and "持平" in winners:
        return "部分窗口持平"
    return "方向不一致"


def _effect_examples(panel: dict[str, Any]) -> list[dict[str, Any]]:
    examples = {
        "credit": ("downUp", (10, 60)),
        "scale": ("upDown", (40,)),
        "style": ("downUp", (10, 60)),
        "非银金融": ("downUp", (20, 40, 60, 120)),
    }
    tests = {(test["panel"], test["state"], test["days"]): test for test in panel["effects"]["tests"]}
    rows = []
    for key, (state, windows) in examples.items():
        for days in windows:
            test = tests.get((key, state, days))
            if test is None:
                continue
            rows.append({
                "comparison": TOPIC_LABELS.get(key, key + "减中证全指"),
                "state": state,
                "days": days,
                "event_mean_spread_pp": round(test["eventMean"], 6),
                "neutral_mean_spread_pp": round(test["controlMean"], 6),
                "change_vs_neutral_pp": round(test["effect"], 6),
                "event_pairs": test["eventN"],
                "neutral_pairs": test["controlN"],
                "holm_adjusted_p": test["pAdjusted"],
            })
    return rows


def get_backtest_summary(snapshot: Snapshot) -> dict[str, Any]:
    """Describe the published study, its sample, and the short-to-long comparisons."""
    panel = snapshot["panel"]
    metadata = snapshot["detail"]["metadata"]
    assets = _assets(snapshot)
    signal = snapshot["signal"]
    wins = [
        {
            "topic": topic,
            "label": TOPIC_LABELS[topic],
            "by_direction": {
                state: [
                    {
                        "period": label,
                        "windows": list(days),
                        "result": _period_winner(panel, topic, state, days),
                    }
                    for label, days in WINDOW_PERIODS
                ]
                for state in DIRECTIONS
            },
        }
        for topic in TOPIC_LABELS
    ]
    return {
        **_release(snapshot),
        "study_dates": {"start": panel["dates"][0], "end": panel["dates"][1], "basis": "信号确认日"},
        "signal": {field: signal[field] for field in SIGNAL_FIELDS if field in signal},
        "coverage": {
            "eligible_trading_days": metadata["eligibleDays"],
            "divergent_trading_days": metadata["divergentDays"],
            "neutral_trading_days": metadata["neutralDays"],
            "divergence_episodes": {
                state: metadata["eventCounts"].get(STATE_LABELS[state], 0) for state in DIRECTIONS
            },
        },
        "windows_trading_days": panel["windows"],
        "market_states": {
            state: {"label": STATE_LABELS[state], "selection": STATE_SELECTION[state]} for state in STATE_LABELS
        },
        "asset_pairs": {topic: _pair(assets, codes) for topic, codes in ASSET_CODES.items()},
        "industry_options": _sector_options(snapshot),
        "industry_benchmark": assets["000985"],
        "sample_comparison_by_period": wins,
        "comparison_basis": (
            "各窗口比较配对样本的平均收益。行业排名在该方向、该窗口所有行业和中证全指均有收益的共同样本中计算。"
            "收益差按两位小数显示为 0.00 个百分点时记为持平或并列。"
        ),
        "historical_examples_vs_neutral": _effect_examples(panel),
        "historical_examples_basis": "此处比较两组的平均左减右收益差，数值以百分点计。",
    }


def get_return_statistics(
    snapshot: Snapshot,
    topic: Topic = "credit",
    sector: str | None = None,
    states: list[MarketState] | None = None,
    windows: list[int] | None = None,
) -> dict[str, Any]:
    """Return one comparison's mean, median, and sample count by state and window."""
    if topic not in TOPIC_LABELS:
        raise ValueError("比较类别必须是 credit、scale、style 或 industry。")
    if topic != "industry" and sector is not None:
        raise ValueError("只有比较行业时才需要提供 sector。")
    panel = snapshot["panel"]
    assets = _assets(snapshot)
    selected_windows = _selected_windows(panel, windows)
    if states is None:
        states = panel["states"]
    if not states or len(states) > len(STATE_LABELS) or any(state not in STATE_LABELS for state in states):
        raise ValueError("市场状态请选择 upDown、downUp、neutral 或 global，不可留空。")
    if len(set(states)) != len(states):
        raise ValueError("市场状态不能重复。")
    if topic == "industry":
        item = next((asset for asset in _sector_options(snapshot) if sector in (asset["code"], asset["name"])), None)
        if item is None:
            raise ValueError("行业比较需指定概览中的一个申万一级行业名称或指数代码。")
        key = item["name"]
        codes = (item["code"], "000985")
    else:
        key, codes = topic, ASSET_CODES[topic]

    rows = []
    for days in selected_windows:
        baseline = panel["panels"]["neutral"][str(days)][key][2]
        for state in states:
            left, right, mean, median_left, median_right, median, count = panel["panels"][state][str(days)][key]
            relative = None if mean is None or baseline is None else round(mean - baseline, 6)
            rows.append({
                "state": state,
                "state_label": STATE_LABELS[state],
                "days": days,
                "n": count,
                "left_mean_pct": left,
                "right_mean_pct": right,
                "spread_mean_pp": mean,
                "left_median_pct": median_left,
                "right_median_pct": median_right,
                "spread_median_pp": median,
                "mean_spread_vs_neutral_pp": relative,
            })
    return {
        **_release(snapshot),
        "topic": topic,
        "topic_label": TOPIC_LABELS[topic],
        "pair": _pair(assets, codes),
        "return_units": {"pct": "%", "pp": "百分点"},
        "basis": "筛选两侧收益均可得的日期后，逐样本计算左减右收益差。收益差中位数是逐样本收益差的中位数。",
        "rows": rows,
    }


def _date_filter(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError("日期须为 YYYY-MM-DD。") from None
    if parsed.isoformat() != value:
        raise ValueError("日期须为 YYYY-MM-DD。")
    return value


def _percent(value: float | None) -> float | None:
    return None if value is None else round(value * 100, 6)


def _spread_pct(left: float | None, right: float | None) -> float | None:
    return None if left is None or right is None else _percent(left - right)


def _episode_returns(codes: list[str], returns: list[float | None]) -> dict[str, float | None]:
    return dict(zip(codes, returns, strict=True))


def _paired_performance(returns: dict[str, float | None]) -> dict[str, Any]:
    paired = {}
    for topic, (left, right) in ASSET_CODES.items():
        paired[topic] = {
            "left_return_pct": _percent(returns[left]),
            "right_return_pct": _percent(returns[right]),
            "left_minus_right_pp": _spread_pct(returns[left], returns[right]),
        }
    return paired


def _episode_overview(codes: list[str], row: list[Any]) -> dict[str, Any]:
    key, label, start, end, days, confirm_start, confirm_end, status, price_start, price_end, *levels = row
    returns = _episode_returns(codes, levels)
    return {
        "episode_id": key,
        "direction": label,
        "observed_start": start,
        "observed_end": end,
        "trading_days": days,
        "confirmation_start": confirm_start,
        "confirmation_end": confirm_end,
        "status": status,
        "interval_prices": {"start_close": price_start, "end_close": price_end},
        "paired_returns": _paired_performance(returns),
    }


def list_divergence_episodes(
    snapshot: Snapshot,
    direction: Direction | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """List recent episodes or those overlapping an inclusive observation-date range."""
    if direction is not None and direction not in DIRECTIONS:
        raise ValueError("背离方向请选择 upDown 或 downUp。")
    if type(limit) is not int or not 1 <= limit <= MAX_EPISODES:
        raise ValueError("每页可查询 1 至 50 个区间。")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset 必须是非负整数。")
    start = _date_filter(start_date)
    end = _date_filter(end_date)
    if start is not None and end is not None and start > end:
        raise ValueError("区间起始日不得晚于结束日。")
    detail = snapshot["detail"]
    assets = _assets(snapshot)
    codes = list(assets)
    matching = [
        row for row in reversed(detail["episodes"])
        if (direction is None or row[1] == STATE_LABELS[direction])
        and (start is None or row[3] >= start)
        and (end is None or row[2] <= end)
    ]
    page = matching[offset:offset + limit]
    return {
        **_release(snapshot),
        "date_filter_basis": "按背离观察区间和查询日期段是否重叠筛选，按观察起日逆序返回。",
        "asset_pairs": {topic: _pair(assets, pair) for topic, pair in ASSET_CODES.items()},
        "interval_return_basis": "观察起日前一交易日收盘至观察止日收盘。缺失收益用空值表示。",
        "total": len(matching),
        "offset": offset,
        "next_offset": offset + limit if offset + limit < len(matching) else None,
        "episodes": [_episode_overview(codes, row) for row in page],
    }


def _industry_performance(
    returns: dict[str, float | None], sectors: list[dict[str, str]]
) -> dict[str, Any]:
    benchmark = returns["000985"]
    return {
        "benchmark_return_pct": _percent(benchmark),
        "rows": [
            {
                "code": asset["code"],
                "name": asset["name"],
                "return_pct": _percent(returns[asset["code"]]),
                "vs_benchmark_pp": _spread_pct(returns[asset["code"]], benchmark),
            }
            for asset in sectors
        ],
    }


def get_divergence_episode(
    snapshot: Snapshot, episode_id: str, windows: list[int] | None = None
) -> dict[str, Any]:
    """Return one episode's complete sector and paired return results."""
    selected_windows = _selected_windows(snapshot["panel"], windows)
    detail = snapshot["detail"]
    row = next((row for row in detail["episodes"] if row[0] == episode_id), None)
    if row is None:
        raise ValueError("未找到该背离区间，请使用区间列表返回的 episode_id。")
    assets = _assets(snapshot)
    codes = list(assets)
    sectors = _sector_options(snapshot)
    interval = _episode_overview(codes, row)
    interval["industry_returns"] = _industry_performance(_episode_returns(codes, row[10:]), sectors)
    forward = {row[3]: row for row in detail["forward"] if row[0] == episode_id}
    results = []
    for days in selected_windows:
        event = forward.get(days)
        if event is None:
            continue
        _, _, _, _, equity_start, equity_end, credit_start, credit_end, *values = event
        returns = _episode_returns(codes, values)
        results.append({
            "days": days,
            "equity_prices": {"start_open": equity_start, "end_close": equity_end},
            "credit_prices": {"start_close": credit_start, "end_close": credit_end},
            "paired_returns": _paired_performance(returns),
            "industry_returns": _industry_performance(returns, sectors),
        })
    return {
        **_release(snapshot),
        "asset_pairs": {topic: _pair(assets, codes) for topic, codes in ASSET_CODES.items()},
        "industry_benchmark": assets["000985"],
        "interval_return_basis": "观察起日前一交易日收盘至观察止日收盘。",
        "forward_return_basis": (
            "股票内部比较从首次确认日开盘起算并将当日计为第 1 日。"
            "股债比较从首次确认日共同收盘起算。日期或收益空值表示窗口尚未走完或行情缺失。"
        ),
        "return_units": {"pct": "%", "pp": "百分点"},
        "episode": interval,
        "forward_windows": results,
    }
