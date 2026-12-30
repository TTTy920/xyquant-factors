"""Run dynamic and static filters before choosing the weighted Top N."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import time

sys.dont_write_bytecode = True
_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from entry import SKILLS, checked_path, read_object

for name in ("factor-screening", "factor-change"):
    sys.path.insert(0, str(checked_path(SKILLS / name / "scripts", root=SKILLS)))

from change_engine import analyze, scope
from change_io import config, load_calendar, load_filter, load_panel, load_reference, local, require
from screen_engine import calculate, fields, validate
from shared.candidate_evidence import COMBINED_RANKING_SCHEMA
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
from shared.security_scope import contains, filter_frame, resolve_scope


MASK_ID = "__xyquant_dynamic_pass"


def combined_rule(scoring, definitions):
    fields(scoring, ("score", "top"), ("conditions", "minimum"))
    rule = {**scoring, "date": "2000-01-01", "pool": {"type": "authorized"}}
    specs, factors = validate(rule)
    require(MASK_ID not in definitions and set(factors) <= definitions.keys(),
            "静态条件和启用打分项必须来自同一已声明面板")
    for spec in specs:
        expected = {"higher": "descending", "lower": "ascending"}[definitions[spec.name]["direction"]]
        require(spec.direction == expected, "打分与动态请求的因子方向冲突")
    for condition in rule.get("conditions", []):
        if condition["kind"] == "raw":
            require(condition["unit"] == definitions[condition["id"]]["unit"], "静态阈值单位与因子定义冲突")
    mask = {"id": MASK_ID, "kind": "raw", "op": "=", "value": "1", "unit": "flag"}
    combined = [*rule.get("conditions", []), mask]
    require(len(combined) <= 30, "组合最多支持 29 条静态条件")
    return {**rule, "conditions": combined}, factors


def run(root, change_request, scoring, out, scratch):
    obj = config(change_request)
    require(obj["as_of"] <= datetime.now(timezone(timedelta(hours=8))).date().isoformat(), "as_of 不得晚于今天")
    rule, factors = combined_rule(scoring, obj["factors"])
    security = resolve_scope(obj)
    axis, calendar = load_calendar(root, obj["calendar"])
    dates, read_axis, grids = scope(obj, axis, calendar["coverage_end"])
    upstream, upstream_meta = (None, None)
    if "filter" in obj:
        upstream, upstream_meta = load_filter(root, obj["filter"], dates, obj["as_of"], security, "security_scope" in obj)
    pool, pool_meta = load_reference(root, obj["pool"], read_axis, "pool")
    if pool is not None:
        pool = {d: {c for c in codes if contains(c, security)} for d, codes in pool.items()}
    industry = load_reference(root, obj["industry"], read_axis, "industry")[0] if "industry" in obj else {}
    industry = {d: {c: label for c, label in labels.items() if contains(c, security)} for d, labels in industry.items()}
    private = (pool_meta["visibility"] != "public"
               or (upstream_meta is not None and upstream_meta["visibility"] == "private-local"))
    with tempfile.TemporaryDirectory(dir=scratch, prefix="selection-work-") as work:
        panel, sources = load_panel(root, obj["factor_sources"], obj["factors"], read_axis, Path(work))
        panel, excluded = filter_frame(panel, security)
        for fid in obj["factors"]:
            versions = {(s["source"], s["version"]) for s in sources if fid in s["factors"]}
            require(len(versions) <= 1, "同一因子存在来源或版本冲突")
        by_date = panel.dropna(subset=["value"]).groupby("date")
        require(not out.exists(), "输出目录已存在")
        with tempfile.TemporaryDirectory(dir=out.parent, prefix="selection-output-") as staging:
            bundle = Path(staging) / "result"
            bundle.mkdir(mode=0o700)
            daily = []
            with (bundle / "ranking.jsonl").open("x", encoding="utf-8") as stream:
                for cand, _, _, pools, audit in analyze(obj, panel, dates, read_axis, grids, pool, industry or None, upstream):
                    day = audit["date"]
                    same_day = by_date.get_group(day) if day in by_date.indices else panel.iloc[:0]
                    universe = pool[day] if pool is not None else set(same_day.stock_code)
                    panels = {f: {} for f in factors}
                    for code, factor, value in same_day[["stock_code", "factor", "value"]].itertuples(index=False, name=None):
                        if factor in panels and code in universe:
                            panels[factor][code] = float(value)
                    panels[MASK_ID] = {r.stock_code: int(r.selected) for r in cand.itertuples(index=False)
                                       if r.reason != "unknown_condition"}
                    result = calculate({**rule, "date": day}, panels, universe, industry.get(day, {}))
                    result["dynamic_filter"] = result["conditions"].pop()
                    del result["dynamic_filter"]["condition"]
                    for row in (*result["candidates"], *result["boundary"]):
                        row["conditions"].pop()
                    daily.append({**audit, "rank_eligible_n": result["eligible"],
                                  "rank_selected_n": len(result["candidates"]),
                                  "rank_boundary_n": len(result["boundary"]), "rank_status": result["status"]})
                    denoms = pools[["factor", "window", "periods", "previous_date", "current_pool_n",
                                    "previous_pool_n", "fixed_pool_n"]]
                    record = {"date": day, "result": result, "change_denominators": json.loads(denoms.to_json(orient="records"))}
                    stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
            summary = {"status": "success" if any(d["rank_selected_n"] for d in daily) else "no_selected_rows",
                       "as_of": obj["as_of"], "date_axis": dates, "point_in_time": False,
                       "data_status": "historical_observation_only",
                       "visibility": "private-local" if private else "authorized-use-only",
                       "observations": len(dates), "selected": sum(d["rank_selected_n"] for d in daily)}
            detail = {"schema": COMBINED_RANKING_SCHEMA, **summary, "daily": daily, "factor_sources": sources,
                      "security_scope": security, "scope_excluded_rows": excluded, "pool": pool_meta,
                      "dynamic_rules": obj["rules"], "scoring": scoring}
            (bundle / "metadata.json").write_text(json.dumps(detail, ensure_ascii=False, allow_nan=False, indent=2),
                                                  encoding="utf-8")
            require(not out.exists(), "输出目录已存在")
            bundle.rename(out)
    return {**summary, "output": None if private else str(out)}


def _build_combine_status(result, out, root, before, started_ns, run_id):
    meta = read_object(out / "metadata.json")
    daily = meta.get("daily") or []
    sources = meta.get("factor_sources") or []
    art = verify_run_artifacts(
        out,
        required_files=("metadata.json", "ranking.jsonl"),
        before_snapshot=before,
        started_at_ns=started_ns,
        project_root=root,
    )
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
    axis = result.get("date_axis") or []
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
        "covered_start": axis[0] if axis else None,
        "covered_end": axis[-1] if axis else None,
        "hits": hits,
        "misses": [],
        "warnings": [],
    }
    gaps = []
    status_override = None
    reason_code = None
    message = None
    if result["status"] == "no_selected_rows":
        if not any(d.get("evaluated_n") for d in daily):
            status_override = STATUS_INSUFFICIENT_DATA
            reason_code = "no_evaluable_pool"
            message = "全期无可评估股票池，未生成候选排名"
            gaps.append(
                make_gap(
                    kind="insufficient_sample",
                    resource="stock-selection:combine",
                    message=message,
                    gap_id="combine:no_evaluable_pool",
                )
            )
        elif all(d.get("rank_status") == "no_result" and d.get("rank_eligible_n", 0) == 0 for d in daily):
            status_override = STATUS_NO_RESULT
            reason_code = "no_selected_rows"
            message = "动态与静态条件筛选后零入选"
        else:
            status_override = STATUS_NO_RESULT
            reason_code = "no_selected_rows"
            message = "组合筛选与打分后零入选"
    else:
        status_override = STATUS_SUCCESS

    preflight = preflight_factor_operation(
        "stock-selection",
        project=root,
        start=axis[0] if axis else result.get("as_of"),
        end=axis[-1] if axis else result.get("as_of"),
        as_of=result.get("as_of"),
        required_factors=covered_factors,
        pool=meta.get("pool"),
        cache_reuse=cache_reuse,
    )
    return evaluate_execution_status(
        entry="stock-selection",
        operation="combine",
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
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--project", default=".")
    parser.add_argument("--config", required=True, help="原 factor-change 请求 JSON")
    parser.add_argument("--scoring", required=True, help="score/top/conditions/minimum JSON")
    parser.add_argument("--out", required=True)
    parser.add_argument("--scratch")
    parser.add_argument("--allow-observational", action="store_true")
    args = parser.parse_args(argv)
    run_id = new_run_id("combine")
    started_ns = time.time_ns()
    try:
        require(args.allow_observational, "历史观察须在本次明确传 --allow-observational")
        root = checked_path(args.project)
        out = local(root, args.out)
        scratch = checked_path(root / args.scratch, root=root) if args.scratch else out.parent
        scratch = local(root, scratch)
        require(root.is_dir() and not out.exists() and out.parent.is_dir() and scratch.is_dir(),
                "需要已存在的项目、工作目录和新输出目录")
        before = snapshot_output_dir(out)
        result = run(root, read_object(local(root, args.config)), read_object(local(root, args.scoring)), out, scratch)
        exec_status = _build_combine_status(result, out, root, before, started_ns, run_id)
        payload = attach_execution_status(result, exec_status)
    except (KeyError, OSError, TypeError, ValueError, RuntimeError, OverflowError) as exc:
        from change_io import ContractError
        from synthesis_core import SynthesisError
        message = str(exc) if isinstance(exc, (ContractError, SynthesisError)) else "组合输入或输出无法处理，请核对路径、依赖及格式"
        exec_status = evaluate_execution_status(
            entry="stock-selection",
            operation="combine",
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
