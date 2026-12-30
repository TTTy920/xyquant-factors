#!/usr/bin/env python3
"""Local, offline condition/event study. Run Python with -B to avoid bytecode."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile
import zipfile

sys.dont_write_bytecode = True

import numpy as np
import pandas as pd

from cr_diagnostics import event_sample, sensitivity
from cr_engine import event_indices, event_returns, industry_grid, summarize, summarize_path
from cr_io import VERSION, Reader, confined, csv_write, dump, import_candidates, iso, label, load, panel_wide, signal_stage
from cr_report import write_report
from cr_rules import IDENT, evaluate, parse, validate
from shared.security_scope import description, filter_frame, resolve_scope

PLUGIN_VERSION = load(Path(__file__).resolve().parents[3] / "plugin.json")["version"]


def integer(v, low, high):
    if type(v) is not int or not low <= v <= high:
        raise ValueError("整数配置越出支持范围")
    return v


def settings(cfg):
    allowed = {"start", "end", "as_of", "mode", "calendar", "listed", "prices", "price_through", "industry", "industry_max_age",
               "factors", "rules", "natural_rule", "pools", "candidate_input", "horizons", "entry_lag", "trigger", "cooldown",
               "overlap", "date_block_sessions", "oos_start", "oos_rule_frozen", "allow_observation_only", "security_scope", "evaluation_cutoffs"}
    if not isinstance(cfg, dict) or set(cfg) - allowed:
        raise ValueError("配置存在不支持字段")
    mode = cfg.get("mode", "daily")
    start, end, asof = (iso(cfg[key]) for key in ("start", "end", "as_of"))
    if mode not in {"daily", "snapshot"} or not start <= end <= asof or (mode == "snapshot" and start != end):
        raise ValueError("模式或日期范围无效；snapshot 只能是单日")
    keys = set(cfg) & {"rules", "natural_rule", "candidate_input"}
    if len(keys) != 1 or (mode == "snapshot" and "candidate_input" in keys):
        raise ValueError("只能二选一提交规则（JSON/受限中文）或提供逐日候选包")
    for k in ("allow_observation_only", "oos_rule_frozen"):
        if k in cfg and type(cfg[k]) is not bool:
            raise ValueError("声明字段必须是布尔值")
    if "candidate_input" in cfg and not cfg.get("allow_observation_only"):
        raise ValueError("外部候选需显式允许未核验时点口径")
    if mode == "snapshot" and set(cfg) & {"prices", "price_through", "oos_start", "oos_rule_frozen", "evaluation_cutoffs"}:
        raise ValueError("snapshot 只做名单、不计算收益")
    rule = (parse(cfg["natural_rule"]) if "natural_rule" in keys else validate(cfg["rules"]) if "rules" in keys else None)
    terms = next(iter(rule.values())) if rule else []
    factors = cfg.get("factors", {})
    if not isinstance(factors, dict) or set(factors) != {t["factor"] for t in terms} or not all(re.fullmatch(IDENT, k) for k in factors):
        raise ValueError("factors 必须精确配置规则中使用的列")
    shards = [s for value in factors.values() for s in (value if isinstance(value, list) else [value])]
    if not all(isinstance(s, dict) for s in shards):
        raise ValueError("每个因子来源须为 JSON 对象")
    # Source labels and row dates are not independent release or revision attestations.
    observation = True
    if not cfg.get("allow_observation_only"):
        raise ValueError("历史观测未证明因子发布/修订时点；须显式启用观察口径，否则拒绝运行")
    pools = cfg["pools"]
    if not isinstance(pools, list) or not 1 <= len(pools) <= 12:
        raise ValueError("需要 1–12 个公开池")
    ids = []
    for pool in pools:
        if (not isinstance(pool, dict) or set(pool) - {"id", "visibility", "kind", "membership", "index_code"}
                or pool.get("visibility") != "public" or pool.get("kind") not in {"listed", "daily_membership", "observed_snapshot", "upstream_evaluated"}
                or (pool["kind"] == "daily_membership") != ("membership" in pool)
                or (pool["kind"] == "observed_snapshot" and mode != "snapshot")
                or (pool["kind"] == "upstream_evaluated" and (not {"candidate_input", "security_scope"} <= cfg.keys() or "listed" in cfg))
                or ("index_code" in pool and (pool["kind"] != "daily_membership" or
                    not re.fullmatch(r"[0-9]{6}\.(?:SH|SZ)", str(pool["index_code"]))))):
            raise ValueError("仅支持公开历史上市池/逐日成员，或单日观测池；禁止静态名单回填")
        ids.append(label(pool["id"]).lower())
    if len(set(ids)) != len(ids) or ("candidate_input" in cfg and len(ids) != 1):
        raise ValueError("池标识重复，或候选包与多池配置不兼容")
    if (any(p["kind"] in {"listed", "daily_membership"} for p in pools) and "listed" not in cfg) or (mode == "daily" and "prices" not in cfg):
        raise ValueError("缺少历史上市状态或复权价格")
    horizons = cfg.get("horizons", [1, 5, 20, 60])
    if not isinstance(horizons, list) or not 1 <= len(horizons) <= 20:
        raise ValueError("须配置 1–20 个持有期")
    horizons = sorted({integer(h, 1, 250) for h in horizons})
    lag = integer(cfg.get("entry_lag", 1), 1, 20)
    cooldown = integer(cfg.get("cooldown", 0), 0, 250)
    overlap, trigger = cfg.get("overlap", "drop"), cfg.get("trigger", "edge")
    if overlap not in {"drop", "allow"} or trigger not in {"first", "edge", "every"}:
        raise ValueError("无效的去重/重叠策略")
    oos = iso(cfg["oos_start"]) if "oos_start" in cfg else None
    if (oos is not None and not start < oos <= end) or (cfg.get("oos_rule_frozen") and oos is None):
        raise ValueError("样本外边界须在信号期内部")
    price_through = iso(cfg["price_through"]) if "price_through" in cfg else asof
    if price_through > asof:
        raise ValueError("价格数据截止不能晚于 as_of")
    evaluation = cfg.get("evaluation_cutoffs", [cfg["end"], cfg["as_of"]])
    if not isinstance(evaluation, list) or not 1 <= len(evaluation) <= 8:
        raise ValueError("评价截止须为 1–8 个有序日期")
    evaluation = [iso(d) for d in evaluation]
    if evaluation != sorted(evaluation) or evaluation[0] != end or evaluation[-1] != asof:
        raise ValueError("评价截止须升序，首日等于信号期末、末日等于 as_of")
    evaluation = list(dict.fromkeys(evaluation))
    return (start, end, asof, mode, rule, terms, observation, pools, horizons, lag, cooldown, overlap, trigger, oos,
            price_through, integer(cfg.get("date_block_sessions", 10), 1, 500), evaluation)


def _candidate_records(axis, selected, known):
    columns = known.columns.to_numpy()
    for d, present, picked in zip(axis.strftime("%Y-%m-%d"), known.to_numpy(dtype=bool), selected.to_numpy(dtype=bool)):
        for code, choice in zip(columns[present], picked[present]):
            yield d, code, int(choice)


def run(root, cfg, out):
    (start, end, asof, mode, rule, terms, observation, pools, horizons, lag, cooldown, overlap,
     trigger, oos, price_through, block, evaluation) = settings(cfg)
    security = resolve_scope(cfg)
    explicit_scope = "security_scope" in cfg
    excluded = {}

    def scoped(name, frame):
        result, excluded[name] = filter_frame(frame, security)
        return result

    read = Reader(root)
    calendar = pd.DatetimeIndex(read.panel("calendar", cfg["calendar"], end=asof).date.sort_values())
    if calendar.empty or end > calendar[-1] or start < calendar[0]:
        raise ValueError("日历不能覆盖信号窗口；请使用已知信号日期")
    axis = calendar[(start <= calendar) & (calendar <= end)]
    if axis.empty or (mode == "snapshot" and axis[0] != start):
        raise ValueError("信号期无交易日")
    first = calendar.get_loc(axis[0])
    lookback = max((t.get("lookback", 0) for t in terms), default=0)
    warm = calendar[max(0, first-lookback)]
    calendar = calendar[calendar >= warm]
    if len(calendar) > 3000:
        raise ValueError("单次日历窗口超过 3000 个交易日")
    positions = calendar.get_indexer(axis)
    factor_frames = {k: scoped("factor." + k, read.factor("factor." + k, v, warm, end)) for k, v in cfg.get("factors", {}).items()}
    upstream = None
    if "candidate_input" in cfg:
        upstream, source = import_candidates(root, cfg["candidate_input"], axis, asof, pools[0], security, explicit_scope)
        read.audit["candidate_input"] = source
    listed = scoped("listed", read.panel("listed", cfg["listed"], "member", warm, end)) if "listed" in cfg else None
    membership = {p["id"]: scoped("membership_" + p["id"], read.panel("membership_" + p["id"], p["membership"], "member", warm, end))
                  for p in pools if "membership" in p}
    if listed is not None:
        codes = pd.Index(sorted(listed.stock_code.unique()))
    elif upstream is not None:
        codes = pd.Index(sorted(upstream.stock_code.unique()))
    else:
        codes = pd.Index(sorted({k for fs in factor_frames.values() for k in fs.stock_code.unique()}))
    if len(calendar) * len(codes) > 18_000_000:
        raise ValueError("面板尺寸超限")
    for frame in [*factor_frames.values(), *membership.values(), *([listed] if listed is not None else [])]:
        if not frame.date.isin(calendar).all():
            raise ValueError("输入在分析窗内含非交易日日频观测")
    avail_pos = -1
    evaluation_positions = []
    px = None
    if mode == "daily":
        pxframe = scoped("prices", read.panel("prices", cfg["prices"], "adj_close", axis[0], price_through))
        if not pxframe.date.isin(calendar).all():
            raise ValueError("日频价格含非交易日")
        price_days = pd.DatetimeIndex(pxframe.loc[pxframe.adj_close > 0, "date"].unique()).sort_values()
        for cutoff in evaluation:
            last = price_days.searchsorted(cutoff, side="right") - 1
            available = calendar.get_loc(price_days[last]) if last >= 0 else -1
            evaluation_positions.append((cutoff.strftime("%Y-%m-%d"), available))
        avail_pos = evaluation_positions[-1][1]
        px = panel_wide(pxframe, "adj_close", calendar, codes).to_numpy()
    industry_max_age = integer(cfg.get("industry_max_age", 70), 1, 365)
    industry = (read.panel("industry", cfg["industry"], "industry", axis[0]-pd.Timedelta(days=industry_max_age), end)
                if mode == "daily" and "industry" in cfg else None)
    if industry is not None:
        industry = scoped("industry", industry)
    industries = industry_grid(industry, calendar, codes, industry_max_age)
    factors = {k: panel_wide(f, "value", calendar, codes) for k, f in factor_frames.items()}
    listed_grid = None if listed is None else panel_wide(listed, "member", calendar, codes)
    outputs = []
    for p in pools:
        pool_id = p["id"]
        kind = p["kind"]
        if kind == "observed_snapshot":
            in_pool = pd.DataFrame(False, index=calendar, columns=codes)
            for f in factors.values():
                in_pool |= f.notna()
            unknown_pool = pd.Series(0, index=calendar)
        elif kind == "upstream_evaluated":
            in_pool = panel_wide(upstream, "selected", calendar, codes).notna()
            unknown_pool = pd.Series(0, index=calendar)  # No membership claim outside the evaluated rows.
        else:
            in_pool = listed_grid.eq(1)
            unknown_pool = listed_grid.isna().sum(axis=1)
            if kind == "daily_membership":
                known_members = panel_wide(membership[pool_id], "member", calendar, codes)
                unknown_pool = ((listed_grid.isna() & ~known_members.eq(0)) | (listed_grid.eq(1) & known_members.isna())).sum(axis=1)
                in_pool &= known_members.eq(1)
        if rule:
            selected, known, term_missing = evaluate(rule, factors, in_pool)
        else:
            if not upstream.stock_code.isin(codes).all():
                raise ValueError("上游候选出现原池未覆盖的股票")
            decision = panel_wide(upstream, "selected", calendar, codes)
            if (decision.eq(True) & ~in_pool).to_numpy().any():
                raise ValueError("上游入选不在已知历史原池内")
            known = panel_wide(upstream, "known", calendar, codes).eq(True) & in_pool
            selected, term_missing = decision.eq(True) & known, []
        day_rows = []
        for i in positions:
            n, k, s = (int(x.iloc[i].sum()) for x in (in_pool, known, selected))
            day_rows.append(dict(date=calendar[i].strftime("%Y-%m-%d"), pool_n=n, known_n=k, selected_n=s,
                                 rule_missing_n=n-k, membership_unknown_n=int(unknown_pool.iloc[i])))
        events, summaries, paths, event_counts = [], [], [], {}
        sensitivity_rows, maturity_rows = [], []
        event_set_sha256 = None
        pool_rows = sum(d["pool_n"] for d in day_rows)
        known_rows = sum(d["known_n"] for d in day_rows)
        selected_rows = sum(d["selected_n"] for d in day_rows)
        no_result_reason = ("no_evaluable_pool" if not pool_rows or (upstream is not None and upstream.empty) else
                            "no_known_decisions" if not known_rows else "no_selected_signals" if not selected_rows else None)
        if mode == "daily" and no_result_reason is None:
            event_keys, event_counts = event_indices(selected, known, positions, max(horizons), trigger, cooldown, overlap)
            if len(event_keys) * max(horizons) > 3_000_000:
                raise ValueError("事件路径过多；请缩短信号日期或持有期")
            event_counts["accepted_events"] = len(event_keys)
            digest = hashlib.sha256()
            for i, j in event_keys:
                digest.update(f"{calendar[i]:%Y-%m-%d},{codes[j]}\n".encode("ascii"))
            event_set_sha256 = digest.hexdigest()
            events, curves = event_returns(event_keys, calendar, codes, px, in_pool.to_numpy(), known.to_numpy(),
                                           selected.to_numpy(), industries, horizons, lag, avail_pos, oos)
            summaries = summarize(events, pool_id, horizons, lag, block, positions[0], axis, oos is not None)
            paths = summarize_path(curves)
            sensitivity_rows, maturity_rows = sensitivity(selected, known, positions, calendar, codes, px, in_pool.to_numpy(),
                                                           horizons, lag, evaluation_positions, block)
        elif mode == "daily":
            event_counts = {"accepted_events": 0}
        count_fields = ("pool_n", "known_n", "selected_n", "rule_missing_n", "membership_unknown_n")
        missing = {key: sum(d[key] for d in day_rows) for key in count_fields}
        missing["days_without_selection"] = sum(d["selected_n"] == 0 for d in day_rows)
        missing["days_without_known_decisions"] = sum(d["known_n"] == 0 for d in day_rows)
        missing["terms_missing"] = [int(m.iloc[positions].sum()) for m in term_missing]
        missing["event_status_counts"] = {s: sum(e["status"] == s for e in events) for s in
                                          ("valid", "immature_entry", "immature_exit", "missing_entry_price", "missing_exit_price")}
        original = {"id": pool_id, "visibility": "public", "kind": kind}
        if "index_code" in p:
            original.update(index_code=p["index_code"], version=p["membership"]["version"])
        date_span = {"start": axis[0].strftime("%Y-%m-%d"), "end": axis[-1].strftime("%Y-%m-%d")}
        resolved_rule = rule or {"source": "validated_daily_candidate_input"}
        stages = [signal_stage({"rules": rule}, "conditional-return")] if rule else read.audit["candidate_input"]["signal_stages"]
        signal_definition = {"levels": stages, "status": "reported" if all(s["status"] == "reported" for s in stages) else "incomplete_unknown",
                             "stage_count_evidence": read.audit.get("candidate_input", {}).get("candidate_audit_summary", []),
                             "interpretation": "descriptive_observation_only"}
        rule_digest = hashlib.sha256(json.dumps(resolved_rule, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        meta = dict(version=VERSION, plugin_version=PLUGIN_VERSION, schema_version=1, schema="xyquant-candidates-v1",
                    source="conditional-return", skill="conditional-return", **date_span, date_range=date_span,
                    as_of=asof.strftime("%Y-%m-%d"), date_axis=list(axis.strftime("%Y-%m-%d")), mode=mode,
                    pool=original, original_pool=original, point_in_time=False, visibility="authorized-use-only",
                    security_scope=description(security, explicit_scope, {k: v for k, v in excluded.items() if not k.startswith("membership_") or k == "membership_" + pool_id}),
                    rules=resolved_rule, rules_sha256=rule_digest, signal_definition=signal_definition,
                    primary_event_sample=event_sample(events) if mode == "daily" else None, missing=missing, missing_statistics=missing,
                    event_counts=event_counts, event_set_sha256=event_set_sha256,
                    availability_status="observation_only", result_status="no_results" if no_result_reason else "available",
                    no_result_reason=no_result_reason,
                    source_audit={k: v for k, v in read.audit.items() if not k.startswith("membership_") or k == "membership_"+pool_id},
                    study={"entry_lag": lag, "horizons": horizons, "trigger": trigger, "cooldown": cooldown, "overlap": overlap,
                           "evaluation_cutoffs": [d for d, _ in evaluation_positions],
                           "cutoff_price_coverage": [{"cutoff": d, "price_covered_through": calendar[i].strftime("%Y-%m-%d") if i >= 0 else None}
                                                     for d, i in evaluation_positions],
                           "historical_listing_filter": kind in {"listed", "daily_membership"},
                           "prices_usable_through": calendar[avail_pos].strftime("%Y-%m-%d") if avail_pos >= 0 else None,
                           "oos_start": oos.strftime("%Y-%m-%d") if oos is not None else None,
                           "oos_rule_frozen_user_declaration": cfg.get("oos_rule_frozen", False),
                           "industry_max_age_days": industry_max_age, "requested_date_block_sessions": block})
        status = "snapshot_only" if mode == "snapshot" else "ok"
        if mode == "daily" and (observation or missing["rule_missing_n"] or missing["membership_unknown_n"] or
                               missing["event_status_counts"]["valid"] != len(events) or not events):
            status = "partial_success"
        if no_result_reason:
            status = "no_results"
        outputs.append((pool_id, meta, day_rows, events, summaries, paths, status, selected.loc[axis], known.loc[axis],
                        sensitivity_rows, maturity_rows))
    out.mkdir(parents=True, exist_ok=False)
    previous_temp = tempfile.tempdir
    try:
        # openpyxl writes intermediary XML streams; force even those inside the run directory.
        with tempfile.TemporaryDirectory(prefix=".xlsx-", dir=out) as temp:
            tempfile.tempdir = temp
            if len(outputs) > 1:
                dump(out / "pools.json", {name: {"report": "report.html" if i == 0 else f"pools/{name}/report.html", "status": status}
                                         for i, (name, _, _, _, _, _, status, _, _, _, _) in enumerate(outputs)})
            for i, (name, meta, days, events, stats, paths, status, selected, known, cases, maturity) in enumerate(outputs):
                dest = out if i == 0 else out / "pools" / name
                if i:
                    dest.mkdir(parents=True, exist_ok=False)
                csv_write(dest / "candidates.csv", ["date", "stock_code", "selected"], _candidate_records(axis, selected, known))
                write_report(dest, meta, days, events, stats, paths, status, cases, maturity)
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    finally:
        tempfile.tempdir = previous_temp
    return {"status": outputs[0][6], "mode": mode, "pools": {r[0]: r[1]["event_counts"] for r in outputs},
            "dialogue_report": "dialogue.md", "report": "report.json"}


def main(argv=None):
    ap = argparse.ArgumentParser(description="条件收益：本地受限规则、逐日历史事件、截尾及对照")
    subs = ap.add_subparsers(dest="command", required=True)
    p = subs.add_parser("parse")
    p.add_argument("--text", required=True)
    p = subs.add_parser("run")
    p.add_argument("--project", default=".")
    p.add_argument("--config", required=True, help="项目相对路径")
    p.add_argument("--out", required=True, help="项目内新输出目录；不覆盖")
    args = ap.parse_args(argv)
    try:
        if args.command == "parse":
            result = parse(args.text)
        else:
            root = Path(args.project).resolve(strict=True)
            config = load(confined(root, args.config))
            out = confined(root, args.out)
            if out.exists():
                raise ValueError("输出目录已存在；不会覆盖")
            result = run(root, config, out)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0
    except (ValueError, OSError, KeyError, TypeError, IndexError, OverflowError, RuntimeError, zipfile.BadZipFile) as exc:
        # Never echo source paths/values from third-party parsing or system errors.
        message = str(exc) if type(exc) is ValueError and re.match(r"^[\u3400-\u9fffA-Za-z_-]*[\u3400-\u9fff]", str(exc)) else type(exc).__name__
        print(json.dumps({"status": "invalid_input", "error": message}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
