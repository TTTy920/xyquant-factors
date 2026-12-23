"""Historical observation replay of authorized factor and index labels."""
from bisect import bisect_left
from datetime import datetime, time
from io import BytesIO
from math import isfinite
from pathlib import Path
from zipfile import ZipFile
import sys

import pyarrow.parquet as pq

from backtest_engine import VERSION, schedule
from screen_engine import codes, require, validate, normalize_code, is_a_share
from screen_io import download, iso_date
from screen_snapshots import collect

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from xyquant_flat import Dataset
from xyquant_catalog import measure

LIMIT = 1024**3


def day_of(value):
    if isinstance(value, datetime):
        require(value.time() == time.min and value.tzinfo is None, "观察缓存日期必须为无时区日期键")
        return value.date()
    return iso_date(str(value))


def market_frames(project, start, end):
    datasets = {name: Dataset(project, name) for name in ("adjusted-prices", "trading-calendar", "listed-history")}
    for name, ds in datasets.items():
        require(iso_date(ds.start) <= start <= end <= iso_date(ds.end), f"{name} 未覆盖请求全期")
    calendar = datasets["trading-calendar"]
    path, _ = calendar.file(verify=True)
    days = [day_of(v) for v in pq.read_table(path, columns=["date"])["date"].to_pylist()]
    filters = [("date", ">=", datetime.combine(start, time.min)), ("date", "<=", datetime.combine(end, time.min))]
    prices, listed = {}, {}
    for name, column, out in [("adjusted-prices", "adj_close", prices), ("listed-history", "listed", listed)]:
        path, _ = datasets[name].file(verify=True)
        table = pq.read_table(path, columns=["date", "stock_code", column], filters=filters)
        for day, code, value in zip(*(c.to_pylist() for c in table.columns)):
            key = day_of(day), code
            require(key not in out and is_a_share(code) and normalize_code(code) == code, "行情日期或代码键无效")
            if name == "listed-history":
                require(value in (0, 1, None), "在市状态必须为 0、1 或空值")
            out[key] = value
    return datasets, days, prices, listed


def historical_scopes(rule, signals, listed, snapshots):
    pool = rule["pool"]
    source_dates, source_version = {}, None
    if pool["type"] == "index":
        require(snapshots is not None, "指数观察模拟需提供完整 MCP 快照分页")
        pages = snapshots["indices"]
        source_version = pages[0]["data_version"]
        query = pages[0]["query"].get("query")
        idx = collect(pages, "indices", source_version, **({"query": query} if query else {}))
        matches = [x["index_code"] for x in idx if pool["name"] == x["index_code"] or pool["name"] in x["index_names"]]
        require(len(matches) == 1, "指数代码或名称不唯一")
        idx, = matches
        available = [iso_date(r["date"]) for r in collect(snapshots["index_dates"], "index_dates",
                                                         source_version, index_code=idx)]
        require(len(available) == len(set(available)), "MCP 日期快照重复")
        available.sort()
        by_date = {}
        groups = []
        for page in snapshots["constituents"]:
            if page["offset"] == 0:
                groups.append([])
            require(groups, "成份分页缺少首页")
            groups[-1].append(page)
        for group in groups:
            query = group[0]["query"]
            restrictions = {k: query[k] for k in ("start", "end", "date") if k in query}
            rows = collect(group, "constituents", source_version, index_code=idx, **restrictions)
            current = {}
            for row in rows:
                stamp = iso_date(row["date"])
                require(stamp in available
                        and ("start" not in restrictions or stamp >= iso_date(restrictions["start"]))
                        and ("end" not in restrictions or stamp <= iso_date(restrictions["end"])),
                        "成份日期超出声明范围")
                current.setdefault(stamp, []).append(row["wind_code"])
            for stamp, stocklist in current.items():
                require(stamp not in by_date, "重复成份日期批次")
                by_date[stamp] = set(codes(stocklist))
        source_dates = {}
        for signal in signals:
            index = bisect_left(available, signal) - 1
            require(index >= 0 and available[index] in by_date, f"{signal} 缺严格更早的历史成份标签及全部分页")
            source_dates[signal] = available[index]
    else:
        permitted = set(codes(pool["codes"])) if pool["type"] == "custom" else None
    daily_sets = {}
    for (day, code), value in listed.items():
        if day in signals and value == 1:
            daily_sets.setdefault(day, set()).add(code)
    scopes = {}
    for signal in signals:
        active = daily_sets.get(signal, set())
        if pool["type"] == "index":
            active &= by_date[source_dates[signal]]
        elif permitted is not None:
            active &= permitted
        scopes[signal] = sorted(active)
    return scopes, source_dates, source_version


def factor_panels(project, receipt, required, scopes, observations):
    panels, pins = {}, []
    from pathlib import PurePosixPath
    observation_to_signal = {day: signal for signal, day in observations.items()}
    seen_intervals = {name: [] for name in required}

    def read(stream, name, lo, hi):
        parquet = pq.ParquetFile(stream)
        require({"date", "stock_cd", "alpha"} <= set(parquet.schema_arrow.names), "MCP 因子实体列不符")
        for group in parquet.iter_batches(columns=["date", "stock_cd", "alpha"]):
            for when, stock, val in zip(*(c.to_pylist() for c in group.columns)):
                day = day_of(when)
                require(lo <= day <= hi, "因子行超出授权请求日期")
                signal = observation_to_signal.get(day)
                if signal is None:
                    continue
                code = normalize_code(stock)
                values = panels.setdefault(signal, {}).setdefault(name, {})
                if code in scopes[signal]:
                    require(code not in values, "MCP 因子重复有效键")
                    values[code] = val if val is not None and isfinite(val) else None

    for item in receipt["jobs"]:
        selection = item["selection"]
        names = set(selection["factors"])
        require(item["status"] == "ready" and item["origin"] == "mcp" and selection["codes"] == []
                and names <= set(required) and len(names) == len(selection["factors"]) and names,
                "观察模式只接收按目录 ID 导出的已授权无名单历史任务")
        lo, hi = (iso_date(selection[k]) for k in ("start", "end"))
        require(lo <= hi and download.HASH.fullmatch(item["sha256"]), "MCP 导出范围或 SHA-256 无效")
        for name in names:
            require(all(hi < a or lo > b for a, b in seen_intervals[name]), "因子区间任务重叠")
            seen_intervals[name].append((lo, hi))
        state = download.status(project, item["id"])
        require(state.get("status") == "ready" and state.get("sha256") == item["sha256"]
                and state.get("total") == item["bytes"] and 0 < item["bytes"] <= LIMIT, "MCP 批量导出缓存校验失败")
        path = Path(state["path"])
        require(measure(path) == dict(sha256=item["sha256"], bytes=item["bytes"]), "MCP 批量文件摘要不符")
        if path.suffix == ".parquet":
            require(len(names) == 1, "多因子任务必须为 ZIP")
            read(path, next(iter(names)), lo, hi)
        else:
            with ZipFile(path) as archive:
                files = archive.infolist()
                require({f.filename for f in files} == {name + ".parquet" for name in names}
                        and len(files) == len(names) and sum(f.file_size for f in files) <= LIMIT,
                        "MCP ZIP 成员不完整或解包规模过大")
                for f in files:
                    read(BytesIO(archive.read(f)), PurePosixPath(f.filename).stem, lo, hi)
        # Keep only credential-free fields and source versions in the replay manifest.
        versions = item.get("source_versions", {})
        pins.append(dict(job=item["id"], bytes=item["bytes"], sha256=item["sha256"],
                         start=str(lo), end=str(hi), factors=sorted(names),
                         source_versions={n: [{k: v[k] for k in ("source", "mtime_ns", "size") if k in v}
                                              for v in versions.get(n, [])] for n in names}))
    require(all(set(panels.get(s, {})) == set(required) for s in observations),
            "一个或多个信号日前一交易日的因子导出缺失")
    return panels, pins


def open_observation(project, config, rule, receipts, snapshots, market_project=None):
    from backtest import pin, read_json
    require(config.get("price", "close") == "close", "观察模拟仅有复权收盘价，开盘或 VWAP 不可替代")
    require(rule.get("industry", "auto") in {"off", "auto"}, "观察模拟缺时点行业，需明确不使用指定行业")
    start, end = (iso_date(config[k]) for k in ("start", "end"))
    market_project = market_project or project
    datasets, calendar, prices, listed = market_frames(market_project, start, end)
    market_receipt = market_project / "market-receipt.json"
    market_source = None
    if market_receipt.is_file():
        source = read_json(market_receipt.read_bytes())
        market_source = {key: source[key] for key in ("tool", "job", "version", "bytes", "sha256", "manifest_sha256")}
    days, signal_map = schedule(calendar, start, end, config.get("frequency", "weekly"),
                                config.get("delay", 1), config.get("every_n", 1))
    signals = {d for d, fill in signal_map.items() if fill is not None and fill <= end}
    snapshot_raw = snapshots.read_bytes() if snapshots else None
    scopes, source_dates, source_version = historical_scopes(
        rule, signals, listed, read_json(snapshot_raw) if snapshot_raw else None)
    _, names = validate(dict(rule, date=str(start)))
    offsets = {d: i for i, d in enumerate(calendar)}
    require(all(offsets[s] > 0 for s in signals), "首期无前一交易日因子")
    observations = {s: calendar[offsets[s] - 1] for s in signals}
    raw = receipts.read_bytes()
    panels, jobs = factor_panels(project, read_json(raw), names, {d: set(s) for d, s in scopes.items()}, observations)
    securities = set().union(*(set(s) for s in scopes.values()))
    market = {day: {} for day in days}
    for (day, code), val in prices.items():
        if day not in market or code not in securities:
            continue
        usable = val is not None and isfinite(val) and val > 0
        may_trade = listed.get((day, code)) == 1 and usable
        market[day][code] = dict(close=val if usable else None, buy=may_trade, sell=may_trade)
    manifest = dict(schema=VERSION, origin="historical_observation", datasets={k: d.pin() for k, d in datasets.items()},
                    market_bundle=market_source, factor_jobs=jobs, receipts_sha256=pin(raw), index_version=source_version,
                    snapshots_sha256=pin(snapshot_raw) if snapshot_raw else None,
                    source_dates={str(d): str(stamp) for d, stamp in source_dates.items()},
                    factor_observations={str(d): str(stamp) for d, stamp in observations.items()},
                    coverage=dict(start=str(days[0]), end=str(days[-1])),
                    limitations=[
                        "历史观察模拟。因子使用信号前一交易日的观测标签，成份只用严格早于信号日的历史快照标签。",
                        "原始披露时点、财报历史修订、月内调样及快照正式生效/发布时点均未知。",
                        "按在市且有有效复权收盘代理可成交，无法核对停牌、涨跌停、冲击、分红复权细节和退市结算。",
                        "日历按授权数据清单使用。没有可信官方基准文件时不计算任何相对指标。",
                    ])
    import json
    digest = pin(json.dumps(manifest, sort_keys=True, ensure_ascii=False).encode())
    return (calendar, market, panels, scopes, None, {}), manifest, digest
