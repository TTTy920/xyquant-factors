"""XYQuant stock-research: unified profile, holding diagnosis, and full stock research CLI."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import diagnosis as dx
import mcp_transfer as diag_transfer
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


def _run_diagnosis_from_args(project, target_code, as_of, factor_day, panels, non_a_counts, args, diag_ctx):
    strategies = tuple(dict.fromkeys(getattr(args, "strategy", None) or dx.STRATEGIES))
    factor_args = (
        getattr(args, "factor_job", None),
        getattr(args, "factor_sha256", None),
        getattr(args, "factor_date", None),
    )
    if any(factor_args):
        require(all(factor_args), "因子任务需同时提供 --factor-job、--factor-sha256 和 --factor-date")
        from sources import CACHE_ERRORS, AttributionCache, catalog_coverage, empty_holding, factor_archive, holding_changes

        f_day = dx.iso_date(factor_args[2])
        require(f_day <= as_of, "因子截面不能晚于查询日期")
        attribution_args = (getattr(args, "attribution_version", None), getattr(args, "manifest_sha256", None))
        require(
            not any(attribution_args) or all(attribution_args),
            "归因需同时提供 --attribution-version 和 --manifest-sha256",
        )
        coverage = catalog_coverage(diag_ctx.get("holdings_catalog"), strategies, as_of, *attribution_args)
        errors, ranks, holdings = {}, {}, {}
        try:
            ranks = dx.factor_ranks(factor_archive(project, *factor_args), target_code, f_day)
        except dx.DataError as exc:
            errors["factors"] = str(exc)
        except CACHE_ERRORS:
            errors["factors"] = "因子导出缓存或校验不可用"
        if all(attribution_args):
            try:
                cache = AttributionCache(project, *attribution_args)
                for name in strategies:
                    try:
                        holdings[name] = holding_changes(*cache.strategy(name), target_code, as_of)
                        holdings[name]["snapshot_summary_available"] = cache.snapshot_summary_available
                    except (dx.DataError, *CACHE_ERRORS):
                        errors[name] = "策略权重或快照不可用"
            except (dx.DataError, *CACHE_ERRORS):
                errors["holdings"] = "归因清单或持仓缓存不可用"
        else:
            errors["holdings"] = "没有取得已校验的归因数据版本"
        holdings = {
            name: {
                **holdings.get(name, empty_holding("catalog_only" if name in coverage else "not_available")),
                "catalog_coverage": coverage.get(name),
            }
            for name in strategies
        }
        res = dx.report(target_code, as_of, f_day if ranks else None, ranks, holdings, errors, diag_ctx.get("news"))
        res["boundary_note"] = dx.DIAGNOSIS_BOUNDARY_NOTE
        return res

    return dx.evaluate_diagnosis_from_panels(
        target_code,
        as_of,
        factor_day,
        panels,
        non_a_counts,
        project=project,
        attribution_version=getattr(args, "attribution_version", None),
        manifest_sha256=getattr(args, "manifest_sha256", None),
        strategies=strategies,
        holdings_catalog=diag_ctx.get("holdings_catalog"),
        news=diag_ctx.get("news"),
    )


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
        return receive_job(args.job, args.wait_seconds, lambda raw: save_export_job(project, args.job, raw))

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
    if analysis_mode == "full":
        diag_ctx = _load_diagnosis_context(project, args, context)
        diagnosis_result = _run_diagnosis_from_args(
            project, target_code, as_of, research_day, panels, non_a_counts, args, diag_ctx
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
    try:
        output = execute(parser.parse_args(raw_argv))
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
    print(json.dumps(output, ensure_ascii=False, allow_nan=False))
    return 0 if output["status"] in ("success", "partial_success", "ready", "planned") else 2


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
