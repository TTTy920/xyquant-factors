"""Rank one stock in each authorized, same-day XYQuant factor cross-section."""
import argparse
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from fractions import Fraction
from io import BytesIO
import json
import math
from pathlib import Path
import re
import sys
from zipfile import ZipFile

import pyarrow as pa
import pyarrow.parquet as pq

sys.dont_write_bytecode = True
_SCRIPTS = str(Path(__file__).resolve().parent)
_PLUGIN_ROOT = str(Path(__file__).resolve().parents[3])
for _p in (_PLUGIN_ROOT, _SCRIPTS):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from diagnosis_report import render
from news_context import read_payload, recent_news
from shared.cache_reuse import build_diagnosis_cache_request, plan_cache_reuse
from shared.data_preflight import preflight_factor_operation
from shared.execution_status import (
    adapt_diagnosis_result,
    attach_execution_status,
    new_run_id,
)


FACTORS = {
    "ROE_TTM": "descending",
    "EP_TTM": "descending",
    "CloseTrend_240D_Reg": "ascending",
    "Amount_20D_Avg": "ascending",
}
STRATEGIES = ("300增强", "xgb500增强", "xgb1000增强", "xgb2000增强")
POLICY = "four-factor-30pct-v1"
DIAGNOSIS_BOUNDARY_NOTE = (
    "本分区仅基于 4 个固定因子（ROE_TTM、EP_TTM、CloseTrend_240D_Reg、Amount_20D_Avg）的全市场 30% 机械分档"
    "（规则 four-factor-30pct-v1）、预置策略两期历史持仓与已核实公开事件，独立于个股深度研究画像与风险清单；"
    "未纳入其余研究因子、行业同行排名或融资余额，不构成综合买卖评分或投资建议；四因子规则尚未经过收益回测。"
)
MAX_AGE_DAYS = 7  # calendar days, in Asia/Shanghai; never guessed from stale market calendars
MAX_FACTOR_BYTES = 16 * 1024 * 1024
SHANGHAI = timezone(timedelta(hours=8))
CODE = re.compile(r"\d{6}\.(?:SH|SZ|BJ)")


class DataError(ValueError):
    """A fixed, safe-to-report data contract error."""


def iso_date(text):
    if not isinstance(text, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise DataError("日期须为 YYYY-MM-DD")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise DataError("日期无效") from None


def shanghai_today():
    return datetime.now(SHANGHAI).date()


def data_date(value):
    if isinstance(value, datetime):
        if value.tzinfo is not None or value.time() != time.min or getattr(value, "nanosecond", 0):
            raise DataError("数据日期必须是不含时区的午夜日期")
        return value.date()
    if isinstance(value, date):
        return value
    raise DataError("数据日期无效")


def normalize_code(value):
    if not isinstance(value, str):
        return None
    value = value.strip().upper()
    if re.fullmatch(r"(?:SH|SZ|BJ)\d{6}", value):
        value = f"{value[2:]}.{value[:2]}"
    if re.fullmatch(r"\d{6}", value):
        venue = ("BJ" if value.startswith(("4", "8", "92")) else
                 "SH" if value.startswith(("6", "9")) else "SZ")
        value = f"{value}.{venue}"
    return value if CODE.fullmatch(value) else None


def a_share(code):
    return bool(code and (
        (code.endswith(".SH") and code.startswith("6")) or
        (code.endswith(".SZ") and code.startswith(("00", "30"))) or
        (code.endswith(".BJ") and code.startswith(("43", "83", "87", "88", "92")))
    ))


def rank_panel(table, stock, day, direction):
    if direction not in ("ascending", "descending"):
        raise DataError("因子排序方向不受支持")
    schema = table.schema
    if (set(schema.names) != {"date", "stock_cd", "alpha"} or len(schema) != 3
            or not (pa.types.is_string(schema.field("stock_cd").type)
                    or pa.types.is_large_string(schema.field("stock_cd").type))
            or not (pa.types.is_floating(schema.field("alpha").type)
                    or pa.types.is_integer(schema.field("alpha").type))):
        raise DataError("因子表字段与已验收的 date/stock_cd/alpha 契约不符")
    seen, values = set(), {}
    non_a = 0
    for stamp, raw, value in zip(table["date"].to_pylist(), table["stock_cd"].to_pylist(),
                                 table["alpha"].to_pylist()):
        if data_date(stamp) != day:
            raise DataError("因子导出包含请求日之外的日期")
        code = normalize_code(raw)
        if code:
            if code in seen:
                raise DataError("因子截面含重复股票键")
            seen.add(code)
        if not a_share(code):
            non_a += 1
        elif value is not None and math.isfinite(value):
            values[code] = value

    value = values.get(stock)
    n = len(values)
    row = {
        "direction": direction, "value": value, "rank": None, "band": None,
        "top_position_pct": None, "tie_count": None, "valid_count": n,
        "missing_count": table.num_rows - non_a - n,
        "excluded_non_a": non_a,
        "status": "valid" if value is not None else "no_finite_value" if stock in seen else "not_in_export",
    }
    if value is not None:
        better = sum(v > value for v in values.values()) if direction == "descending" else sum(v < value for v in values.values())
        tied = sum(v == value for v in values.values())
        row.update(rank=better + 1, tie_count=tied)
        if n >= 2:
            pos = Fraction(2 * better + tied - 1, 2 * (n - 1))
            row["top_position_pct"] = round(float(pos * 100), 4)
            row["band"] = "top" if pos <= Fraction(3, 10) else "bottom" if pos >= Fraction(7, 10) else "middle"
    return row


def factor_ranks(archive, stock, day):
    expected = {name + ".parquet": name for name in FACTORS}
    tables = {}
    with ZipFile(BytesIO(archive)) as bundle:
        entries = bundle.infolist()
        if (len(entries) > 12 or sum(f.file_size for f in entries) > MAX_FACTOR_BYTES
                or len({f.filename for f in entries}) != len(entries)):
            raise DataError("因子压缩包大小或文件集合不合法")
        for entry in entries:
            if Path(entry.filename).suffix.lower() not in (".parquet", ".pqt"):
                continue  # metadata is never unpacked or interpreted
            if entry.filename not in expected:
                raise DataError("因子压缩包含未预期的 Parquet 文件")
            f = expected[entry.filename]
            with bundle.open(entry) as member:
                table = pq.read_table(BytesIO(member.read()))
            tables[f] = rank_panel(table, stock, day, FACTORS[f])
    if set(tables) != set(FACTORS):
        raise DataError("因子压缩包未包含全部四个因子文件")
    return {name: tables[name] for name in FACTORS}


def decision(ranks, factor_day, as_of):
    counts = Counter(result["band"] for result in ranks.values() if result["band"] is not None)
    age = (as_of - factor_day).days if factor_day is not None else None
    if age is None or age < 0:
        status, reason = "insufficient_data", "no_common_factor_date"
    elif age > MAX_AGE_DAYS:
        status, reason = "insufficient_data", "stale_factor_date"
    elif sum(counts.values()) < 3:
        status, reason = "insufficient_data", "too_few_rankable_factors"
    elif counts["top"] >= 3 and not counts["bottom"]:
        status, reason = "supports_holding", "three_or_more_top_no_bottom"
    elif counts["bottom"] >= 3 and not counts["top"]:
        status, reason = "does_not_support_holding", "three_or_more_bottom_no_top"
    else:
        status, reason = "review", "mixed_or_not_concentrated"
    return {
        "status": status, "reason": reason, "policy": POLICY, "factor_age_days": age,
        "max_factor_age_days": MAX_AGE_DAYS, "rankable_factors": sum(counts.values()),
        "bands": {band: counts[band] for band in ("top", "middle", "bottom")},
        "missing_factors": [name for name in FACTORS if ranks.get(name, {}).get("band") is None],
        "holdings_used": False, "risk_checks": "not_verified", "backtest_verified": False,
    }


def summarize_holdings(holdings):
    states = Counter(row["status"] for row in holdings.values())
    changes = Counter(row["change"] for row in holdings.values() if row["status"] == "compared")
    verified = [row["current"] for row in holdings.values() if row["current"] is not None]
    return {
        "requested": len(holdings), "two_verified_snapshots": states["compared"],
        "one_verified_snapshot": states["no_comparable_previous"],
        "reported_only": states["reported_only"], "catalog_only": states["catalog_only"],
        "verified_held": sum(row["held"] for row in verified),
        "verified_not_held": sum(not row["held"] for row in verified),
        "unknown_holding_state": len(holdings) - len(verified),
        "changes": dict(changes),
    }


def rank_from_panel_dict(panel, excluded_non_a, stock, direction):
    """Rank one stock from an already-verified same-day A-share panel dict using identical diagnosis rules."""
    if direction not in ("ascending", "descending"):
        raise DataError("因子排序方向不受支持")
    seen = set()
    values = {}
    a_rows = 0
    for raw, value in panel.items():
        code = normalize_code(raw)
        if code:
            seen.add(code)
        if a_share(code):
            a_rows += 1
            if value is not None and math.isfinite(value):
                values[code] = float(value)
    value = values.get(stock)
    n = len(values)
    row = {
        "direction": direction, "value": value, "rank": None, "band": None,
        "top_position_pct": None, "tie_count": None, "valid_count": n,
        "missing_count": a_rows - n,
        "excluded_non_a": int(excluded_non_a or 0),
        "status": "valid" if value is not None else "no_finite_value" if stock in seen else "not_in_export",
    }
    if value is not None:
        better = sum(v > value for v in values.values()) if direction == "descending" else sum(v < value for v in values.values())
        tied = sum(v == value for v in values.values())
        row.update(rank=better + 1, tie_count=tied)
        if n >= 2:
            pos = Fraction(2 * better + tied - 1, 2 * (n - 1))
            row["top_position_pct"] = round(float(pos * 100), 4)
            row["band"] = "top" if pos <= Fraction(3, 10) else "bottom" if pos >= Fraction(7, 10) else "middle"
    return row


def evaluate_holdings(project, attribution_version, manifest_sha256, strategies, holdings_catalog, stock, as_of,
                      errors, *, issue_codes=None, requested=True):
    from sources import CACHE_ERRORS, AttributionCache, MissingCacheData, catalog_coverage, empty_holding, holding_changes

    coverage = catalog_coverage(holdings_catalog, strategies, as_of, attribution_version, manifest_sha256)
    holdings = {}

    def record_issue(key, message, code):
        errors[key] = message
        if issue_codes is not None:
            issue_codes[key] = code

    if attribution_version and manifest_sha256 and project is not None:
        try:
            cache = AttributionCache(project, attribution_version, manifest_sha256)
        except (DataError, *CACHE_ERRORS) as exc:
            code = "missing_manifest" if isinstance(exc, MissingCacheData) else "invalid_manifest"
            record_issue("holdings", "归因清单或持仓缓存不可用", code)
        else:
            for name in strategies:
                try:
                    holdings[name] = holding_changes(*cache.strategy(name), stock, as_of)
                    holdings[name]["snapshot_summary_available"] = cache.snapshot_summary_available
                except (DataError, *CACHE_ERRORS) as exc:
                    code = "holdings_gap" if isinstance(exc, MissingCacheData) else "invalid_input"
                    record_issue(name, "策略权重或快照不可用", code)
                else:
                    if issue_codes is not None and cache.snapshot_issue:
                        record_issue(name, "策略快照汇总缺失或未通过校验", cache.snapshot_issue)
    elif attribution_version and manifest_sha256:
        record_issue("holdings", "归因清单或持仓缓存不可用", "missing_manifest")
    elif requested:
        record_issue("holdings", "没有取得已校验的归因数据版本", "missing_manifest")

    return {
        name: {
            **holdings.get(name, empty_holding("catalog_only" if name in coverage else "not_available")),
            "catalog_coverage": coverage.get(name),
        }
        for name in strategies
    }


def evaluate_diagnosis_from_panels(
    stock,
    as_of,
    factor_day,
    panels,
    non_a_counts,
    *,
    project=None,
    attribution_version=None,
    manifest_sha256=None,
    strategies=STRATEGIES,
    holdings_catalog=None,
    news=None,
    factor_error=None,
    holdings_requested=True,
    issue_codes=None,
):
    """Evaluate four-factor diagnosis, two-period strategy holdings, and verified news from shared panels."""
    selected_strategies = tuple(dict.fromkeys(strategies or STRATEGIES))
    for name in selected_strategies:
        if name not in STRATEGIES:
            raise DataError(f"不支持的策略名称：{name}")
    attribution_args = (attribution_version, manifest_sha256)
    if any(attribution_args) and not all(attribution_args):
        raise DataError("归因需同时提供版本和清单 SHA-256")

    errors, ranks = {}, {}

    if factor_error:
        errors["factors"] = factor_error
    elif panels:
        missing_four = []
        for fname, direction in FACTORS.items():
            if fname in panels and panels[fname] is not None:
                ranks[fname] = rank_from_panel_dict(panels[fname], (non_a_counts or {}).get(fname, 0), stock, direction)
            else:
                missing_four.append(fname)
        if not ranks:
            errors["factors"] = "没有取得已校验的四因子同日截面导出"
        elif missing_four:
            errors["factors"] = "四因子截面缺少以下因子导出：" + "、".join(missing_four)
    else:
        errors["factors"] = "没有取得已校验的同日因子导出"

    holdings = evaluate_holdings(
        project, *attribution_args, selected_strategies, holdings_catalog, stock, as_of, errors,
        issue_codes=issue_codes, requested=holdings_requested,
    )
    res = report(stock, as_of, factor_day if ranks else None, ranks, holdings, errors, news,
                 holdings_requested=holdings_requested)
    res["boundary_note"] = DIAGNOSIS_BOUNDARY_NOTE
    return res


def report(stock, as_of, factor_day, ranks, holdings, errors, news=None, *, holdings_requested=True):
    verdict = decision(ranks, factor_day, as_of)
    events = recent_news(news, stock, as_of)
    any_result = any(row["rank"] is not None for row in ranks.values()) or any(
        row["current"] or row["reported_observations"] for row in holdings.values()
    )
    complete = not errors and verdict["status"] != "insufficient_data" and (
        not holdings_requested or all(
            row["status"] == "compared" and not row["skipped_snapshot_dates"] for row in holdings.values()
        )
    )
    status = "no_result"
    if any_result or events["items"]:
        status = "success" if complete and any_result else "partial_success"
    result = {
        "status": status,
        "stock": stock, "as_of": as_of.isoformat(), "factor_date": factor_day.isoformat() if factor_day else None,
        "universe": "authorized_export_a_share_codes_not_verified_all_a",
        "ranks": ranks, "holding_decision": verdict, "holdings": holdings,
        "holdings_role": "historical_reference", "holdings_summary": summarize_holdings(holdings),
        "news": events, "errors": errors,
    }
    result["report_markdown"] = render(result, FACTORS)
    return result


def _scope_diagnosis_preflight(preflight, result):
    """Describe executable holdings separately from a rejected factor input."""
    if (preflight.overall_status != "blocked" or preflight.can_proceed
            or preflight.authorization_state not in {"verified", "unknown"}
            or "factors" not in result["errors"] or result["ranks"]
            or not any(row["current"] or row["reported_observations"] for row in result["holdings"].values())):
        return preflight

    factor_blockers = {
        ("required_factors", "invalid_factor_cache"),
        ("required_factors", "missing_required_factor"),
        ("time_coverage", "cache_time_coverage_partial"),
    }
    factor_gaps = {("required_factors", "missing_factor"), ("time_coverage", "date_coverage_gap")}
    blockers = preflight.blocking_reasons
    if (not blockers or any((issue.dimension, issue.code) not in factor_blockers for issue in blockers)
            or any(gap.blocking and (gap.dimension, gap.gap_type) not in factor_gaps for gap in preflight.gaps)):
        return preflight

    summary = preflight.to_dict()
    summary.update(overall_status="partial_ready", ready=True, can_proceed=True)
    summary["available_range"].update(
        by_method={
            "factors": {"status": "blocked", "reason_code": blockers[0].code},
            "holdings": {"status": "ready"},
        },
        executable_methods=["holdings"],
        blocked_methods=["factors"],
    )
    return summary


def main(argv=None):
    from sources import CACHE_ERRORS, AttributionCache, catalog_coverage, empty_holding, factor_archive, holding_changes

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stock", required=True)
    parser.add_argument("--as-of", help="optional historical cut-off, YYYY-MM-DD; default Shanghai date")
    parser.add_argument("--project", required=True, type=Path, help="existing project containing verified MCP downloads")
    parser.add_argument("--factor-job")
    parser.add_argument("--factor-sha256")
    parser.add_argument("--factor-date")
    parser.add_argument("--attribution-version")
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--strategy", choices=STRATEGIES, action="append", help="repeatable; default all four")
    stdin = parser.add_mutually_exclusive_group()
    stdin.add_argument("--news-stdin", action="store_true", help=argparse.SUPPRESS)
    stdin.add_argument("--context-stdin", action="store_true", help="read holdings_catalog and host-verified news as UTF-8 JSON")
    args = parser.parse_args(argv)
    result, code = {}, 2
    run_id = None
    cache_reuse = None
    preflight_obj = None
    try:
        stock = normalize_code(args.stock)
        today = shanghai_today()
        as_of = iso_date(args.as_of) if args.as_of else today
        if not a_share(stock):
            raise DataError("请输入有效的 A 股代码，建议带交易所后缀")
        if as_of > today:
            raise DataError("查询日期不能晚于上海时间的今天")
        if not args.project.is_absolute() or not args.project.is_dir():
            raise DataError("请指定已存在项目的绝对路径")
        factor_args = (args.factor_job, args.factor_sha256, args.factor_date)
        attribution_args = (args.attribution_version, args.manifest_sha256)
        if (any(factor_args) and not all(factor_args)) or (any(attribution_args) and not all(attribution_args)):
            raise DataError("因子任务需同时提供编号、SHA-256 和日期；归因需同时提供版本和清单 SHA-256")
        factor_day = iso_date(args.factor_date) if args.factor_date else None
        if factor_day and factor_day > as_of:
            raise DataError("因子截面不能晚于查询日期")
        context = {}
        if args.context_stdin or args.news_stdin:
            try:
                body = read_payload(sys.stdin.buffer)
                context = {"news": body} if args.news_stdin else body
            except ValueError:
                context = {"news": {}}
        strategies = tuple(dict.fromkeys(args.strategy or STRATEGIES))
        coverage = catalog_coverage(context.get("holdings_catalog"), strategies, as_of, *attribution_args)
        errors, ranks, holdings = {}, {}, {}
        diag_cache_plan = None
        if all(factor_args):
            try:
                diag_req = build_diagnosis_cache_request(
                    args.project,
                    day=factor_day.isoformat(),
                    target_stock=stock,
                    expected_job_id=args.factor_job,
                    expected_sha256=args.factor_sha256,
                )
                diag_cache_plan = plan_cache_reuse(diag_req, verify_sha256=True)
                cache_reuse = diag_cache_plan.to_execution_status_summary()
            except Exception:
                cache_reuse = None
            try:
                ranks = factor_ranks(factor_archive(args.project, *factor_args), stock, factor_day)
                if cache_reuse is not None:
                    cache_reuse["reused"] = True
                    cache_reuse["verified_sha256"] = True
                    cache_reuse["content_verified"] = True
                    cache_reuse["fast_scan_only"] = False
            except DataError as exc:
                errors["factors"] = str(exc)
                if cache_reuse is not None:
                    cache_reuse["reused"] = False
                    if cache_reuse.get("decision") == "hit":
                        cache_reuse["decision"] = "rejected"
            except CACHE_ERRORS:
                errors["factors"] = "因子导出缓存或校验不可用"
                if cache_reuse is not None:
                    cache_reuse["reused"] = False
                    if cache_reuse.get("decision") == "hit":
                        cache_reuse["decision"] = "rejected"
        else:
            errors["factors"] = "没有取得已校验的同日因子导出"
        holdings_reused = False
        if all(attribution_args):
            try:
                cache = AttributionCache(args.project, *attribution_args)
                for name in strategies:
                    try:
                        holdings[name] = holding_changes(*cache.strategy(name), stock, as_of)
                        holdings[name]["snapshot_summary_available"] = cache.snapshot_summary_available
                        holdings_reused = True
                    except (DataError, *CACHE_ERRORS):
                        errors[name] = "策略权重或快照不可用"
            except (DataError, *CACHE_ERRORS):
                errors["holdings"] = "归因清单或持仓缓存不可用"
        else:
            errors["holdings"] = "没有取得已校验的归因数据版本"
        if holdings_reused:
            if cache_reuse is None:
                cache_reuse = {
                    "schema_version": "xyquant-rc15-cache-v1",
                    "decision": "hit",
                    "reused": True,
                    "verified_sha256": True,
                    "content_verified": True,
                    "fast_scan_only": False,
                    "hits": [],
                    "misses": [],
                    "warnings": [],
                }
            cache_reuse.setdefault("hits", []).append({
                "cache_kind": "holdings_cache",
                "resource": f"attribution-holdings:{args.attribution_version}",
                "fingerprint": args.manifest_sha256,
                "data_version": args.attribution_version,
                "scope_verified": True,
                "reused": True,
            })
            if cache_reuse.get("misses") and cache_reuse.get("hits"):
                cache_reuse["decision"] = "partial_hit"
                cache_reuse["reused"] = True
        holdings = {
            name: {**holdings.get(name, empty_holding("catalog_only" if name in coverage else "not_available")),
                   "catalog_coverage": coverage.get(name)}
            for name in strategies
        }
        result = report(stock, as_of, factor_day if ranks else None, ranks, holdings, errors, context.get("news"))
        code = 2 if result["status"] == "no_result" else 0
        pf_cache = diag_cache_plan.to_preflight_summary() if diag_cache_plan is not None else cache_reuse
        day_iso = factor_day.isoformat() if factor_day else as_of.isoformat()
        preflight_obj = preflight_factor_operation(
            "diagnosis",
            project=args.project,
            start=day_iso,
            end=day_iso,
            as_of=as_of.isoformat(),
            required_factors=list(FACTORS.keys()) if all(factor_args) else None,
            cache_reuse=pf_cache,
        )
        preflight_obj = _scope_diagnosis_preflight(preflight_obj, result)
    except DataError as exc:
        result = {"status": "error", "message": str(exc)}
    exec_status = adapt_diagnosis_result(
        result,
        exit_code=code,
        run_id=run_id,
        preflight=preflight_obj,
        cache_reuse=cache_reuse,
    )
    result = attach_execution_status(result, exec_status)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return code


if __name__ == "__main__":
    # Keep one module identity for helpers importing the engine.
    sys.modules["diagnosis"] = sys.modules[__name__]
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
