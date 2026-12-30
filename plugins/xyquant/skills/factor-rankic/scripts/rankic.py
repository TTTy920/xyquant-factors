#!/usr/bin/env python3
"""Local RankIC runner with optional scope-pinned MCP factor values."""
import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import sys
import tempfile
import time

from rankic_catalog import resolve
from rankic_engine import Parameters, calculate
from rankic_inputs import DataBundle, DataContractError
from rankic_mcp import factor_input
from rankic_report import write_reports

_PLUGIN_ROOT = str(Path(__file__).resolve().parents[3])
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)
from xyquant_catalog import CatalogError, managed_file
from xyquant_data import DataPathError, RANKIC_INPUTS, data_path
from shared.cache_reuse import build_rankic_cache_request, plan_cache_reuse
from shared.data_preflight import preflight_factor_operation
from shared.execution_status import (
    STATUS_INSUFFICIENT_DATA,
    STATUS_NO_RESULT,
    STATUS_PARTIAL_SUCCESS,
    STATUS_SUCCESS,
    attach_execution_status,
    classify_error,
    evaluate_execution_status,
    make_gap,
    verify_run_artifacts,
)


def _soften_cross_sectional_preflight(pf_dict):
    """Keep run-level blockers while treating single-stock NaNs as non-blocking warnings."""
    if not isinstance(pf_dict, dict):
        return pf_dict
    soft_codes = {"interior_price_gap", "unknown_listing"}
    blocking = []
    warnings = list(pf_dict.get("warnings") or [])
    for item in pf_dict.get("blocking_reasons") or []:
        if isinstance(item, dict) and item.get("code") in soft_codes:
            warnings.append({**item, "severity": "warn"})
        elif isinstance(item, dict) and item.get("code") == "missing_listed_history":
            blocking.append({**item, "code": "missing_dataset"})
        else:
            blocking.append(item)
    gaps = []
    for gap in pf_dict.get("gaps") or []:
        if isinstance(gap, dict) and gap.get("gap_type") in ("missing_price", "unknown_listing"):
            gaps.append({**gap, "blocking": False})
        else:
            gaps.append(gap)
    out = dict(pf_dict, blocking_reasons=blocking, warnings=warnings, gaps=gaps)
    if not blocking and pf_dict.get("overall_status") == "blocked":
        out["overall_status"] = "ready_with_warnings" if (warnings or pf_dict.get("unknowns")) else "ready"
        out["can_proceed"] = True
        out["ready"] = True
        out["status"] = "success"
    return out


def _run_preflight(project, p, data=None, config_parent=None, cache_preflight=None):
    sources = {}
    if data and isinstance(data.get("factor"), dict) and config_parent is not None:
        raw_path = data["factor"].get("path")
        fmt = data["factor"].get("format")
        if raw_path and fmt in ("parquet", "csv"):
            candidate = (config_parent / raw_path)
            if candidate.is_file():
                sources["factors"] = {"path": str(candidate), "factor": p.factor_name}
    extra = {}
    if data:
        if isinstance(data.get("price"), dict) and data["price"].get("price_through"):
            extra["price_through"] = data["price"]["price_through"]
        if isinstance(data.get("calendar"), dict) and data["calendar"].get("complete_through"):
            extra["calendar_through"] = data["calendar"]["complete_through"]
    pf = preflight_factor_operation(
        "factor-rankic",
        project=project,
        start=p.start,
        end=p.end,
        frequency=p.frequency,
        required_factors=[p.factor_name],
        pool={"type": p.pool, "codes": list(p.codes)},
        sources=sources or None,
        cache_reuse=cache_preflight,
        extra=extra or None,
    )
    return _soften_cross_sectional_preflight(pf.to_dict())


def _upgrade_cache_summary_reused(plan_summary, provenance):
    """Promote Phase-1 plan-available summary to Phase-2 verified actual reuse."""
    base = dict(plan_summary or {})
    hits = []
    for item in base.get("hits") or []:
        if isinstance(item, dict):
            hits.append({**item, "reused": True, "scope_verified": True})
    if not hits and isinstance(provenance, dict):
        hits.append({
            "cache_kind": "factor_export",
            "resource": f"job:{provenance.get('job_id')}:{provenance.get('factor_id')}",
            "fingerprint": provenance.get("sha256"),
            "data_version": None,
            "scope_verified": True,
            "reused": True,
        })
    base.update({
        "schema_version": "xyquant-rc15-cache-v1",
        "decision": "hit",
        "status": "hit",
        "reused": True,
        "hit": True,
        "verified_sha256": True,
        "hits": hits,
        "misses": [],
    })
    return base


def _write_run_audit_and_public_status(project, folder, exec_status):
    """Persist full per-run artifact digests to an independent audit record and return stable public status."""
    full_dict = exec_status.to_dict()
    audit_dir = data_path(project, ('.audit', 'rankic'), create=True)
    target = audit_dir / f'{folder.name}.json'
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', delete=False, dir=audit_dir, prefix='.audit-') as out:
        tmp = Path(out.name)
        try:
            json.dump(full_dict, out, ensure_ascii=False, indent=2, allow_nan=False)
            out.write('\n')
        except BaseException:
            out.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    public_dict = dict(full_dict)
    artifacts = dict(public_dict.get('artifacts') or {})
    artifacts['verified_files'] = [
        {'name': item['name']}
        for item in (artifacts.get('verified_files') or [])
        if isinstance(item, dict) and 'name' in item
    ]
    public_dict['artifacts'] = artifacts
    return public_dict


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--project', required=True, type=Path, help='customer project; outputs under xyquant-data/results/rankic/<uuid>')
    parser.add_argument('--factor', '--factor-name', dest='factor', help='the exact MCP catalog factor ID')
    parser.add_argument('--factor-job', help='verified historical single-factor export job')
    parser.add_argument('--factor-sha256', help='SHA-256 of the factor export')
    args = parser.parse_args(argv)
    preflight_dict = None
    cache_summary = None
    parsed_params = None
    raw_config_data = None
    config_parent = None
    try:
        if not args.project.is_dir():
            raise DataContractError('project must be an existing directory')
        mcp = (args.factor, args.factor_job, args.factor_sha256)
        if any(x is not None for x in mcp) and not all(mcp):
            raise DataContractError('MCP factor mode requires --factor, --factor-job and --factor-sha256 together')
        config_path = data_path(args.project, RANKIC_INPUTS, args.config, directory=False)
        config_parent = config_path.parent
        with config_path.open(encoding='utf-8-sig') as handle:
            config = json.load(handle)
        raw_config_data = config.get('data') if isinstance(config, dict) else None
        parameters = dict(config['parameters'])
        if args.factor is not None:
            parameters['factor_name'] = args.factor
        p = Parameters(**parameters)
        parsed_params = p

        cache_preflight = None
        if args.factor:
            cache_req = build_rankic_cache_request(
                args.project,
                factor=p.factor_name,
                start=p.start,
                end=p.end,
                codes=p.codes,
                expected_job_id=args.factor_job,
                expected_sha256=args.factor_sha256,
            )
            cache_plan = plan_cache_reuse(cache_req, verify_sha256=False)
            cache_preflight = cache_plan.to_preflight_summary()
            cache_summary = cache_plan.to_execution_status_summary()

        data, pinned, bound_paths = resolve(args.project, p, config['data'])
        preflight_dict = _run_preflight(
            args.project, p, data=data, config_parent=config_path.parent, cache_preflight=cache_preflight
        )

        def check_source(role, path):
            if (role, path) in bound_paths:
                return managed_file(args.project, bound_paths[(role, path)])
            if role != 'factor':
                raise DataContractError('market input is not bound to inputs/datasets')
            return data_path(args.project, RANKIC_INPUTS, path, directory=False)

        scratch = data_path(args.project, ('.scratch', 'rankic'), create=True)
        started_ns = time.time_ns()
        factor = factor_input(args.project, p, args.factor_job, args.factor_sha256, scratch) if args.factor else nullcontext()
        with factor as exported:
            if args.factor and exported is not None:
                cache_summary = _upgrade_cache_summary_reused(cache_summary, exported[2])
            with DataBundle(data, p, config_path.parent, scratch=scratch, mcp_factor=exported,
                            check_source=check_source, verified_server=data['origin']=='xyquant_server') as source:
                result = calculate(p, source.calendar, source, calendar_through=source.calendar_through,
                                   price_through=source.price_through)
                source.assert_unchanged()
                result['warnings'].extend(source.warnings)
                metadata = source.metadata()
                if pinned:
                    metadata['catalog_inputs'] = pinned
                    for role, info in pinned.items():
                        result['warnings'].append(f'inputs/datasets/{info["dataset"]} 版本：{info["version"]}')
                        result['warnings'].extend(f'{role} 已声明覆盖限制：{gap}' for gap in info['known_gaps'])
                folder = write_reports(args.project, p, result, metadata)

        exit_code = 2 if result['status'] == 'no_result' else 0
        artifacts = verify_run_artifacts(
            folder,
            required_files=('metadata.json', 'report.md', 'rankic.xlsx'),
            started_at_ns=started_ns,
            project_root=args.project,
        )
        gaps = []
        reason_code = None
        if result['status'] == 'no_result':
            reasons = {row.get('reason') for row in result.get('periods') or [] if row.get('reason')}
            if not result.get('periods') or (reasons and reasons <= {'insufficient_stocks', 'exit_not_available'}):
                canonical_status = STATUS_INSUFFICIENT_DATA
                reason_code = 'insufficient_stocks' if 'insufficient_stocks' in reasons else 'exit_not_available'
                gaps.append(make_gap(
                    kind='trailing_immature' if reason_code == 'exit_not_available' else 'insufficient_sample',
                    resource=f'factor:{p.factor_name}',
                    message='无有效 RankIC 截面（有效样本数不足或退出日尚未成熟）',
                    gap_id=f'rankic:{reason_code}',
                ))
            else:
                canonical_status = STATUS_NO_RESULT
                reason_code = 'no_result'
        elif result['status'] == 'partial_success':
            canonical_status = STATUS_PARTIAL_SUCCESS
            reason_code = 'partial_periods'
        else:
            canonical_status = STATUS_SUCCESS

        exec_status = evaluate_execution_status(
            entry='factor-rankic',
            operation='rankic',
            exit_code=exit_code,
            status=canonical_status,
            legacy_status=result['status'],
            artifacts=artifacts,
            require_artifacts=True,
            preflight=preflight_dict,
            cache_reuse=cache_summary,
            gaps=gaps,
            reason_code=reason_code,
            warnings=result['warnings'],
            authorization_state='unknown',
        )
        public_status = _write_run_audit_and_public_status(args.project, folder, exec_status)
        payload = attach_execution_status(
            dict(status=result['status'], output_dir=str(folder), summary=result['summary']),
            public_status,
        )
        print(json.dumps(payload, ensure_ascii=False, allow_nan=False))
        return exit_code
    except Exception as exc:
        if preflight_dict is None and parsed_params is not None and args.project.is_dir():
            try:
                preflight_dict = _run_preflight(
                    args.project,
                    parsed_params,
                    data=raw_config_data if isinstance(raw_config_data, dict) else None,
                    config_parent=config_parent,
                )
            except Exception:
                preflight_dict = None
        # Never echo config values, raw rows, URLs with tickets or file contents.
        message = str(exc) if isinstance(exc, (CatalogError, DataContractError, DataPathError)) else 'Invalid configuration or input data; check required fields, dates, schemas and local file access.'
        err_status, err_rc = classify_error(message=message)
        blocking_codes = {
            item.get('code')
            for item in ((preflight_dict or {}).get('blocking_reasons') or [])
            if isinstance(item, dict)
        }
        if isinstance(exc, CatalogError) or (blocking_codes & {'missing_dataset', 'missing_manifest', 'time_coverage_insufficient'}):
            err_status = STATUS_INSUFFICIENT_DATA
            err_rc = 'missing_dataset' if 'missing_dataset' in blocking_codes or '缺少' in message else 'time_coverage_insufficient'
        exec_status = evaluate_execution_status(
            entry='factor-rankic',
            operation='rankic',
            exit_code=2,
            status=err_status,
            legacy_status='error',
            preflight=preflight_dict,
            cache_reuse=cache_summary,
            reason_code=err_rc,
            error_message=message,
            authorization_state='unknown',
        )
        payload = attach_execution_status(
            dict(status='error', error_type=type(exc).__name__, message=message),
            exec_status,
        )
        print(json.dumps(payload, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    raise SystemExit(main())
