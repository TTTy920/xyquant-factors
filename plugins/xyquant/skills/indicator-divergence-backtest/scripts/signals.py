"""Validate and align two historical indicator series without forward filling."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

import pandas as pd


FREQUENCIES = ("daily", "weekly", "monthly")
PERIOD_FREQUENCIES = {"daily": "D", "weekly": "W-SUN", "monthly": "M"}
DEFAULT_SMA = {"daily": 20, "weekly": 4, "monthly": 3}
AGGREGATIONS = {"last": "last", "sum": "sum", "mean": "mean", "average": "mean"}
ID_PATTERN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}\Z")
DATE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
TIME_PATTERN = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?(?:Z|[+-]\d{2}:?\d{2})?\Z"
)
CSV_FIELDS = {"indicator_id", "period_end", "available_at", "value"}


def _data_path(data_dir: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative.strip():
        raise ValueError("指标文件路径不能为空")
    path = Path(relative)
    if path.is_absolute() or path.drive or ".." in path.parts:
        raise ValueError(f"指标文件须是数据目录内的相对路径：{relative}")
    resolved = (data_dir / path).resolve()
    if not resolved.is_relative_to(data_dir) or resolved.suffix.lower() != ".csv":
        raise ValueError(f"指标文件须是数据目录内的 CSV：{relative}")
    return resolved


def load_catalog(data_dir: str | Path) -> dict[str, dict]:
    """Read catalog.json and return validated indicator metadata keyed by ID."""
    directory = Path(data_dir).resolve()
    catalog = json.loads((directory / "catalog.json").read_text(encoding="utf-8-sig"))
    entries = catalog.get("indicators") if isinstance(catalog, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError("catalog.json 须有非空 indicators 列表")
    result = {}
    for item in entries:
        if not isinstance(item, dict):
            raise ValueError("指标目录条目须是对象")
        identifier = item.get("id")
        if not isinstance(identifier, str) or not ID_PATTERN.fullmatch(identifier) or identifier in result:
            raise ValueError(f"指标 ID 无效或重复：{identifier!r}")
        for key in ("name", "unit"):
            if not isinstance(item.get(key), str) or not item[key].strip():
                raise ValueError(f"{identifier} 的 {key} 不能为空")
        frequency = item.get("frequency")
        if frequency not in FREQUENCIES:
            raise ValueError(f"{identifier} 的频率须为 daily、weekly 或 monthly")
        aggregation = item.get("aggregation")
        if not isinstance(aggregation, str) or aggregation not in AGGREGATIONS:
            raise ValueError(f"{identifier} 的聚合须为 last、sum 或 mean")
        _data_path(directory, item.get("path"))
        result[identifier] = {**item, "aggregation": AGGREGATIONS[aggregation]}
    return result


def _date(value: str, field: str) -> pd.Timestamp:
    if not DATE_PATTERN.fullmatch(value):
        raise ValueError(f"{field} 须为真实 ISO 日期 YYYY-MM-DD：{value!r}")
    try:
        return pd.Timestamp(value)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"{field} 的日期无效：{value!r}") from exc


def _availability(value: str, identifier: str) -> pd.Timestamp:
    if not TIME_PATTERN.fullmatch(value):
        raise ValueError(f"{identifier} 的 available_at 须明确至少到分钟：{value!r}")
    try:
        item = pd.Timestamp(value)
        if item.tzinfo is None:
            item = item.tz_localize("Asia/Shanghai", ambiguous="raise", nonexistent="raise")
        return item.tz_convert("Asia/Shanghai").tz_localize(None)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"{identifier} 的 available_at 时间无效：{value!r}") from exc


def _records(path: Path, meta: dict, cache: dict[Path, pd.DataFrame]) -> pd.DataFrame:
    if path not in cache:
        cache[path] = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    source = cache[path]
    if not CSV_FIELDS.issubset(source.columns):
        raise ValueError(f"指标 CSV 缺少必需列：{path.name}")
    identifier = meta["id"]
    selected = source.loc[source["indicator_id"].eq(identifier)]
    if selected.empty:
        raise ValueError(f"指标目录中的 {identifier} 没有对应数据")
    periods, values, times = [], [], []
    for row in selected.itertuples(index=False):
        period_date = _date(row.period_end.strip(), f"{identifier} 的 period_end")
        periods.append(period_date.to_period(PERIOD_FREQUENCIES[meta["frequency"]]))
        text = row.value.strip()
        available = row.available_at.strip()
        timestamp = _availability(available, identifier) if available else pd.NaT
        if not pd.isna(timestamp) and timestamp.normalize() < period_date:
            raise ValueError(f"{identifier} 的可得时间早于观测期末：{period_date.date().isoformat()}")
        if not text:
            values.append(float("nan"))
            times.append(pd.NaT)
            continue
        try:
            value = float(text)
        except ValueError as exc:
            raise ValueError(f"{identifier} 的 value 不是数值：{text!r}") from exc
        if not math.isfinite(value) or pd.isna(timestamp):
            raise ValueError(f"{identifier} 的非空记录须有有限 value 和实际 available_at")
        values.append(value)
        times.append(timestamp)

    frame = pd.DataFrame({
        "period": pd.PeriodIndex(periods, freq=PERIOD_FREQUENCIES[meta["frequency"]]),
        "value": values,
        "available_at": pd.to_datetime(times),
    })
    published = frame.dropna(subset=["value"])
    collisions = published.groupby(["period", "available_at"])["value"].nunique()
    if collisions.gt(1).any():
        raise ValueError(f"{identifier} 同一观测期和可得时间有冲突数值")
    first = published.sort_values("available_at", kind="stable").drop_duplicates("period").set_index("period")
    declared = pd.PeriodIndex(frame["period"].unique(), freq=PERIOD_FREQUENCIES[meta["frequency"]])
    # Missing rows keep their place in the original schedule even when no revision is published.
    return first.reindex(declared.sort_values())


def _session_dates(calendar, daily_records: list[pd.DataFrame]) -> pd.DatetimeIndex:
    if calendar is None:
        dates = pd.DatetimeIndex([])
        for frame in daily_records:
            dates = dates.union(frame.index.to_timestamp())
        return dates.sort_values()
    dates = pd.DatetimeIndex(calendar)
    if dates.tz is not None or dates.hasnans or dates.has_duplicates or not dates.equals(dates.normalize()):
        raise ValueError("市场日历须由不重复且无时区的 Asia/Shanghai 交易日期组成")
    return dates.sort_values()


def _target_schedule(
    observed: list[pd.DataFrame], frequency: str, sessions: pd.DatetimeIndex,
) -> pd.PeriodIndex:
    rule = PERIOD_FREQUENCIES[frequency]
    left = min(frame.index.min().start_time for frame in observed)
    right = max(frame.index.max().end_time.normalize() for frame in observed)
    if frequency == "daily":
        return sessions[(sessions >= left) & (sessions <= right)].to_period(rule)
    return pd.period_range(left, right, freq=rule)


def _aligned(
    frame: pd.DataFrame, meta: dict, frequency: str, target: pd.PeriodIndex, sessions: pd.DatetimeIndex,
) -> pd.DataFrame:
    native = meta["frequency"]
    floor = pd.Series(target.to_timestamp(how="end").normalize(), index=target)
    if native == frequency:
        aligned = frame.reindex(target)
    else:
        interval = PERIOD_FREQUENCIES[frequency]
        if native == "daily":
            schedule = sessions.to_period("D")
        else:
            schedule = pd.period_range(target[0].start_time, target[-1].end_time, freq=PERIOD_FREQUENCIES[native])
        target_buckets = schedule.to_timestamp(how="end").to_period(interval)
        points = frame.reindex(schedule).assign(bucket=target_buckets)
        points = points.loc[points["bucket"].isin(target)]
        groups = points.groupby("bucket", sort=True)
        ready = groups["value"].count().eq(groups.size())
        method = meta["aggregation"]
        values = groups["value"].agg(method).where(ready)
        available = groups["available_at"].max().where(ready)
        aligned = pd.DataFrame({"value": values, "available_at": available}).reindex(target)

    # A standard weekly/monthly label can fall on a non-trading day. Waiting for
    # its date never creates an earlier A-share entry than the point was known.
    available = aligned["available_at"]
    return aligned.assign(available_at=available.where(available.ge(floor) | available.isna(), floor))


def build_signals(
    data_dir: str | Path,
    a_id: str,
    b_id: str,
    frequency: str | None = None,
    sma: int | None = None,
    *,
    calendar=None,
) -> tuple[pd.DataFrame, dict]:
    """Return period-end rows, both rolling means, and decision availability.

    Each indicator uses its first published finite value for the native period.
    The slower native frequency is the default. Weekly labels are Sundays and
    monthly labels are calendar month ends. Higher-frequency entries only
    aggregate fully observed scheduled periods. A supplied trading calendar
    should cover all intended trading dates, including the ends of target bins.
    Without it, daily cadence is inferred from the union of the two indicators'
    daily observations and jointly absent trading sessions cannot be identified.

    ``available_at`` is the latest usable timestamp across the points needed for
    both current and previous moving averages. NaT means direction is not yet
    knowable from these data.
    """
    directory = Path(data_dir).resolve()
    catalog = load_catalog(directory)
    if a_id == b_id or a_id not in catalog or b_id not in catalog:
        raise ValueError("请从 catalog.json 选择两个不同的指标 ID")
    a, b = catalog[a_id], catalog[b_id]
    native = max((a["frequency"], b["frequency"]), key=FREQUENCIES.index)
    if frequency is None:
        frequency = native
    if frequency not in FREQUENCIES or FREQUENCIES.index(frequency) < FREQUENCIES.index(native):
        raise ValueError("目标频率不得快于两项指标中更慢的原始频率")
    if sma is None:
        sma = DEFAULT_SMA[frequency]
    if type(sma) is not int or not 1 <= sma <= 250:
        raise ValueError("均线窗口须为 1 至 250 的整数")

    cache = {}
    observed = [_records(_data_path(directory, item["path"]), item, cache) for item in (a, b)]
    daily = [frame for item, frame in zip((a, b), observed) if item["frequency"] == "daily"]
    sessions = _session_dates(calendar, daily)
    target = _target_schedule(observed, frequency, sessions)
    if target.empty:
        raise ValueError("目标频率下没有可对齐的观测期，请检查数据和交易日历")
    left, right = [_aligned(frame, item, frequency, target, sessions) for item, frame in zip((a, b), observed)]
    pa, pb = left["available_at"], right["available_at"]
    available = pa.where(pa.ge(pb), pb).where(pa.notna() & pb.notna())
    required = pd.concat([available.shift(offset) for offset in range(sma + 1)], axis=1)
    rows = pd.DataFrame({
        "indicator_a": left["value"],
        "indicator_b": right["value"],
        "ma_a": left["value"].rolling(sma, min_periods=sma).mean(),
        "ma_b": right["value"].rolling(sma, min_periods=sma).mean(),
        "available_at": required.max(axis=1).where(required.notna().all(axis=1)),
    })
    rows.index = target.to_timestamp(how="end").normalize().rename("period_end")
    if not all(math.isfinite(value) for column in ("indicator_a", "indicator_b", "ma_a", "ma_b")
               for value in rows[column].dropna()):
        raise ValueError("聚合后的指标或均线数值超出有限范围")
    return rows, {"indicator_a": a, "indicator_b": b, "frequency": frequency, "sma": sma}
