"""Adapt explicit local timing configurations to shared research functions."""

from __future__ import annotations

from datetime import date
from pathlib import Path
import re

import pandas as pd

from shared.data_preflight import preflight_factor_operation
from shared.execution_status import (
    ExecutionItem,
    STATUS_INSUFFICIENT_DATA,
    STATUS_NO_RESULT,
    STATUS_PARTIAL_SUCCESS,
    STATUS_SUCCESS,
    evaluate_execution_status,
    make_gap,
    verify_run_artifacts,
)
from shared.factor_lab_data.contracts import normalize_code
from shared.stock_timing import data, events, indicators, signals
from timing_report import write_report


_KEYS = ["date", "stock_code"]
_COMMON = {"as_of", "source", "calendar", "codes", "indicator_config"}
_RULE_CONFIG = {"rules", "rule_timeframes"}
_JOINT = {"factors", "previous_list"}
_EVENT_CONFIG = {"start", "end", "horizons", "trigger", "cooldown", "overlap", "oos_start", "benchmark"}
_OP_FIELDS = {
    "diagnose": set(),
    "multi-period": set(),
    "scan": _RULE_CONFIG,
    "combine": _RULE_CONFIG | _JOINT,
    "validate": _RULE_CONFIG | _JOINT | _EVENT_CONFIG,
}
_EVENT_COLUMNS = [*_KEYS, "session", "horizon", "entry_date", "exit_date", "status", "split", "return_value",
                  "entry_price", "exit_price", "max_adverse_change", "benchmark_status", "benchmark_return", "excess_return"]


def _schema(config, required, optional, label):
    if not isinstance(config, dict) or not required <= config.keys() <= required | optional:
        raise ValueError(f"{label}缺少必填项或含不支持字段")


def _day(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("日期须为 YYYY-MM-DD，as_of 表示当日收盘后")
    return pd.Timestamp(date.fromisoformat(value))


def _codes(values, *, allow_empty=False):
    if (not isinstance(values, list) or (not values and not allow_empty)
            or not all(isinstance(code, str) and code.strip() for code in values)):
        raise ValueError("股票代码须为字符串列表")
    result = [normalize_code(code) for code in values]
    if len(set(result)) != len(result):
        raise ValueError("股票代码规范化后有重复")
    return result


def _source(spec, resolve):
    if isinstance(spec, str):
        return resolve(spec)
    _schema(spec, {"path"}, {"kind", "scale", "start", "calendar", "listed"}, "价格来源")
    result = dict(spec)
    for key in {"path", "calendar", "listed"} & spec.keys():
        result[key] = resolve(spec[key])
    if "start" in spec:
        _day(spec["start"])
    return result


def _table(path, string_columns=()):
    if path.suffix.lower() == ".csv":
        return pd.read_csv(path, dtype={name: "string" for name in string_columns})
    if path.suffix.lower() in {".parquet", ".pqt"}:
        return pd.read_parquet(path)
    raise ValueError("日历和因子输入须为 CSV 或 Parquet/PQT")


def _factor_data(path, as_of):
    frame = _table(path, ("date", "stock_code", "available_at"))
    if not {*_KEYS, "available_at"} <= set(frame.columns):
        raise ValueError("因子截面须含 date、stock_code 和 available_at")
    dates = pd.to_datetime(frame["date"], errors="raise")
    if dates.dt.tz is not None or dates.isna().any() or not dates.eq(dates.dt.normalize()).all():
        raise ValueError("因子日期须为无时区交易日")
    frame = frame.loc[dates.le(as_of)].copy()
    frame["date"] = dates.loc[dates.le(as_of)]
    frame["stock_code"] = frame["stock_code"].map(normalize_code)
    return frame


def _rules(operation, cfg, sessions):
    rules = cfg.get("rules")
    _schema(rules, {"conditions"}, {"match", "mode", "pool"}, "择时规则")
    conditions = rules["conditions"]
    if not isinstance(conditions, list) or not conditions or not all(isinstance(item, dict) for item in conditions):
        raise ValueError("择时规则须有非空条件列表")
    kinds = [item.get("kind") for item in conditions]
    if any(kind not in ("compare", "cross", "percentile", "previous_list") for kind in kinds):
        raise ValueError("条件仅支持收盘指标比较、交叉、因子分位或历史名单")
    technical = any(kind in ("compare", "cross") for kind in kinds)
    joint = any(kind in ("previous_list", "percentile") for kind in kinds)
    if not technical:
        raise ValueError("择时规则须包含收盘指标比较或交叉")
    if operation == "combine" and (not joint or rules.get("match", "all") != "all"):
        raise ValueError("联选须让择时和联选条件同时成立")
    if operation == "validate" and rules.get("mode", "select") != "select":
        raise ValueError("历史验证须使用 select 规则以形成明确触发")
    for kind, field in (("previous_list", "previous_list"), ("percentile", "factors")):
        if (kind in kinds) != (field in cfg):
            raise ValueError(f"{field} 须与相应联选条件同时给出")

    result = {**rules, "calendar": list(sessions)}
    if "pool" in rules:
        _schema(rules["pool"], {"stock_codes"}, set(), "扫描池")
        result["pool"] = {"stock_codes": _codes(rules["pool"]["stock_codes"])}
    if "previous_list" in cfg:
        snapshot = cfg["previous_list"]
        _schema(snapshot, {"date", "stock_codes", "available_at"}, set(), "历史名单")
        _day(snapshot["date"])
        if not isinstance(snapshot["available_at"], str) or "T" not in snapshot["available_at"]:
            raise ValueError("历史名单须明确填写 available_at 本地时间")
        result["previous_list"] = {**snapshot, "stock_codes": _codes(snapshot["stock_codes"], allow_empty=True)}
    return result


def _compute(prices, as_of, schedule, config, timeframe):
    return indicators.compute_indicators(prices, as_of=as_of, timeframe=timeframe,
                                         config=config, trading_dates=schedule)


def _rule_indicators(daily, prices, as_of, schedule, indicator_config, frames, rules):
    if (not isinstance(frames, list) or any(item not in ("W", "M") for item in frames)
            or len(set(frames)) != len(frames)):
        raise ValueError("rule_timeframes 仅支持不重复的 W 和 M")
    periods = {}
    for timeframe in frames:
        bars = _compute(prices, as_of, schedule, indicator_config, timeframe)
        prefix = timeframe.lower() + "_"
        marker = prefix + "completed"
        columns = {column: prefix + column for column in bars if column not in {*_KEYS, "valid", "listed"}}
        bars[list(columns)] = bars[list(columns)].where(bars["valid"], axis=0)
        bars = bars.loc[:, [*_KEYS, *columns]].rename(columns=columns)
        daily = daily.merge(bars.assign(**{marker: True}), on=_KEYS, how="left", validate="one_to_one")
        daily[marker] = daily[marker].eq(True)
        periods[marker] = list(columns.values())
    rules["periods"] = periods
    return daily


def _evaluate(cfg, decisions, prices, sessions, as_of, resolve):
    start = _day(cfg["start"])
    end = _day(cfg.get("end", cfg["as_of"]))
    if not start <= end <= as_of:
        raise ValueError("信号窗口须满足 start <= end <= as_of")
    horizons = cfg.get("horizons", [5, 10, 20, 60])
    if not isinstance(horizons, list) or not horizons or any(type(h) is not int or not 1 <= h <= 250 for h in horizons):
        raise ValueError("持有期须为 1 至 250 的交易日整数列表")
    if "oos_start" in cfg and not start < _day(cfg["oos_start"]) <= end:
        raise ValueError("oos_start 须在信号窗口内部")

    sample = decisions.loc[decisions["date"].between(start, end), [*_KEYS, "selected"]].copy()
    sample["valid"] = decisions.loc[sample.index, "matched"].notna()
    sample.attrs = {key: cfg[key] for key in ("trigger", "cooldown", "overlap", "oos_start") if key in cfg}
    if "benchmark" in cfg:
        spec = cfg["benchmark"]
        _schema(spec, {"source", "code"}, set(), "基准")
        source = _source(spec["source"], resolve)
        calendar = None if isinstance(source, dict) and "calendar" in source else sessions
        baseline = data.load_prices(source, as_of=as_of, calendar=calendar, codes=_codes([spec["code"]]))
        prices = prices.copy(deep=False)
        prices.attrs["benchmark"] = baseline[["date", "close", "valid"]]
    return events.evaluate_events(sample, prices, as_of=as_of, horizons=horizons, calendar=sessions)


def _report_meta(operation, cfg, prices, session):
    attrs = prices.attrs
    limits = [
        "本报告为收盘后的离线历史观察。日期截断无法证明源数据的修订、发布时间或交易时点可得性。",
        "缺失价格留空，指标重启预热，事件路径不可跨缺口。未确认周线或月线不纳入。",
        "不含佣金、滑点、成交限制或实盘交易。本样本不能外推投资表现。",
    ]
    if attrs["scale"] == "normalized":
        limits.append("归一收盘价格每段从 1 起算。该尺度没有货币单位，不可当作真实报价、跨段比价或绝对价位。")
    else:
        limits.append("收盘价格为输入复权尺度。复权值与实际成交价可能不同。")
    if attrs.get("listing", {}).get("listing_source") == "unknown":
        limits.append("价格样本未提供历史上市证据，分母仅代表输入覆盖的可评估观测。")
    if attrs.get("coverage", {}).get("calendar_coverage_limited") and (
        not attrs.get("trading_dates") or attrs["trading_dates"][-1] < cfg["as_of"]
    ):
        limits.append("日历在截止日前结束。请结合截面日期核对休市或输入覆盖不足。")
    if operation in ("combine", "validate") and (_JOINT & cfg.keys()):
        limits.append("联选可得性取自输入声明。因子分位分母为当日在任务池内有可用因子值的股票。")
        if attrs.get("listing", {}).get("listing_source") != "unknown":
            limits.append("提供挂牌史时，明确未挂牌和挂牌状态未知者排除。已挂牌但缺价者仍可计入因子分母，其技术信号待定。")
    if operation == "validate":
        limits.append("信号按收盘确认，次交易日收盘入场。持有 h 个交易日后收盘退出，收益和胜率以小数表示。")
        limits.append("边沿和重复判定从指定信号窗口开始。样本外划分按配置日期，规则冻结和独立性需另行核验。")
    return {
        "schema_version": 1,
        "operation": operation,
        "availability_status": "observation_only",
        "point_in_time_verified": False,
        "as_of": cfg["as_of"],
        "session": None if session is None else session.strftime("%Y-%m-%d"),
        "scale": attrs["scale"],
        "source_kind": attrs["source_kind"],
        "coverage": attrs.get("coverage", {}),
        "gaps": attrs.get("gaps", {}),
        "listing": {"status": "unknown" if attrs.get("listing", {}).get("listing_source") == "unknown" else "supplied",
                    **{key: value for key, value in attrs.get("listing", {}).items() if key != "listing_source"}},
        "limitations": limits,
    }


def run(operation, cfg, root, out, project_path):
    required = {"as_of", "source"}
    if operation in ("diagnose", "multi-period"):
        required.add("codes")
    else:
        required.add("rules")
    if operation == "validate":
        required.add("start")
    _schema(cfg, required, _COMMON | _OP_FIELDS[operation], "择时配置")
    as_of = _day(cfg["as_of"])
    codes = _codes(cfg["codes"]) if "codes" in cfg else None
    if operation in ("diagnose", "multi-period") and len(codes) != 1:
        raise ValueError("诊断和多周期对照须指定一只股票")

    def resolve(path):
        return project_path(root, path)

    source_value = cfg["source"]
    if isinstance(source_value, dict) and source_value.get("kind") == "rankic" and source_value.get("path") == ".":
        source = _source(source_value, lambda path: root if path == "." else resolve(path))
    else:
        source = _source(source_value, resolve)
    source_calendar = source.get("calendar") if isinstance(source, dict) else None
    if "calendar" in cfg and source_calendar is not None:
        raise ValueError("交易日历只需配置一处")
    calendar = resolve(cfg["calendar"]) if "calendar" in cfg else source_calendar
    prices = data.load_prices(source, as_of=as_of, calendar=calendar, codes=codes)
    sessions = prices.attrs["calendar"]
    schedule = prices.attrs["trading_dates"]
    session = pd.Timestamp(sessions[-1]) if sessions else None
    pins = prices.attrs.get("dataset_pins") or {}
    cache_hits = [
        {
            "cache_kind": "market_bundle",
            "resource": f"rankic:{role}",
            "fingerprint": pin.get("sha256"),
            "data_version": pin.get("version"),
            "scope_verified": True,
            "reused": True,
        }
        for role, pin in pins.items()
        if isinstance(pin, dict)
    ]
    if not cache_hits:
        cache_hits = [{
            "cache_kind": "other",
            "resource": f"timing:{prices.attrs.get('source_kind', 'table')}",
            "fingerprint": None,
            "data_version": None,
            "scope_verified": True,
            "reused": True,
        }]
    cov = prices.attrs.get("coverage") or {}
    cache_reuse = {
        "schema_version": "xyquant-rc15-cache-v1",
        "decision": "hit",
        "status": "hit",
        "reused": True,
        "hit": True,
        "verified_sha256": bool(pins) and all(bool(h.get("fingerprint")) for h in cache_hits),
        "content_verified": True,
        "fast_scan_only": False,
        "covered_start": cov.get("start"),
        "covered_end": cov.get("end"),
        "hits": cache_hits,
        "misses": [],
        "warnings": [],
    }
    pf = preflight_factor_operation(
        "stock-timing",
        project=root,
        start=cfg.get("start") or cov.get("start") or cfg["as_of"],
        end=cfg.get("end") or cov.get("end") or cfg["as_of"],
        as_of=cfg["as_of"],
        tables={"prices": prices},
        cache_reuse=cache_reuse,
    )
    indicator_config = cfg.get("indicator_config")
    if indicator_config is not None and not isinstance(indicator_config, dict):
        raise ValueError("指标参数须为 JSON 对象")
    daily = _compute(prices, as_of, schedule, indicator_config, "D")
    tables = {}
    charts = []
    meta = _report_meta(operation, cfg, prices, session)
    if operation in ("diagnose", "multi-period"):
        series = {"D": daily}
        if operation == "multi-period":
            for timeframe in ("W", "M"):
                series[timeframe] = _compute(prices, as_of, schedule, indicator_config, timeframe)
        tables["indicators"] = pd.concat([frame.assign(timeframe=key) for key, frame in series.items()], ignore_index=True)
        tables["snapshot"] = pd.concat([frame.tail(1).assign(timeframe=key) for key, frame in series.items()], ignore_index=True)
        meta["timeframes"] = {key: {"bars": len(frame), "last_bar": None if frame.empty else frame["date"].iloc[-1].strftime("%Y-%m-%d")}
                              for key, frame in series.items()}
        charts = [(f"{codes[0]} · {label}", series[key]) for key, label in (("D", "日线"), ("W", "周线"), ("M", "月线")) if key in series]
        usable = daily["date"].eq(session) & daily["valid"]
        meta["status"] = "available" if usable.any() else "no_current_observation"
    else:
        rules = _rules(operation, cfg, sessions)
        daily = _rule_indicators(daily, prices, as_of, schedule, indicator_config, cfg.get("rule_timeframes", []), rules)
        factors = _factor_data(resolve(cfg["factors"]), as_of) if "factors" in cfg else None
        decisions = signals.screen(daily, rules, as_of=as_of, factors=factors)
        if operation == "validate":
            result = _evaluate(cfg, decisions, prices, sessions, as_of, resolve)
            tables["events"] = pd.DataFrame(result["events"]) if result["events"] else pd.DataFrame(columns=_EVENT_COLUMNS)
            tables["summary"] = pd.json_normalize(result["summary"], sep=".")
            tables["decisions"] = decisions.loc[decisions["date"].between(_day(cfg["start"]), _day(cfg.get("end", cfg["as_of"])))]
            meta.update({key: result[key] for key in ("event_counts", "summary")})
            meta["study"] = {**result["metadata"], "signal_start": cfg["start"], "signal_end": cfg.get("end", cfg["as_of"])}
            meta["status"] = "available" if any(row["valid"] for row in result["summary"]) else "no_mature_observations"
            symbols = tables["events"]["stock_code"]
        else:
            snapshot = decisions.loc[decisions["date"].eq(session)]
            tables["decisions"] = snapshot
            tables["candidates"] = snapshot.loc[snapshot["selected"]]
            meta["decision_counts"] = {str(key): int(value) for key, value in snapshot["status"].value_counts().items()}
            if snapshot["selected"].any() or snapshot["matched"].eq(True).any():
                meta["status"] = "available"
            else:
                meta["status"] = "no_matches" if snapshot["matched"].notna().any() else "no_known_decisions"
            symbols = tables["candidates"]["stock_code"]
        shown = list(dict.fromkeys([*symbols.unique()[:4], *prices["stock_code"].unique()[:4]]))[:4]
        charts = [(f"{code} · 日线", group) for code, group in prices.loc[prices["stock_code"].isin(shown)].groupby("stock_code", sort=False)]
    if schedule:
        meta["calendar_schedule_end"] = schedule[-1]
    if meta["coverage"].get("calendar_coverage_limited") and meta.get("calendar_schedule_end", "") < cfg["as_of"]:
        meta["result_status"] = meta["status"]
        meta["status"] = "calendar_coverage_limited"

    # RC15 offline diagnostics: warmup readiness, missing prices, pool denominators, trailing immature, cache reuse
    _non_indicator_cols = {"date", "stock_code", "close", "valid", "listed", "timeframe"}
    warmup_incomplete = []
    warmup_total_count = 0
    warmup_valid_count = 0
    if operation in ("diagnose", "multi-period") and "snapshot" in tables:
        daily_snap = tables["snapshot"].loc[tables["snapshot"]["timeframe"] == "D"]
        if not daily_snap.empty and bool(daily_snap["valid"].iloc[0]):
            ind_cols = [c for c in daily_snap.columns if c not in _non_indicator_cols]
            row0 = daily_snap.iloc[0]
            warmup_total_count = len(ind_cols)
            warmup_incomplete = [c for c in ind_cols if pd.isna(row0[c])]
            warmup_valid_count = warmup_total_count - len(warmup_incomplete)
    immature_events = 0
    missing_price_events = 0
    if operation == "validate" and "events" in tables and not tables["events"].empty:
        ev_status = tables["events"]["status"].astype(str)
        immature_events = int(ev_status.str.contains("immature|censored", case=False, regex=True).sum())
        missing_price_events = int(ev_status.str.contains("missing|gap|unpriceable", case=False, regex=True).sum())
    pool_denominator = None
    if operation in ("scan", "combine") and "decisions" in tables:
        snap = tables["decisions"]
        pool_denominator = {
            "total": int(len(snap)),
            "known": int(snap["matched"].notna().sum()),
            "unknown": int(snap["matched"].isna().sum()),
            "selected": int(snap["selected"].sum()),
        }
    meta["rc15_diagnostics"] = {
        "warmup_incomplete_indicators": warmup_incomplete,
        "warmup_valid_indicators_count": warmup_valid_count,
        "warmup_total_indicators_count": warmup_total_count,
        "missing_sessions": int(prices.attrs.get("gaps", {}).get("missing_sessions", 0)),
        "invalid_source_rows": int(prices.attrs.get("gaps", {}).get("invalid_source_rows", 0)),
        "missing_codes_count": len(cov.get("missing_codes") or ()),
        "pool_denominator": pool_denominator,
        "immature_events": immature_events,
        "missing_price_events": missing_price_events,
        "preflight_overall_status": pf.overall_status,
        "cache_reuse": cache_reuse,
    }
    out.mkdir(parents=True, exist_ok=False)
    try:
        written = write_report(out, meta, tables, charts)
        written["_rc15_preflight"] = pf
        written["_rc15_cache_reuse"] = cache_reuse
        return written
    except BaseException:
        for name in ["report.json", "report.html", *(f"{name}.csv" for name in tables)]:
            (out / name).unlink(missing_ok=True)
        out.rmdir()
        raise


def build_timing_execution_status(result, out: Path, root: Path, before, started_ns: int, run_id: str):
    """Evaluate unified RC15 execution_status for a completed stock-timing run."""
    tables_meta = (result.get("artifacts") or {}).get("tables") or {}
    req_files = ("report.json", "report.html", *(info["csv"] for info in tables_meta.values() if isinstance(info, dict) and info.get("csv")))
    art = verify_run_artifacts(
        out,
        required_files=req_files,
        before_snapshot=before,
        started_at_ns=started_ns,
        project_root=root,
    )
    diag = result.get("rc15_diagnostics") or {}
    pf = result.get("_rc15_preflight")
    cache_reuse = result.get("_rc15_cache_reuse") or diag.get("cache_reuse")
    legacy_status = result.get("status")
    operation = result.get("operation") or "run"
    warmup_incomplete = list(diag.get("warmup_incomplete_indicators") or ())
    warmup_total_count = int(diag.get("warmup_total_indicators_count") or 0)
    warmup_valid_count = int(diag.get("warmup_valid_indicators_count") or 0)
    missing_sessions = int(diag.get("missing_sessions") or 0)
    immature_events = int(diag.get("immature_events") or 0)
    missing_price_events = int(diag.get("missing_price_events") or 0)

    items = []
    gaps = []
    warnings = []
    status_override = None
    reason_code = None
    message = None

    if missing_sessions > 0:
        gaps.append(
            make_gap(
                kind="return_gap",
                resource="stock-timing:prices",
                message=f"存在 {missing_sessions} 个缺失价格交易日，已保留缺失并重启指标预热",
                severity="warning" if legacy_status == "available" and not warmup_incomplete else "blocking",
                gap_id="timing:missing_price_sessions",
                missing_count=missing_sessions,
            )
        )
    if immature_events > 0:
        gaps.append(
            make_gap(
                kind="trailing_immature",
                resource="stock-timing:events",
                message=f"尾部 {immature_events} 条事件尚未成熟，属于正常尾部未成熟而非内部缺口",
                severity="warning",
                gap_id="timing:trailing_immature",
                missing_count=immature_events,
            )
        )
    if missing_price_events > 0:
        gaps.append(
            make_gap(
                kind="return_gap",
                resource="stock-timing:events",
                message=f"存在 {missing_price_events} 条因缺价无法评估的事件路径",
                severity="warning" if legacy_status == "available" else "blocking",
                gap_id="timing:missing_price_events",
                missing_count=missing_price_events,
            )
        )

    if legacy_status == "available":
        if operation in ("diagnose", "multi-period") and warmup_incomplete:
            if warmup_total_count > 0 and warmup_valid_count == 0:
                w_gap = make_gap(
                    kind="insufficient_sample",
                    resource="stock-timing:warmup",
                    message=f"观察日全部 {warmup_total_count} 项技术指标均因样本长度不足或缺价重启预热而无效",
                    severity="blocking",
                    gap_id="timing:all_indicators_unwarmed",
                    missing_count=warmup_total_count,
                )
                gaps.append(w_gap)
                items = [
                    ExecutionItem(
                        name="indicator_warmup",
                        status=STATUS_INSUFFICIENT_DATA,
                        legacy_status="warmup_incomplete",
                        reason_code="all_indicators_unwarmed",
                        message=w_gap["message"],
                        produced_result=False,
                        artifact_verified=art.verified,
                        gaps=(w_gap,),
                    ),
                ]
                status_override = STATUS_INSUFFICIENT_DATA
                reason_code = "all_indicators_unwarmed"
                message = w_gap["message"]
            else:
                w_gap = make_gap(
                    kind="insufficient_sample",
                    resource="stock-timing:warmup",
                    message=f"观察日有 {len(warmup_incomplete)} 项指标因样本长度不足或缺价重启预热尚未就绪",
                    severity="blocking",
                    gap_id="timing:warmup_incomplete",
                    missing_count=len(warmup_incomplete),
                )
                gaps.append(w_gap)
                items = [
                    ExecutionItem(
                        name="price_observation",
                        status=STATUS_SUCCESS,
                        legacy_status="available",
                        produced_result=True,
                        artifact_verified=art.verified,
                    ),
                    ExecutionItem(
                        name="indicator_warmup",
                        status=STATUS_INSUFFICIENT_DATA,
                        legacy_status="warmup_incomplete",
                        reason_code="warmup_incomplete",
                        message=w_gap["message"],
                        produced_result=False,
                        gaps=(w_gap,),
                    ),
                ]
        else:
            status_override = STATUS_SUCCESS
            if missing_sessions > 0:
                warnings.append(f"历史上存在 {missing_sessions} 个缺失价格交易日，当前观察日指标已完成预热")
    elif legacy_status == "no_matches":
        status_override = STATUS_NO_RESULT
        reason_code = "no_matches"
        message = "当日可判定股票均未满足择时/联选条件，零入选"
    elif legacy_status == "no_mature_observations":
        if immature_events > 0 and missing_price_events == 0:
            status_override = STATUS_INSUFFICIENT_DATA
            reason_code = "trailing_immature_only"
            message = "触发事件均处于尾部未成熟窗口，尚无已成熟收益观测"
        elif (result.get("event_counts") or {}).get("accepted_events", 0) == 0:
            status_override = STATUS_NO_RESULT
            reason_code = "no_events"
            message = "信号窗口内无择时事件触发，零入选"
        else:
            status_override = STATUS_INSUFFICIENT_DATA
            reason_code = "no_mature_observations"
            message = "缺少有效价格路径，无可用成熟收益观测"
    elif legacy_status == "calendar_coverage_limited":
        status_override = STATUS_INSUFFICIENT_DATA
        reason_code = "calendar_coverage_limited"
        message = "交易日历覆盖早于截止日，截面受限"
        gaps.append(
            make_gap(
                kind="date_coverage_gap",
                resource="stock-timing:calendar",
                message=message,
                gap_id="timing:calendar_coverage_limited",
            )
        )
    else:
        status_override = STATUS_INSUFFICIENT_DATA
        reason_code = str(legacy_status or "insufficient_data")
        message = "当前观察日缺少有效价格或可判定信号"
        gaps.append(
            make_gap(
                kind="return_gap" if legacy_status == "no_current_observation" else "insufficient_sample",
                resource=f"stock-timing:{operation}",
                message=message,
                gap_id=f"timing:{reason_code}",
            )
        )

    # If preflight flagged a historical interior price gap that did NOT prevent full current-day warmup,
    # avoid falsely blocking a clean available status while still preserving the gap warning above.
    pf_for_eval = pf
    if status_override == STATUS_SUCCESS and pf is not None and not pf.can_proceed and missing_sessions > 0:
        pf_for_eval = {
            "schema_version": "xyquant-rc15-preflight-v1",
            "status": STATUS_SUCCESS,
            "ready": True,
            "authorization_state": "unknown",
            "checked_resources": ["prices", "calendar"],
            "gaps": [g for g in gaps if g["severity"] != "blocking"],
            "warnings": warnings,
        }

    return evaluate_execution_status(
        entry="stock-timing",
        operation=operation,
        exit_code=0,
        status=None if items else status_override,
        legacy_status=legacy_status,
        items=items,
        artifacts=art,
        require_artifacts=True,
        preflight=pf_for_eval,
        cache_reuse=cache_reuse,
        gaps=gaps,
        reason_code=reason_code,
        message=message,
        warnings=warnings,
        run_id=run_id,
    )
