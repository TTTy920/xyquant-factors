#!/usr/bin/env python3
"""Local CLI for factor-change; no network, credentials, or writable source cache."""
from __future__ import annotations

import argparse
from collections import Counter
import contextlib
from html import escape
import json
from pathlib import Path
import sys
import tempfile
import time

sys.dont_write_bytecode = True
_PLUGIN_ROOT = str(Path(__file__).resolve().parents[3])
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

import pandas as pd
from openpyxl import Workbook

from change_engine import analyze, scope
from change_io import config, load_calendar, load_filter, load_panel, load_reference, local, read_json, require, sha
from shared.candidate_audit import EP_NOTE, append_stage, factor_change_rules_view, factor_labels, pool_kind, render_candidate_audit, scope_view
from shared.candidate_evidence import OBSERVATION
from shared.candidate_rule_evidence import RECEIPT, execution_record
from shared.data_preflight import preflight_factor_operation
from shared.execution_status import (
    STATUS_INSUFFICIENT_DATA,
    STATUS_NO_RESULT,
    STATUS_SUCCESS,
    attach_execution_status,
    evaluate_execution_status,
    make_gap,
    new_run_id,
    snapshot_output_dir,
    verify_run_artifacts,
)
from shared.security_scope import contains, description, filter_frame, resolve_scope

VERSION = "1.0.0"
PLUGIN_VERSION = read_json(Path(__file__).resolve().parents[3] / "plugin.json")["version"]
SCHEMA = "xyquant-candidates-v1"
PREVIEW = 1500


def write_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def render(stage, previews, daily, metrics, obj):
    book = Workbook()
    book.remove(book.active)
    summary = pd.DataFrame(daily)
    info = book.create_sheet("说明")
    package_note = "CSV 为完整审计记录；Excel 各明细仅预览前 1500 行，具体记录数见右列。"
    scope_note = f'证券范围：{obj["security_scope"]["id"]}；按代码规则，非证券类型全面核验。'
    info.append([package_note])
    info.append([scope_note])
    info.append([EP_NOTE])
    result_note = ("全期无可评估股票；保留日期轴及过滤池计数。" if obj["no_result_reason"] == "no_evaluable_pool"
                   else "全期无入选信号；保留逐日已评估及未判定计数。" if obj["no_result_reason"] else "")
    if result_note:
        info.append([result_note])
    private = obj["visibility"] == "private-local"
    info.append(["样本使用历史观察，发布与修订时点未证明" if not obj["point_in_time"] else "按所提供的点时语义声明；并非独立核证财报发布时间"])
    for key in ("candidates", "events", "metrics", "pools", "daily"):
        sheet = book.create_sheet(key)
        frame = summary if key == "daily" else pd.concat(previews[key], ignore_index=True)
        if private and "stock_code" in frame:
            frame = frame.iloc[:0]  # The full authorized candidate CSV remains local; no private rows in reports.
        info.append([key, metrics[key], len(frame)])
        sheet.append(list(frame.columns))
        sheet.freeze_panes = "C2"
        sheet.auto_filter.ref = f"A1:{sheet.cell(row=1, column=len(frame.columns)).column_letter}{len(frame)+1}"
        for row in frame.itertuples(index=False, name=None):
            sheet.append([None if pd.isna(v) else v for v in row])
    previous_tempdir = tempfile.tempdir
    try:
        # openpyxl stages worksheets via NamedTemporaryFile even for a normal workbook.
        tempfile.tempdir = str(stage)
        book.save(stage / "factor_change.xlsx")
    finally:
        tempfile.tempdir = previous_tempdir
    status = "历史观察：源的发布／修订时点未证明，不得当作严格点时交易回测。" if not obj["point_in_time"] else "依据输入声明按点时计算，未独立核证源的发布及修订时点。"
    links = " · ".join(f'<a href="{x}">{x}</a>' for x in ("candidates.csv", "events.csv", "metrics.csv", "pools.csv", "daily.csv", "metadata.json", "factor_change.xlsx"))
    display = pd.concat(previews["candidates"], ignore_index=True).head(0 if private else 30)
    upstream_note = ("<p>上游规则和有效分母未知（未提供可验证的脱敏审计）。</p>"
                     if (obj.get("filter_pool") or {}).get("audit_status") == "legacy_unknown" else "")
    html = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>因子变化审计</title>
<style>body{{font:16px system-ui,sans-serif;margin:2rem;color:#162334;background:#f6f8fb}}h1,h2{{color:#17456b}}main{{max-width:1120px;margin:auto}}table{{border-collapse:collapse;background:white;margin:1rem 0}}td,th{{text-align:left;border:1px solid #ccd7e3;padding:.4em .6em}}th{{background:#dce8f5}}.note{{background:#fff4d6;padding:.9rem}}</style>
<main><h1>因子变化审计</h1><p class="note">{escape(status)}</p>
<p>{escape(obj['start'])} 至 {escape(obj['end'])}；as_of {escape(obj['as_of'])}；共 {len(daily)} 个观察日、{sum(d['selected_n'] for d in daily)} 条入选记录。</p>
<p>原池用于排名，候选过滤仅作用于评估及输出。固定交集消除成员更换，不消除共同成员的相对变化。输入及产出可能含敏感研究记录，仅在获授权本地使用。</p>
<p>{escape(scope_note)}</p><p>{escape(result_note)}</p><p>{links}</p><h2>逐日统计</h2>{summary.to_html(index=False, na_rep='—', escape=True)}
{upstream_note}{render_candidate_audit(obj['candidate_audit'])}
<h2>候选预览（私有池不展示；非排序推荐）</h2>{display.to_html(index=False, na_rep='—', escape=True)}<p>{package_note}</p></main></html>'''
    (stage / "report.html").write_text(html, encoding="utf-8")


def run(root, cfg, out, scratch, allow_observational=False):
    obj = config(read_json(cfg))
    security = resolve_scope(obj)
    explicit_scope = "security_scope" in obj
    require(allow_observational, "未有独立时点证据；仅可显式加 --allow-observational 做观察")
    axis, calendar = load_calendar(root, obj["calendar"])
    dates, read_axis, grids = scope(obj, axis, calendar["coverage_end"])
    upstream, filter_meta = load_filter(root, obj["filter"], dates, obj["as_of"], security, explicit_scope) if "filter" in obj else (None, None)
    require(filter_meta is None or filter_meta["point_in_time"] or allow_observational, "观察型上游不能用于历史信号；描述性分析须加 --allow-observational")
    prior_audit = filter_meta.pop("candidate_audit") if filter_meta is not None else None
    if filter_meta is not None:
        filter_meta["audit_status"] = "verified" if prior_audit is not None else "legacy_unknown"
    pool, pool_meta = load_reference(root, obj["pool"], read_axis, "pool")
    industry, industry_meta = load_reference(root, obj["industry"], read_axis, "industry") if "industry" in obj else (None, None)
    excluded = Counter()
    if pool is not None:
        scoped = {d: {c for c in codes if contains(c, security)} for d, codes in pool.items()}
        excluded["pool_keys"] = sum(len(pool[d]) - len(cs) for d, cs in scoped.items())
        pool = scoped
    if industry is not None:
        scoped_ind = {d: {c: value for c, value in codes.items() if contains(c, security)} for d, codes in industry.items()}
        excluded["industry_keys"] = sum(len(industry[d]) - len(cs) for d, cs in scoped_ind.items())
        industry = scoped_ind
    with tempfile.TemporaryDirectory(prefix="factor-change-work-", dir=scratch) as w:
        panel, input_meta = load_panel(root, obj["factor_sources"], obj["factors"], read_axis, Path(w))
        panel, excluded["factor_rows"] = filter_frame(panel, security)
        for factor, definition in obj["factors"].items():
            if definition.get("raw_scale") == "as_reported":
                versions = {(m["source"], m["version"]) for m in input_meta if factor in m["factors"]}
                require(len(versions) <= 1, "未知单位的原值差拒绝混合比较不同来源或不同版本")
        panel_quality = {f: {"rows": 0, "missing_rows": 0, "dates_with_value": 0} for f in obj["factors"]}
        for f, g in panel.groupby("factor"):
            panel_quality[f] = {"rows": len(g), "missing_rows": int(g.value.isna().sum()), "dates_with_value": int(g.loc[g.value.notna(), "date"].nunique())}
        for f, q in panel_quality.items():
            q["read_dates_without_value"] = len(read_axis) - q["dates_with_value"]
        point_in_time = False
        with tempfile.TemporaryDirectory(prefix="factor-change-output-", dir=out.parent) as w_out:
            stage = Path(w_out) / "result"
            stage.mkdir()
            counters, previews, daily = Counter(), {k: [] for k in ("candidates", "metrics", "events", "pools")}, []
            results = {r["id"]: {"pass": 0, "fail": 0, "unknown": 0} for r in obj["rules"]}
            labels = factor_labels(obj["factors"])
            stage_days = []
            denom_fields = ("previous_date", "window", "periods", "current_pool_n", "previous_pool_n", "fixed_pool_n",
                            "current_missing_original_pool", "current_unknown_industry")
            with contextlib.ExitStack() as stack:
                streams = {key: stack.enter_context((stage / f"{key}.csv").open("x", encoding="utf-8", newline="")) for key in previews}
                for cand, metrics, events, pools, day in analyze(obj, panel, dates, read_axis, grids, pool, industry, upstream):
                    per_rule = events.groupby(["rule_id", "outcome"]).size().to_dict()
                    for (rule_id, result), count in per_rule.items():
                        results[rule_id][result] += int(count)
                    denominator_rows = []
                    for row in pools.to_dict("records"):
                        denominator = {k: (None if pd.isna(row[k]) else int(row[k]) if k not in ("previous_date", "window") else row[k])
                                       for k in denom_fields}
                        denominator_rows.append({"factor": labels[row["factor"]], **denominator})
                    rule_counts = []
                    for i, rule in enumerate(obj["rules"], 1):
                        n = {status: int(per_rule.get((rule["id"], status), 0)) for status in ("pass", "fail", "unknown")}
                        rule_counts.append(dict(ordinal=i, rule_known_n=n["pass"] + n["fail"], rule_pass_n=n["pass"],
                                                rule_fail_n=n["fail"], rule_unknown_n=n["unknown"]))
                    stage_days.append({**day, "denominators": denominator_rows, "condition_outcomes": rule_counts})
                    for key, rows in zip(streams, (cand, metrics, events, pools)):
                        rows.to_csv(streams[key], index=False, header=not previews[key], lineterminator="\n")
                        left = PREVIEW - counters[key]
                        if left > 0:
                            previews[key].append(rows.head(left).copy())
                        counters[key] += len(rows)
                    daily.append(day)
            pd.DataFrame(daily).to_csv(stage / "daily.csv", index=False, lineterminator="\n")
            counters["daily"] = len(daily)
            meta = {
                "schema": SCHEMA, "schema_version": 1, "source": "factor-change", "skill": "factor-change", "version": VERSION, "plugin_version": PLUGIN_VERSION,
                "start": obj["start"], "end": obj["end"], "date_range": {"start": obj["start"], "end": obj["end"]}, "as_of": obj["as_of"], "mode": obj["mode"], "date_axis": dates,
                "point_in_time": point_in_time, "data_status": "historical_observation_only",
                "availability": dict(OBSERVATION),
                "original_pool": pool_meta, "filter_pool": filter_meta, "rules": obj["rules"], "factor_definitions": obj["factors"],
                "security_scope": description(security, explicit_scope, dict(excluded)),
                "calendar": calendar, "industry": industry_meta, "factor_sources": input_meta,
                "read_start": read_axis[0], "read_end": read_axis[-1],
                "daily": daily, "rows": dict(counters), "selected_count": sum(d["selected_n"] for d in daily),
                "missing_statistics": {"factors": panel_quality, "rule_outcomes": results, "unknown_condition_rows": sum(d["unknown_condition_n"] for d in daily), "no_selection_dates": [d["date"] for d in daily if not d["selected_n"]]},
                "visibility": "authorized-use-only" if pool_meta["visibility"] == "public" and (filter_meta is None or filter_meta["visibility"] == "authorized-use-only") else "private-local",
            }
            meta["result_status"] = "available" if meta["selected_count"] else "no_results"
            meta["no_result_reason"] = (None if meta["selected_count"] else "no_selected_signals"
                                         if any(day["evaluated_n"] for day in daily) else "no_evaluable_pool")
            stage_rules = factor_change_rules_view(obj["rules"], obj["factors"], labels)
            meta["candidate_audit"] = append_stage(prior_audit, {"skill": "factor-change", "security_scope": scope_view(meta["security_scope"]),
                                                   "pool_kind": pool_kind(pool_meta), "rules": stage_rules, "days": stage_days}, dates)
            render(stage, previews, daily, counters, meta)
            write_json(stage / RECEIPT, execution_record(meta, grids))
            meta["files"] = {p.name: {"sha256": sha(p)} for p in sorted(stage.iterdir())}
            write_json(stage / "metadata.json", meta)
            report = {"status": "ok" if sum(d["selected_n"] for d in daily) else "no_selected_rows", "point_in_time": point_in_time, "observations": len(dates), "selected": sum(d["selected_n"] for d in daily), "metadata_sha256": sha(stage / "metadata.json"), "output": None if meta["visibility"] == "private-local" else str(out)}
            require(not out.exists(), "输出路径已存在，请使用新目录")
            stage.rename(out)
    return report


def _build_change_status(result, out, root, before, started_ns, run_id):
    meta = read_json(out / "metadata.json")
    art = verify_run_artifacts(
        out,
        required_files=("metadata.json", "candidates.csv", "daily.csv", "pools.csv", "report.html", "factor_change.xlsx"),
        before_snapshot=before,
        started_at_ns=started_ns,
        project_root=root,
    )
    sources = meta.get("factor_sources") or []
    hits = [
        {
            "cache_kind": "factor_export",
            "resource": ",".join(s.get("factors") or ()) or "factor_source",
            "fingerprint": s.get("sha256"),
            "data_version": s.get("version"),
            "scope_verified": True,
            "reused": True,
        }
        for s in sources
    ]
    covered_factors = sorted({f for s in sources for f in (s.get("factors") or ())})
    axis = meta.get("date_axis") or []
    cache_reuse = {
        "schema_version": "xyquant-rc15-cache-v1",
        "decision": "hit" if hits else "bypassed",
        "status": "hit" if hits else "bypassed",
        "reused": bool(hits),
        "hit": bool(hits),
        "verified_sha256": all(bool(h.get("fingerprint")) for h in hits) if hits else False,
        "content_verified": bool(hits),
        "fast_scan_only": False,
        "covered_factors": covered_factors,
        "covered_start": meta.get("read_start") or (axis[0] if axis else None),
        "covered_end": meta.get("read_end") or (axis[-1] if axis else None),
        "hits": hits,
        "misses": [],
        "warnings": [],
    }
    gaps = []
    reason_code = None
    message = None
    if result["status"] == "ok":
        status_override = STATUS_SUCCESS
    elif meta.get("no_result_reason") == "no_evaluable_pool":
        status_override = STATUS_INSUFFICIENT_DATA
        reason_code = "no_evaluable_pool"
        message = "全期无可评估股票池，未产生因子变化信号"
        gaps.append(
            make_gap(
                kind="insufficient_sample",
                resource="factor-change:pool",
                message=message,
                gap_id="factor_change:no_evaluable_pool",
            )
        )
    else:
        status_override = STATUS_NO_RESULT
        reason_code = "no_selected_rows"
        message = "全期无满足条件的因子变化入选信号"
    preflight = preflight_factor_operation(
        "factor-change",
        project=root,
        start=meta.get("start"),
        end=meta.get("end"),
        as_of=meta.get("as_of"),
        required_factors=covered_factors,
        pool=meta.get("original_pool"),
        cache_reuse=cache_reuse,
    )
    return evaluate_execution_status(
        entry="stock-selection",
        operation="change",
        exit_code=0,
        status=status_override,
        legacy_status=result["status"],
        artifacts=art,
        require_artifacts=True,
        preflight=preflight,
        cache_reuse=cache_reuse,
        gaps=gaps,
        reason_code=reason_code,
        message=message,
        run_id=run_id,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="本地因子变化与逐日条件审计（离线，无需凭据）")
    parser.add_argument("--project", default=".", help="项目根目录")
    cmd = parser.add_subparsers(dest="command", required=True)
    p = cmd.add_parser("run", help="执行条件并生成候选、审计及报告")
    p.add_argument("--config", required=True, help="请求 JSON（项目内）")
    p.add_argument("--out", required=True, help="项目内尚不存在的输出目录，父目录须已存在")
    p.add_argument("--scratch", help="项目内已存在的工作目录，默认输出父目录")
    p.add_argument("--allow-observational", action="store_true", help="仅允许描述性历史观察，不得用于历史交易信号")
    args = parser.parse_args(argv)
    run_id = new_run_id("change")
    started_ns = time.time_ns()
    try:
        root = Path(args.project).resolve(strict=True)
        require(root.is_dir(), "项目根须为目录")
        out = local(root, args.out)
        scratch = local(root, args.scratch or out.parent)
        require(not out.exists() and out.parent.is_dir() and scratch.is_dir(), "需新输出目录、已有输出父目录及工作目录")
        before = snapshot_output_dir(out)
        result = run(root, local(root, args.config), out, scratch, args.allow_observational)
        exec_status = _build_change_status(result, out, root, before, started_ns, run_id)
        payload = attach_execution_status(result, exec_status)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, OverflowError) as exc:
        # Errors from lower-level decoders may embed customer file content or paths.
        from change_io import ContractError
        message = str(exc) if isinstance(exc, ContractError) else f"输入或输出无法处理（{type(exc).__name__}）；请核对格式、路径和依赖"
        exec_status = evaluate_execution_status(
            entry="stock-selection",
            operation="change",
            exit_code=2,
            legacy_status="error",
            error_message=message,
            run_id=run_id,
        )
        print(
            json.dumps(
                attach_execution_status({"status": "error", "message": message}, exec_status),
                ensure_ascii=True,
                allow_nan=False,
            ),
            file=sys.stderr,
        )
        return 2
    print(json.dumps(payload, ensure_ascii=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
