#!/usr/bin/env python3
"""XYQuant 客户版：股票相似度与逐日候选。"""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import time

# Prevent bytecode writes when run from an installed skill directory.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import pandas as pd
from shared.data_preflight import preflight_factor_operation
from shared.execution_status import (
    STATUS_INSUFFICIENT_DATA,
    STATUS_NO_RESULT,
    STATUS_SUCCESS,
    evaluate_execution_status,
    make_gap,
    new_run_id,
    snapshot_output_dir,
    verify_run_artifacts,
)
from shared.factor_lab_data import DataContractError, sha256_file
from shared.security_scope import contains, description, resolve_scope
from similarity_engine import compare_day
from similarity_inputs import (
    SimilarityInputError, build_pool, calendar, checked_path, load_panel, load_prior, parse_rules, read_json, require,
    resolve_target, schema,
)
from similarity_report import AUDIT, CANDIDATES, DATES, DETAIL, cleaned, dump, reports, writer
from shared.candidate_audit import append_stage, factor_labels, pool_kind, scope_view, similarity_rules_view
from shared.candidate_evidence import OBSERVATION
from shared.candidate_rule_evidence import RECEIPT, execution_record

VERSION = "1.0.0"


def audit_stage(metadata, diagnostics):
    rules = metadata["rules"]
    labels = factor_labels([*rules["weights"], *(c["factor"] for c in rules["conditions"])])
    safe_rules = similarity_rules_view(rules, labels)
    days = [{"date": d["date"], "input_pool_n": d["pool_count_before_prior"] + d["pool_scope_excluded"],
             "scoped_pool_n": d["pool_count_before_prior"], "match_pool_n": d["pool_count"],
             "fit_rows_n": d["fit_count"], "distance_eligible_n": d["distance_eligible_n"],
             "shortlisted_n": d["shortlist_count"], "selected_n": d["selected_count"],
             "denominators": [{"factor": labels[f], "fit_n": info["fit_n"]} for f, info in d["features"].items()],
             **{k: d[k] for k in ("condition_input_n", "condition_pass_n", "condition_fail_n", "condition_missing_n",
                                   "condition_outcomes", "no_filter_effect")}} for d in diagnostics]
    return {"skill": "stock-similarity", "security_scope": scope_view(metadata["security_scope"]),
            "pool_kind": pool_kind(metadata["original_pool"]), "rules": safe_rules, "days": days}


def execute(root, config, output, *, allow_observational=False, private_local=False):
    cfg = schema(read_json(checked_path(root, config)),
                 ("mode", "start", "end", "as_of", "target", "pool", "rules", "sources"), ("calendar", "names", "prior_candidates", "security_scope"))
    scope = resolve_scope(cfg)
    dates = calendar(root, cfg)
    target = resolve_target(root, cfg, dates[0])
    require(contains(target, scope), "目标不在指定证券范围内")
    rules = parse_rules(cfg["rules"])
    pool, pool_info = build_pool(root, cfg["pool"], dates, target, private_local)
    prior, prior_info, prior_audit = (load_prior(root, cfg["prior_candidates"], dates, cfg["as_of"], allow_observational,
                                               scope, "security_scope" in cfg) if "prior_candidates" in cfg else (None, None, None))
    require(allow_observational, "未有独立时点证据；仅可显式加 --allow-observational 做观察")
    wanted = set(rules["weights"]) | {c["factor"] for c in rules["conditions"]}
    out = checked_path(root, output, new=True)
    run_id = new_run_id("similarity")
    started_ns = time.time_ns()
    before = snapshot_output_dir(out)
    # Creation reserves a fresh directory so no existing output can be overwritten.
    out.mkdir(mode=0o700)
    try:
        with TemporaryDirectory(prefix="factor-work-", dir=out) as scratch:
            panel, sources, withheld, excluded = load_panel(root, cfg, dates, wanted, allow_observational, Path(scratch), scope)
        input_hashes = {}
        for key, value in [("calendar", cfg.get("calendar")), ("target_names", cfg.get("names")),
                           ("authorization", cfg["pool"]["authorization"]), ("pool", cfg["pool"].get("path"))]:
            if value and value != "panel" and not (pool_info["private"] and key in ("pool", "authorization", "target_names")):
                input_hashes[key] = sha256_file(checked_path(root, value))
        by_date = {d: df.droplevel("date") for d, df in panel.groupby(level="date", sort=False)}
        missing = Counter()
        missing_target = Counter()
        reason_counts = Counter()
        diagnostics = []
        empty = []
        with (out / "candidates.csv").open("x", encoding="utf-8", newline="") as cand, \
             (out / "audit.csv").open("x", encoding="utf-8", newline="") as audit, \
             (out / "features.csv").open("x", encoding="utf-8", newline="") as feature, \
             (out / "dates.csv").open("x", encoding="utf-8", newline="") as axis:
            cand_out, audit_out, feature_out, dates_out = (writer(s, f) for s, f in [(cand, CANDIDATES), (audit, AUDIT),
                                                                                 (feature, DETAIL), (axis, DATES)])
            for day in dates:
                frame = by_date.get(day, pd.DataFrame(columns=sorted(wanted), dtype=float)).astype(float)
                codes, status, source_day = pool(day, frame.index)
                original_codes = len(codes)
                codes = {c for c in codes if contains(c, scope)}
                pool_before_prior = len(codes)
                if status == "ok" and prior is not None:
                    codes &= prior.get(day, set())
                    if not codes:
                        status = "no_prior_candidates"
                if status == "ok" and frame.empty:
                    status = "missing_factor_day"
                rows, detail, daily = compare_day(day, frame, target, codes, rules, status)
                daily.update(pool_source_date=source_day, withheld_factor_rows=withheld.get(day, 0),
                             pool_count_before_prior=pool_before_prior, pool_scope_excluded=original_codes - pool_before_prior)
                dates_out.writerow(daily)
                diagnostics.append(daily)
                missing.update(daily["missing"])
                missing_target.update(daily["target_missing"])
                reason_counts.update(daily["reasons"])
                if not daily["selected_count"]:
                    empty.append(day)
                for key, row in sorted(rows.items(), key=lambda item: (-item[1]["selected"], item[1]["rank"] or 10**9, item[0])):
                    if pool_info["private"] and not row["selected"]:
                        continue
                    row_out = cleaned(row)
                    cand_out.writerow(row_out)
                    audit_out.writerow(row_out)
                    for part in detail.get(key, {}).values():
                        feature_out.writerow(cleaned(part))
        metadata = {
            "schema": "xyquant-candidates-v1", "schema_version": 1, "skill": "stock-similarity", "source": "stock-similarity", "version": VERSION,
            "mode": cfg["mode"], "date_range": {"start": cfg["start"], "end": cfg["end"]}, "as_of": cfg["as_of"],
            "start": cfg["start"], "end": cfg["end"], "point_in_time": False,
            "data_status": "historical_observation_only",
            "date_axis": dates, "target_code": None if pool_info["private"] else target, "original_pool": pool_info, "rules": rules,
            "feature_order": list(rules["weights"]), "prior_candidates": prior_info,
            "security_scope": description(scope, "security_scope" in cfg, {"factor_rows": excluded,
                                          "pool_keys": sum(d["pool_scope_excluded"] for d in diagnostics)}),
            "selected_count": reason_counts.get("selected", 0),
            "availability": dict(OBSERVATION),
            "visibility": "private-local" if pool_info["private"] else "authorized-use-only",
            "missing_statistics": {"no_selection_dates": empty, "per_factor_candidate_nulls": dict(missing),
                                   "per_factor_target_null_days": dict(missing_target), "withheld_factor_rows": sum(withheld.values()),
                                   "filter_reason_counts": dict(reason_counts)},
            "input_provenance": {"factor_sources": sources, "auxiliary_sha256": input_hashes},
        }
        metadata["result_status"] = "available" if metadata["selected_count"] else "no_results"
        metadata["no_result_reason"] = (None if metadata["selected_count"] else "no_selected_signals"
                                         if any(row["distance_eligible_n"] for row in diagnostics) else "no_evaluable_pool")
        metadata["missing"] = metadata["missing_statistics"]
        metadata["candidate_audit"] = append_stage(prior_audit, audit_stage(metadata, diagnostics), dates)
        dump(out / "diagnostics.json", {"dates": diagnostics})
        dump(out / RECEIPT, execution_record(metadata))
        reports(out, metadata)
        metadata["files"] = {p.name: {"sha256": sha256_file(p)} for p in sorted(out.iterdir())}
        art = verify_run_artifacts(
            out,
            required_files=("candidates.csv", "audit.csv", "features.csv", "dates.csv", "diagnostics.json", "report.html"),
            before_snapshot=before,
            started_at_ns=started_ns,
            project_root=root,
        )
        cache_hits = [
            {
                "cache_kind": "factor_export",
                "resource": f"similarity_source:{idx + 1}",
                "fingerprint": src.get("sha256"),
                "data_version": src.get("version"),
                "scope_verified": True,
                "reused": True,
            }
            for idx, src in enumerate(sources)
        ]
        cache_reuse = {
            "schema_version": "xyquant-rc15-cache-v1",
            "decision": "hit" if cache_hits else "bypassed",
            "status": "hit" if cache_hits else "bypassed",
            "reused": bool(cache_hits),
            "hit": bool(cache_hits),
            "verified_sha256": all(bool(h.get("fingerprint")) for h in cache_hits) if cache_hits else False,
            "content_verified": bool(cache_hits),
            "fast_scan_only": False,
            "covered_factors": sorted(wanted),
            "covered_start": cfg["start"],
            "covered_end": cfg["end"],
            "hits": cache_hits,
            "misses": [],
            "warnings": [],
        }
        pf = preflight_factor_operation(
            "stock-similarity",
            project=root,
            start=cfg["start"],
            end=cfg["end"],
            as_of=cfg["as_of"],
            required_factors=sorted(wanted),
            cache_reuse=cache_reuse,
        )
        gaps = []
        reason_code = None
        message = None
        if metadata["selected_count"] > 0:
            status_override = STATUS_SUCCESS
        elif metadata["no_result_reason"] == "no_evaluable_pool":
            status_override = STATUS_INSUFFICIENT_DATA
            reason_code = "no_evaluable_pool"
            message = "参考池或目标因子不足，无可评估相似股样本"
            gaps.append(
                make_gap(
                    kind="insufficient_sample",
                    resource="stock-similarity:reference_pool",
                    message=message,
                    gap_id="similarity:no_evaluable_pool",
                )
            )
        else:
            status_override = STATUS_NO_RESULT
            reason_code = "no_selected_signals"
            message = "相似股条件与距离筛选后零入选"
        exec_status = evaluate_execution_status(
            entry="stock-research",
            operation="daily" if cfg["mode"] == "snapshot" else "history",
            exit_code=0,
            status=status_override,
            legacy_status=metadata["result_status"],
            artifacts=art,
            require_artifacts=True,
            preflight=pf,
            cache_reuse=cache_reuse,
            gaps=gaps,
            reason_code=reason_code,
            message=message,
            run_id=run_id,
        )
        metadata["execution_status"] = exec_status.to_dict()
        dump(out / "metadata.json", metadata)  # Completion marker, written last; no self hash.
        return metadata
    except BaseException:
        shutil.rmtree(out)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default=".", help="受信任的本地项目根")
    parser.add_argument("--config", required=True, help="项目内配置 JSON 相对路径")
    parser.add_argument("--output", required=True, help="项目内新的结果目录，父目录需存在")
    parser.add_argument("--allow-observational", action="store_true", help="仅作描述性观察日重建，不用于历史信号")
    parser.add_argument("--private-local", action="store_true", help="私有自选本地运行；输出不得上传、外发")
    args = parser.parse_args(argv)
    try:
        root = Path(args.project).resolve(strict=True)
        require(root.is_dir(), "项目根必须是目录")
        md = execute(root, args.config, args.output, allow_observational=args.allow_observational, private_local=args.private_local)
    except DataContractError:
        parser.exit(2, "相似度运行失败：共享因子或 MCP 快照无法验证；请检查格式、版本、SHA256、覆盖与重复键。\n")
    except SimilarityInputError as exc:
        parser.exit(2, f"相似度运行失败：{exc}\n")
    except (OSError, TypeError, KeyError, ValueError, ArithmeticError, RuntimeError, AttributeError):
        # Do not echo traceback, raw configuration values, private pool items or filesystem paths.
        parser.exit(2, "相似度运行失败：请检查本地配置结构、输入文件与输出目录。\n")
    print(f'已生成 {len(md["date_axis"])} 个观察日的股票相似度文件。')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
