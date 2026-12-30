"""XYQuant stock-research: unified profile, holding diagnosis, and full stock research CLI."""

import argparse
import json
from pathlib import Path
import sys
import time

_SCRIPTS = str(Path(__file__).resolve().parent)
_PLUGIN_ROOT = str(Path(__file__).resolve().parents[3])
for _p in (_PLUGIN_ROOT, _SCRIPTS):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import diagnosis as dx
import mcp_transfer as diag_transfer
from shared.cache_reuse import build_general_cache_request, plan_cache_reuse
from shared.data_preflight import preflight_factor_operation
from shared.execution_status import (
    STATUS_INSUFFICIENT_DATA,
    STATUS_NO_RESULT,
    STATUS_PARTIAL_SUCCESS,
    STATUS_SUCCESS,
    adapt_diagnosis_result,
    attach_execution_status,
    classify_error,
    evaluate_execution_status,
    make_gap,
    new_run_id,
    verify_run_artifacts,
)
from news_context import read_payload as read_diagnosis_stdin
from research_engine import (
    ANALYSIS_MODES,
    AmbiguousTargetError,
    ResearchError,
    disambiguate_target,
    evaluate_research,
    is_a_share,
    iso_date,
    normalize_code,
    normalize_securities,
    require,
    resolve_research_day,
    validate_catalog,
    validate_request,
    verify_and_freeze_screening,
)
from research_io import (
    INPUTS,
    MAX_JOB_BYTES,
    SCREEN_RESULTS,
    download,
    ensure_project_root,
    load_factor_panels,
    load_industry_labels,
    plan_requests,
    read_managed_json,
    receive_job,
    save_export_job,
    shanghai_today,
)
from research_report import publish_bundle


def _merge_securities(context_securities, discovered):
    merged = list(context_securities or [])
    existing_codes = {item.get("code") for item in merged if isinstance(item, dict)}
    for item in discovered:
        if item["code"] not in existing_codes:
            merged.append(item)
            existing_codes.add(item["code"])
    return merged


def _load_diagnosis_context(project, args, base_context):
    merged = {}
    if isinstance(base_context, dict):
        if "news" in base_context:
            merged["news"] = base_context["news"]
        if "holdings_catalog" in base_context:
            merged["holdings_catalog"] = base_context["holdings_catalog"]
    if getattr(args, "diagnosis_context", None) is not None:
        diag_ctx = read_managed_json(project, args.diagnosis_context, INPUTS)
        require(isinstance(diag_ctx, dict), "diagnosis-context 须为 JSON 对象")
        merged.update(diag_ctx)
    if getattr(args, "context_stdin", False):
        try:
            stdin_body = read_diagnosis_stdin(sys.stdin.buffer)
            merged.update(stdin_body)
        except ValueError:
            merged["news"] = {}
    return merged


def _run_diagnosis_from_args(project, target_code, as_of, factor_day, panels, non_a_counts, args, diag_ctx,
                             *, holdings_requested=True, issue_codes=None):
    strategies = tuple(dict.fromkeys(getattr(args, "strategy", None) or dx.STRATEGIES))
    attribution_args = (getattr(args, "attribution_version", None), getattr(args, "manifest_sha256", None))
    factor_args = (
        getattr(args, "factor_job", None),
        getattr(args, "factor_sha256", None),
        getattr(args, "factor_date", None),
    )
    if any(factor_args):
        require(all(factor_args), "因子任务需同时提供 --factor-job、--factor-sha256 和 --factor-date")
        from sources import CACHE_ERRORS, MissingCacheData, factor_archive

        f_day = dx.iso_date(factor_args[2])
        require(f_day <= as_of, "因子截面不能晚于查询日期")
        require(
            not any(attribution_args) or all(attribution_args),
            "归因需同时提供 --attribution-version 和 --manifest-sha256",
        )
        errors, ranks = {}, {}
        try:
            ranks = dx.factor_ranks(factor_archive(project, *factor_args), target_code, f_day)
        except dx.DataError as exc:
            errors["factors"] = str(exc)
            if issue_codes is not None:
                issue_codes["factors"] = "missing_export" if isinstance(exc, MissingCacheData) else "invalid_input"
        except CACHE_ERRORS as exc:
            errors["factors"] = "因子导出缓存或校验不可用"
            if issue_codes is not None:
                missing = isinstance(exc, download.DownloadError) and exc.code == "not_found"
                issue_codes["factors"] = "missing_export" if missing else "invalid_input"
        holdings = dx.evaluate_holdings(
            project, *attribution_args, strategies, diag_ctx.get("holdings_catalog"), target_code, as_of, errors,
            issue_codes=issue_codes, requested=holdings_requested,
        )
        res = dx.report(target_code, as_of, f_day if ranks else None, ranks, holdings, errors, diag_ctx.get("news"),
                        holdings_requested=holdings_requested)
        res["boundary_note"] = dx.DIAGNOSIS_BOUNDARY_NOTE
        return res

    return dx.evaluate_diagnosis_from_panels(
        target_code,
        as_of,
        factor_day,
        panels,
        non_a_counts,
        project=project,
        attribution_version=attribution_args[0],
        manifest_sha256=attribution_args[1],
        strategies=strategies,
        holdings_catalog=diag_ctx.get("holdings_catalog"),
        news=diag_ctx.get("news"),
        holdings_requested=holdings_requested,
        issue_codes=issue_codes,
    )


def _full_outcome(result, holdings_requested, issue_codes):
    diagnosis = result["diagnosis"]
    errors = diagnosis["errors"]
    issues = []

    def add_issue(item, code, message, kind):
        status, reason = classify_error(code=code)
        gap = make_gap(kind=kind, resource=f"stock-research:full:{item}", message=message,
                       gap_id=f"research:{item}:{reason}")
        issues.append((status, reason, gap))

    if "factors" in errors:
        code = issue_codes.get("factors", "missing_export")
        add_issue("factors", code, errors["factors"], "missing_export" if code == "missing_export" else "other")
    elif diagnosis["holding_decision"]["status"] == "insufficient_data":
        reason = diagnosis["holding_decision"]["reason"]
        message = {
            "no_common_factor_date": "没有可用的四因子同日截面",
            "stale_factor_date": "四因子截面超过持有判断的新鲜度阈值",
            "too_few_rankable_factors": "可分档因子不足，无法完成四因子持有判断",
        }[reason]
        add_issue("factors", "insufficient_data", message, "insufficient_sample")

    warnings = []
    if not holdings_requested:
        warnings.append("未请求策略持仓核验，已省略该按需项。")
    elif "holdings" in errors:
        code = issue_codes["holdings"]
        add_issue("holdings", code, errors["holdings"], "missing_manifest" if code == "missing_manifest" else "other")
    else:
        for strategy, row in diagnosis["holdings"].items():
            if row["status"] != "compared" or row["skipped_snapshot_dates"]:
                code = issue_codes.get(strategy, "holdings_gap")
                message = errors.get(strategy, "缺少可完整比较的两期持仓快照，或最近快照未通过校验")
                add_issue(f"holdings:{strategy}", code, f"{strategy}：{message}", "holdings_gap")

    profile_status = result["status"]
    if profile_status != "success":
        add_issue("profile", "insufficient_data", "画像所需的因子、排名、行业或融资数据不完整", "insufficient_sample")
    gaps = [gap for _, _, gap in issues]
    if not gaps:
        return STATUS_SUCCESS, None, None, gaps, warnings

    primary = next((issue for issue in issues if issue[0] != STATUS_INSUFFICIENT_DATA), issues[0])
    status, reason, gap = primary
    # A written bundle can contain only unfilled sections. Count the business observations.
    if profile_status != STATUS_NO_RESULT or diagnosis["status"] != STATUS_NO_RESULT:
        status = STATUS_PARTIAL_SUCCESS
    return status, reason, gap["message"], gaps, warnings


def _receive_export_job(project, job_id, raw):
    try:
        return save_export_job(project, job_id, raw)
    except download.DownloadError as exc:
        return {
            "status": "error",
            "code": exc.code,
            "message": str(exc) + " 请检查授权与导出限额，禁止自动改为上传私有名单。",
        }
    except ResearchError as exc:
        return {"status": "error", "message": str(exc)}


def execute(args):
    project = ensure_project_root(args.project)
    if args.action in ("save", "receive"):
        download.check_id(args.job)
        kind = getattr(args, "kind", "factors")
        if kind == "holdings":
            if args.action == "save":
                return diag_transfer.transfer("holdings", project, args.job, sys.stdin.buffer.read(MAX_JOB_BYTES + 1))
            return diag_transfer.receive(project, "holdings", args.job, args.wait_seconds)
        if args.action == "save":
            return save_export_job(project, args.job, sys.stdin.buffer.read(MAX_JOB_BYTES + 1))
        return receive_job(args.job, args.wait_seconds, lambda raw: _receive_export_job(project, args.job, raw))

    today = shanghai_today()
    as_of = iso_date(args.as_of) if args.as_of else today
    require(as_of <= today, "运行基准日 --as-of 不能晚于上海时间的今天")

    has_screen_meta = args.screen_metadata is not None
    has_screen_sha = args.screen_sha256 is not None
    require(has_screen_meta == has_screen_sha, "追溯选股榜需同时提供 --screen-metadata 和 --screen-sha256")

    raw_request = read_managed_json(project, args.request, INPUTS)
    request = validate_request(raw_request, has_screen_trace=has_screen_meta, mode_override=args.mode)
    analysis_mode = request["analysis_mode"]
    context = read_managed_json(project, args.context, INPUTS) if args.context else {}
    require(isinstance(context, dict), "context.json 须为 JSON 对象")
    snapshots = read_managed_json(project, args.snapshots, INPUTS, limit_mib=64) if args.snapshots else None

    # Resolve target & screening trace early
    discovered_sec = []
    if snapshots and isinstance(snapshots, dict):
        for ds_key in ("constituents", "industry"):
            pages = snapshots.get(ds_key)
            if isinstance(pages, list):
                for page in pages:
                    if isinstance(page, dict) and isinstance(page.get("rows"), list):
                        for row in page["rows"]:
                            if isinstance(row, dict):
                                code = normalize_code(row.get("wind_code") or row.get("stock_code") or row.get("code"))
                                name = row.get("sec_name") or row.get("stock_name") or row.get("name")
                                if is_a_share(code) and isinstance(name, str) and name.strip():
                                    discovered_sec.append({"code": code, "name": " ".join(name.strip().split())})

    securities = normalize_securities(_merge_securities(context.get("securities"), discovered_sec))
    disambiguation = disambiguate_target(request["target"], securities)
    target_code = disambiguation["code"]

    screen_trace = None
    if has_screen_meta:
        frozen_screen = read_managed_json(project, args.screen_metadata, SCREEN_RESULTS, limit_mib=256)
        screen_trace = verify_and_freeze_screening(frozen_screen, args.screen_sha256, target_code, as_of)

    factor_ids = [item["id"] for item in request["factors"]]
    if analysis_mode == "diagnosis" and request["date"] is None:
        research_day, date_mode = as_of, "as_of_default"
    else:
        research_day, date_mode = resolve_research_day(
            request["date"], context, as_of, factor_ids, screen_trace=screen_trace
        )

    catalog = {}
    if analysis_mode in ("profile", "full"):
        catalog = validate_catalog(context.get("catalog"), request["factors"], research_day)
    elif context.get("catalog"):
        catalog = validate_catalog(context.get("catalog"), request["factors"], research_day)

    if args.action == "plan":
        requests_plan = plan_requests(
            factor_ids,
            target_code,
            research_day,
            analysis_mode=analysis_mode,
            strategies=getattr(args, "strategy", None),
        )
        return {
            "status": "planned",
            "mode": request["mode"],
            "analysis_mode": analysis_mode,
            "date": str(research_day),
            "date_mode": date_mode,
            "as_of": str(as_of),
            "lag_days": (as_of - research_day).days,
            "target": {"code": target_code, "name": disambiguation["name"]},
            "disambiguation": disambiguation,
            "screening_trace_verified": screen_trace is not None,
            "screen_day": screen_trace["screen_day"] if screen_trace else None,
            "catalog_verified_factors": len(catalog),
            "unconfirmed_unit_factors": [fid for fid, m in catalog.items() if not m["unit_confirmed"]],
            "requests": requests_plan,
            "privacy_notice": "默认不上传私有名单；因子截面与行业快照均须使用无代码筛选（codes=[]）的同日授权全截面。",
        }

    # Lightweight diagnosis-only mode (no industry snapshot, no financing, no disk clutter)
    if analysis_mode == "diagnosis":
        diag_ctx = _load_diagnosis_context(project, args, context)
        jobs_list = read_managed_json(project, args.jobs, INPUTS) if args.jobs else None
        panels, _, non_a_counts = load_factor_panels(
            project, jobs_list, list(dx.FACTORS.keys()), research_day, allow_partial=True
        )
        diag_res = _run_diagnosis_from_args(
            project, target_code, as_of, research_day if panels else None, panels, non_a_counts, args, diag_ctx
        )
        return {"analysis_mode": "diagnosis", **diag_res}

    # profile or full action
    industry_labels, industry_meta, snap_sec = load_industry_labels(
        project, request["industry"], context, snapshots, research_day
    )
    context_merged = dict(context)
    if snap_sec or discovered_sec:
        context_merged["securities"] = _merge_securities(context.get("securities"), snap_sec or discovered_sec)

    jobs_list = read_managed_json(project, args.jobs, INPUTS) if args.jobs else None
    load_ids = list(dict.fromkeys([*factor_ids, *dx.FACTORS.keys()])) if analysis_mode == "full" else factor_ids
    panels, factor_pins, non_a_counts = load_factor_panels(
        project, jobs_list, load_ids, research_day, allow_partial=True
    )
    financing_payload = (
        read_managed_json(project, args.financing, INPUTS)
        if args.financing
        else context.get("financing")
    )

    diagnosis_result = None
    issue_codes = {}
    if analysis_mode == "full":
        diag_ctx = _load_diagnosis_context(project, args, context)
        holdings_requested = (
            args.attribution_version is not None or args.manifest_sha256 is not None
            or bool(args.strategy) or "holdings_catalog" in diag_ctx
        )
        diagnosis_result = _run_diagnosis_from_args(
            project, target_code, as_of, research_day, panels, non_a_counts, args, diag_ctx,
            holdings_requested=holdings_requested, issue_codes=issue_codes,
        )

    result = evaluate_research(
        request,
        context_merged,
        panels,
        non_a_counts,
        industry_labels,
        industry_meta,
        financing_payload,
        as_of,
        screen_trace=screen_trace,
        diagnosis_result=diagnosis_result,
    )
    full_outcome = None
    if diagnosis_result is not None:
        full_outcome = _full_outcome(result, holdings_requested, issue_codes)
        result["status"] = full_outcome[0] if full_outcome[0] in {STATUS_SUCCESS, STATUS_PARTIAL_SUCCESS} else STATUS_NO_RESULT
    result["factor_pins"] = factor_pins
    out_dir, meta, summary_text = publish_bundle(project, result)
    response = {
        "status": meta["status"],
        "mode": meta["mode"],
        "analysis_mode": meta["analysis_mode"],
        "target": meta["target"],
        "research_day": meta["research_day"],
        "as_of": meta["as_of"],
        "lag_days": meta["lag_days"],
        "summary": summary_text,
        "output": str(out_dir),
        "files": [
            "report.md",
            "report.html",
            "research.xlsx",
            "factors.csv",
            "risks.csv",
            "metadata.json",
        ],
        "alerts": meta["alerts"],
        "risk_counts": meta["risk_counts"],
        "coverage_summary": meta["coverage_summary"],
        "sha256": meta["sha256"],
    }
    if diagnosis_result is not None:
        response["_full_outcome"] = full_outcome
        response["holding_decision"] = diagnosis_result["holding_decision"]
        response["holdings_summary"] = diagnosis_result["holdings_summary"]
        response["news_status"] = diagnosis_result["news"]["status"]
    return response


def main(argv=None):
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "diagnosis":
        # Direct 1-to-1 CLI compatibility for lightweight holding diagnosis.
        sys.modules["diagnosis"] = dx
        return dx.main(raw_argv[1:])

    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("diagnosis", help="独立轻量持仓诊断（四因子 30%% 分档 + 预置策略两期持仓 + 公告新闻核验）")
    for action in ("plan", "save", "receive", "run"):
        p = sub.add_parser(action)
        p.add_argument("--project", required=True, type=Path, help="已存在客户项目的绝对路径")
        if action in ("save", "receive"):
            p.add_argument("--job", required=True, help="32 位小写十六进制 MCP 导出任务 ID")
            p.add_argument("--kind", default="factors", choices=("factors", "holdings"), help="传输数据类型（默认 factors）")
            if action == "receive":
                p.add_argument(
                    "--wait-seconds", type=int, default=120, choices=range(15, 241), metavar="15..240"
                )
        else:
            p.add_argument("--request", required=True, type=Path, help="inputs/stock-research 下的研究请求 JSON")
            p.add_argument("--context", type=Path, help="含目录核对与消歧信息的上下文 JSON（profile/full 必需）")
            p.add_argument("--mode", choices=ANALYSIS_MODES, help="显式指定分析模式：profile、diagnosis 或 full")
            p.add_argument("--snapshots", type=Path, help="query_index_allocation_data 申万一级行业分页 JSON")
            p.add_argument("--screen-metadata", type=Path, help="上游 factor-screening 的 metadata.json（追溯模式）")
            p.add_argument("--screen-sha256", help="上游 factor-screening 的规范化 SHA-256 摘要")
            p.add_argument("--as-of", help="可选运行基准日 YYYY-MM-DD（默认上海时间今天）")
            p.add_argument("--strategy", choices=dx.STRATEGIES, action="append", help="可重复；diagnosis/full 预置策略")
            if action == "run":
                p.add_argument("--jobs", type=Path, help="已校验同日因子任务数组 JSON")
                p.add_argument("--financing", type=Path, help="query_market_observation(stock_financing) 响应 JSON")
                p.add_argument("--factor-job", help="可选：已校验四因子诊断任务 ID")
                p.add_argument("--factor-sha256", help="可选：已校验四因子诊断包 SHA-256")
                p.add_argument("--factor-date", help="可选：已校验四因子诊断截面日期 YYYY-MM-DD")
                p.add_argument("--attribution-version", help="可选：已校验原版归因持仓版本")
                p.add_argument("--manifest-sha256", help="可选：已校验原版归因清单 SHA-256")
                p.add_argument("--diagnosis-context", type=Path, help="可选：inputs/stock-research 下的持仓目录与新闻 JSON")
                p.add_argument("--context-stdin", action="store_true", help="可选：从 stdin 读取持仓目录与新闻 UTF-8 JSON")
    parsed = parser.parse_args(raw_argv)
    run_id = new_run_id("research")
    started_ns = time.time_ns()
    try:
        output = execute(parsed)
    except AmbiguousTargetError as exc:
        output = {"status": "ambiguous", "message": str(exc), "candidates": exc.candidates}
    except (ResearchError, dx.DataError) as exc:
        output = {"status": "error", "message": str(exc)}
    except download.DownloadError as exc:
        output = {
            "status": "error",
            "code": exc.code,
            "message": str(exc) + " 请检查授权与导出限额，禁止自动改为上传私有名单。",
        }
    except Exception:
        output = {
            "status": "error",
            "message": "输入文件、路径、数据格式或本地缓存不可用，请核对项目目录与校验输入。",
        }
    exit_code = 0 if output["status"] in ("success", "partial_success", "ready", "planned") else 2
    full_outcome = output.pop("_full_outcome", None)
    action = getattr(parsed, "action", "run")
    if output.get("analysis_mode") == "diagnosis" and "holding_decision" in output and "ranks" in output:
        exec_status = adapt_diagnosis_result(output, exit_code=exit_code, run_id=run_id)
    else:
        art = None
        require_artifacts = False
        cache_reuse = None
        preflight_obj = None
        gaps, warnings = [], []
        status_override = None
        reason_code = None
        message = None
        if action == "plan" and output["status"] == "planned":
            day_str = output.get("date")
            factor_ids = [
                fid
                for chunk in ((output.get("requests") or {}).get("factor_exports") or ())
                for fid in (chunk.get("factors") or ())
            ]
            if day_str and factor_ids and parsed.project.is_dir():
                try:
                    req = build_general_cache_request(
                        parsed.project,
                        factors=factor_ids,
                        start=day_str,
                        end=day_str,
                        as_of_date=output.get("as_of") or day_str,
                    )
                    fast_plan = plan_cache_reuse(req, verify_sha256=False)
                    cache_reuse = fast_plan.to_execution_status_summary()
                    cache_reuse["reused"] = False
                    cache_reuse["fast_scan_only"] = True
                    cache_reuse["content_verified"] = False
                except Exception:
                    pass
            status_override = STATUS_SUCCESS
        elif action == "run" and output.get("output") and (
            full_outcome is not None or output["status"] in ("success", "partial_success")
        ):
            out_dir = Path(output["output"])
            art = verify_run_artifacts(
                out_dir,
                required_files=tuple(output.get("files") or ("metadata.json", "report.md", "report.html")),
                started_at_ns=started_ns,
                project_root=parsed.project,
            )
            require_artifacts = True
            try:
                meta_obj = json.loads((out_dir / "metadata.json").read_text(encoding="utf-8"))
            except Exception:
                meta_obj = {}
            pins = meta_obj.get("factor_pins") or []
            hits = [
                {
                    "cache_kind": "factor_export",
                    "resource": f"mcp-factor-export:{','.join(p.get('factors') or ())}",
                    "fingerprint": p.get("sha256"),
                    "data_version": None,
                    "scope_verified": True,
                    "reused": True,
                }
                for p in pins
                if isinstance(p, dict)
            ]
            covered_factors = sorted({f for p in pins if isinstance(p, dict) for f in (p.get("factors") or ())})
            day_str = output.get("research_day")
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
                "covered_start": day_str,
                "covered_end": day_str,
                "hits": hits,
                "misses": [],
                "warnings": [],
            }
            if day_str and parsed.project.is_dir() and output["status"] != STATUS_NO_RESULT:
                preflight_obj = preflight_factor_operation(
                    "stock-research",
                    project=parsed.project,
                    start=day_str,
                    end=day_str,
                    as_of=output.get("as_of") or day_str,
                    required_factors=covered_factors or None,
                    cache_reuse=cache_reuse,
                )
            if full_outcome is not None:
                status_override, reason_code, message, gaps, warnings = full_outcome
            else:
                status_override = STATUS_SUCCESS if output["status"] == "success" else STATUS_PARTIAL_SUCCESS
        elif output["status"] == "error":
            err_msg = str(output.get("message") or "")
            if "范围标记" in err_msg or "定向代码任务" in err_msg:
                status_override = STATUS_INSUFFICIENT_DATA
                reason_code = "missing_scope"
                message = err_msg
                gaps.append(
                    make_gap(
                        kind="missing_scope",
                        resource="stock-research:mcp_cache",
                        message=err_msg,
                        gap_id="research:scope_mismatch",
                    )
                )
        exec_status = evaluate_execution_status(
            entry="stock-research",
            operation=f"{output.get('analysis_mode') or action}",
            exit_code=exit_code,
            status=status_override,
            legacy_status=output.get("status"),
            artifacts=art,
            require_artifacts=require_artifacts,
            preflight=preflight_obj,
            cache_reuse=cache_reuse,
            gaps=gaps,
            error_code=output.get("code"),
            error_message=output.get("message") if output["status"] in ("error", "ambiguous") else None,
            reason_code=reason_code,
            message=message,
            warnings=warnings,
            run_id=run_id,
        )
    output = attach_execution_status(output, exec_status)
    print(json.dumps(output, ensure_ascii=False, allow_nan=False))
    return exit_code


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
