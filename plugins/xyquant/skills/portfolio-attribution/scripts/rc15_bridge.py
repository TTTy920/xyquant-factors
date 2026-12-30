"""RC15 integration bridge for portfolio-attribution (Groups A / B / C).

Connects portfolio-attribution scripts to:
- Group A: ``shared/execution_status.py`` (canonical status, artifact verification, privacy)
- Group B: ``shared/data_preflight.py`` (offline read-only preflight & gap detection)
- Group C: ``shared/cache_reuse.py`` (cache reuse contract alignment)

Design guarantees:
- Purely offline and read-only during preflight/cache checks (zero network, zero credentials).
- Works under ``python -I -B`` (no bytecode written, safe temporary ``sys.path`` handling).
- Gracefully falls back when ``plugins/xyquant/shared`` is absent in minimal standalone copies.
- Strictly separates ``planned_available`` cache checks from ``actual_reused`` SHA-256 verified reads.
- Never alters legacy CLI exit codes, numeric values, or concurrency protections.
"""
from __future__ import annotations

import importlib
import json
from pathlib import Path
import sys
import time
import uuid
from typing import Any, Mapping, Sequence

sys.dont_write_bytecode = True

_PLUGIN_ROOT = Path(__file__).resolve().parents[3]
_FLAT_DATASETS_BY_METHOD: dict[str, tuple[str, ...]] = {
    "brinson": ("trading-calendar", "attribution-market", "industry-classification"),
    "barra": ("trading-calendar", "attribution-market", "barra-exposures"),
    "both": ("trading-calendar", "attribution-market", "industry-classification", "barra-exposures"),
}
_ALL_FLAT_DATASETS: tuple[str, ...] = (
    "trading-calendar",
    "attribution-market",
    "industry-classification",
    "barra-exposures",
)
_OFFLINE_AUTH_WARNING = (
    "authorization_unverified_offline: 离线模式无法确认在线账户授权，仅限同项目隔离缓存复核"
)
_PLANNED_ONLY_WARNING = (
    "planned_available_only: 仅完成离线只读缓存计划检查，尚未在本次计算中完成实际复用"
)
_ACTUAL_REUSED_WARNING = (
    "actual_reused_verified: 已在本次计算中完成本地只读流式 SHA-256 校验与实际复用（0 次网络请求）"
)


def _load_shared_module(module_name: str) -> Any | None:
    """Import ``shared.<module_name>`` without leaking sys.path changes or bytecode."""
    plugin_str = str(_PLUGIN_ROOT)
    added = False
    if plugin_str not in sys.path:
        sys.path.insert(0, plugin_str)
        added = True
    try:
        return importlib.import_module(f"shared.{module_name}")
    except ImportError:
        return None
    finally:
        if added:
            try:
                sys.path.remove(plugin_str)
            except ValueError:
                pass


def get_execution_status_module() -> Any | None:
    return _load_shared_module("execution_status")


def get_data_preflight_module() -> Any | None:
    return _load_shared_module("data_preflight")


def get_cache_reuse_module() -> Any | None:
    return _load_shared_module("cache_reuse")


def _cache_schema_version() -> str:
    cr = get_cache_reuse_module()
    if cr is not None and hasattr(cr, "CACHE_REUSE_SCHEMA_VERSION"):
        return str(cr.CACHE_REUSE_SCHEMA_VERSION)
    es = get_execution_status_module()
    if es is not None and hasattr(es, "CACHE_REUSE_SCHEMA_VERSION"):
        return str(es.CACHE_REUSE_SCHEMA_VERSION)
    return "xyquant-rc15-cache-v1"


def _auth_state_unknown() -> str:
    cr = get_cache_reuse_module()
    if cr is not None and hasattr(cr, "AUTH_STATE_UNKNOWN"):
        return str(cr.AUTH_STATE_UNKNOWN)
    return "unknown"


def make_run_id(prefix: str = "attr") -> str:
    es = get_execution_status_module()
    if es is not None and hasattr(es, "new_run_id"):
        return str(es.new_run_id(prefix))
    return f"{prefix}_{int(time.time())}_{uuid.uuid4().hex[:8]}"


def required_flat_datasets_for_method(method: str | None) -> tuple[str, ...]:
    if method in _FLAT_DATASETS_BY_METHOD:
        return _FLAT_DATASETS_BY_METHOD[method]
    return _ALL_FLAT_DATASETS


def run_attribution_preflight(
    *,
    project: str | Path | None,
    data_root: str | Path,
    portfolio: str,
    benchmark: str,
    start: str,
    end: str,
    frequency: str,
    method: str,
    output_dir: str | Path | None = None,
    authorization_catalog: Any = None,
) -> dict[str, Any] | None:
    """Run Group B's offline read-only attribution preflight.

    Returns the serialized ``PreflightResult.to_dict()`` or ``None`` if Group B
    is unavailable. Never mutates inputs, never shrinks windows, never zero-fills.
    """
    dp = get_data_preflight_module()
    if dp is None or not hasattr(dp, "preflight_attribution"):
        return None
    try:
        res = dp.preflight_attribution(
            project=project,
            data_root=data_root,
            portfolio=portfolio,
            benchmark=benchmark,
            start=start,
            end=end,
            frequency=frequency,
            method=method,
            output_dir=output_dir,
            authorization_catalog=authorization_catalog,
        )
        if hasattr(res, "to_preflight_summary") and callable(res.to_preflight_summary):
            return res.to_preflight_summary()
        return res.to_dict()
    except Exception:
        return None


def _read_holdings_catalog_version(data_root: Path) -> tuple[str | None, str | None]:
    """Read optional original_attribution version/manifest digest without failing."""
    try:
        orig_manifest = data_root / "original-data.json"
        if orig_manifest.is_file():
            data = json.loads(orig_manifest.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                dv = data.get("data_version")
                return (str(dv) if isinstance(dv, str) else None), None
    except Exception:
        pass
    return None, None


def inspect_planned_cache_reuse(
    *,
    flat_project: str | Path | None,
    data_root: str | Path | None,
    method: str | None = None,
) -> dict[str, Any]:
    """Build a ``planned_available`` cache reuse summary (read-only fast scan).

    Strictly marks ``reused=False`` and ``actual_reused=False`` because fast-scan
    availability is NOT actual verified consumption during execution.
    """
    required_ds = required_flat_datasets_for_method(method)
    hits: list[dict[str, Any]] = []
    misses: list[dict[str, Any]] = []
    planned_resources: list[str] = []
    missing_resources: list[str] = []
    covered_starts: list[str] = []
    covered_ends: list[str] = []
    versions: list[str] = []

    checks_mod = _load_shared_module("data_preflight_checks")
    inspect_fn = getattr(checks_mod, "inspect_flat_dataset", None) if checks_mod is not None else None

    if flat_project is not None:
        proj_path = Path(flat_project)
        for ds in required_ds:
            info = inspect_fn(proj_path, ds) if callable(inspect_fn) else None
            if isinstance(info, Mapping) and info.get("present") and not info.get("error"):
                ver = info.get("version")
                if isinstance(ver, str) and ver:
                    versions.append(ver)
                if isinstance(info.get("start"), str):
                    covered_starts.append(info["start"])
                if isinstance(info.get("end"), str):
                    covered_ends.append(info["end"])
                hits.append({
                    "cache_kind": "attribution_flat",
                    "resource": ds,
                    "fingerprint": None,
                    "data_version": ver if isinstance(ver, str) else None,
                    "scope_verified": True,
                    "reused": False,
                })
                planned_resources.append(ds)
            else:
                err_text = str(info.get("error") or "") if isinstance(info, Mapping) else ""
                missing_files = bool(info.get("missing_files")) if isinstance(info, Mapping) else False
                size_mismatches = bool(info.get("size_mismatches")) if isinstance(info, Mapping) else False
                if size_mismatches or "校验" in err_text or "契约不符" in err_text or "JSON" in err_text:
                    reason = "corrupt"
                elif not info or not info.get("present") or missing_files or "缺少" in err_text:
                    reason = "not_found"
                else:
                    reason = "other"
                misses.append({
                    "cache_kind": "attribution_flat",
                    "resource": ds,
                    "reason": reason,
                    "authorization_required": False,
                })
                missing_resources.append(ds)

    if data_root is not None:
        dr_path = Path(data_root)
        cat_path = dr_path / "catalog.json"
        if cat_path.is_file():
            dv, _ = _read_holdings_catalog_version(dr_path)
            hits.append({
                "cache_kind": "holdings_cache",
                "resource": "holdings:catalog",
                "fingerprint": None,
                "data_version": dv,
                "scope_verified": True,
                "reused": False,
            })
            planned_resources.append("holdings:catalog")
        else:
            misses.append({
                "cache_kind": "holdings_cache",
                "resource": "holdings:catalog",
                "reason": "not_found",
                "authorization_required": False,
            })
            missing_resources.append("holdings:catalog")

    if hits and not misses:
        decision = "hit"
    elif hits and misses:
        decision = "partial_hit"
    else:
        decision = "miss"

    unique_versions = sorted(set(versions))
    return {
        "schema_version": _cache_schema_version(),
        "reuse_stage": "planned_available",
        "planned_available": bool(hits),
        "actual_reused": False,
        "decision": decision,
        "status": decision,
        "reused": False,
        "hit": False,
        "verified_sha256": False,
        "authorization_state": _auth_state_unknown(),
        "data_version": unique_versions[0] if len(unique_versions) == 1 else None,
        "covered_factors": [],
        "covered_start": max(covered_starts) if covered_starts else None,
        "covered_end": min(covered_ends) if covered_ends else None,
        "planned_resources": planned_resources,
        "actual_reused_resources": [],
        "missing_resources": missing_resources,
        "hits": hits,
        "misses": misses,
        "warnings": [_PLANNED_ONLY_WARNING, _OFFLINE_AUTH_WARNING],
        "network_requests_sent": 0,
        "cache_mutated": False,
    }


def build_actual_cache_reuse(
    *,
    store: Any,
    requested_method: str,
    successful_methods: Sequence[str],
    method_errors: Mapping[str, Any],
    effective_start: str | None = None,
    effective_end: str | None = None,
) -> dict[str, Any]:
    """Build an ``actual_reused`` cache reuse summary from ``Store``'s verified reads.

    Only records datasets/holdings whose files were actually read and SHA-256 verified
    during the current run (zero network requests).
    """
    required_ds = required_flat_datasets_for_method(requested_method)
    foundation = getattr(store, "foundation", {}) or {}
    sources = getattr(store, "sources", {}) or {}
    flat_project = getattr(store, "flat_project", None)

    hits: list[dict[str, Any]] = []
    misses: list[dict[str, Any]] = []
    actual_resources: list[str] = []
    missing_resources: list[str] = []
    versions: list[str] = []

    if flat_project is not None:
        for ds in required_ds:
            pinned = foundation.get(ds)
            if isinstance(pinned, Mapping):
                fp = pinned.get("file_sha256") or pinned.get("manifest_sha256")
                ver = pinned.get("version")
                if isinstance(ver, str) and ver:
                    versions.append(ver)
                hits.append({
                    "cache_kind": "attribution_flat",
                    "resource": ds,
                    "fingerprint": fp,
                    "data_version": ver if isinstance(ver, str) else None,
                    "scope_verified": True,
                    "reused": True,
                })
                actual_resources.append(ds)
            else:
                reason = "not_found"
                if ds == "barra-exposures" and "barra" in method_errors:
                    msg = str(method_errors["barra"].get("message", ""))
                    if "校验" in msg or "不符" in msg or "SHA-256" in msg:
                        reason = "checksum_mismatch"
                elif ds == "industry-classification" and "brinson" in method_errors:
                    msg = str(method_errors["brinson"].get("message", ""))
                    if "校验" in msg or "不符" in msg or "SHA-256" in msg:
                        reason = "checksum_mismatch"
                misses.append({
                    "cache_kind": "attribution_flat",
                    "resource": ds,
                    "reason": reason,
                    "authorization_required": False,
                })
                missing_resources.append(ds)

    # Holdings catalog & weights verified by Store.read() / Store.verify_unchanged()
    catalog_fp = None
    store_root = getattr(store, "root", None)
    if store_root is not None:
        cat_key = str(Path(store_root) / "catalog.json")
        if cat_key in sources and isinstance(sources[cat_key], Mapping):
            catalog_fp = sources[cat_key].get("sha256")
        dv, _ = _read_holdings_catalog_version(Path(store_root))
    else:
        dv = None
    if catalog_fp is not None:
        hits.append({
            "cache_kind": "holdings_cache",
            "resource": "holdings:catalog",
            "fingerprint": catalog_fp,
            "data_version": dv,
            "scope_verified": True,
            "reused": True,
        })
        actual_resources.append("holdings:catalog")

    actually_used = bool(successful_methods) and bool(hits)
    if hits and not misses:
        decision = "hit"
    elif hits and misses:
        decision = "partial_hit"
    else:
        decision = "miss"

    unique_versions = sorted(set(versions))
    return {
        "schema_version": _cache_schema_version(),
        "reuse_stage": "actual_reused" if actually_used else "planned_available",
        "planned_available": bool(hits),
        "actual_reused": actually_used,
        "decision": decision,
        "status": decision,
        "reused": actually_used,
        "hit": actually_used,
        "verified_sha256": bool(hits) and all(bool(h.get("fingerprint")) for h in hits),
        "authorization_state": _auth_state_unknown(),
        "data_version": unique_versions[0] if len(unique_versions) == 1 else None,
        "covered_factors": [],
        "covered_start": effective_start,
        "covered_end": effective_end,
        "planned_resources": list(actual_resources),
        "actual_reused_resources": actual_resources if actually_used else [],
        "missing_resources": missing_resources,
        "hits": hits,
        "misses": misses,
        "warnings": [
            _ACTUAL_REUSED_WARNING if actually_used else _PLANNED_ONLY_WARNING,
            _OFFLINE_AUTH_WARNING,
        ],
        "network_requests_sent": 0,
        "cache_mutated": False,
    }


def sanitize_preflight_for_metadata(preflight: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Return Group A-normalized, privacy-safe preflight dict for persistence in metadata.json."""
    if preflight is None:
        return None
    es = get_execution_status_module()
    if es is not None and hasattr(es, "normalize_preflight"):
        return es.normalize_preflight(preflight)
    return dict(preflight)


def verify_attribution_outputs(
    output_dir: Path | str,
    *,
    files_map: Mapping[str, str],
    started_at_ns: int,
    run_id: str,
    requested_method: str,
    successful_methods: Sequence[str],
    project_root: Path | str | None = None,
) -> Any | None:
    """Verify current-run output integrity (anti-stale, anti-corrupt, anti-FAILED.txt)."""
    es = get_execution_status_module()
    if es is None or not hasattr(es, "verify_run_artifacts"):
        return None
    return es.verify_run_artifacts(
        output_dir,
        required_files=("metadata.json", "summary.md", "report.md", "归因结果.xlsx"),
        declared_files=files_map,
        started_at_ns=started_at_ns,
        run_id=run_id,
        expected_metadata={
            "requested_method": requested_method,
            "successful_methods": list(successful_methods),
        },
        project_root=project_root,
    )


def evaluate_attribution_run(
    payload: Mapping[str, Any],
    *,
    requested_method: str,
    exit_code: int,
    output_dir: Path | str | None = None,
    started_at_ns: int | None = None,
    run_id: str | None = None,
    preflight: Mapping[str, Any] | None = None,
    cache_reuse: Mapping[str, Any] | None = None,
    project_root: Path | str | None = None,
) -> dict[str, Any]:
    """Attach canonical ``execution_status`` to a run reply (success, partial_success, or error)."""
    es = get_execution_status_module()
    if es is None:
        return dict(payload)
    exec_status = es.adapt_attribution_result(
        payload,
        requested_method=requested_method,
        exit_code=exit_code,
        output_dir=output_dir,
        started_at_ns=started_at_ns,
        run_id=run_id,
        preflight=preflight,
        cache_reuse=cache_reuse,
        project_root=project_root,
    )
    return es.attach_execution_status(payload, exec_status)


def evaluate_attribution_inventory(
    payload: Mapping[str, Any],
    *,
    flat_project: Path | str | None,
    data_root: Path | str | None,
    exit_code: int = 0,
) -> dict[str, Any]:
    """Attach planned_available cache summary and canonical ``execution_status`` to inventory."""
    planned = inspect_planned_cache_reuse(flat_project=flat_project, data_root=data_root, method="both")
    out = dict(payload)
    out["cache_reuse"] = planned
    if flat_project is not None:
        present = set(planned["planned_resources"])
        out["method_readiness"] = {
            "brinson": {
                "datasets_ready": all(ds in present for ds in _FLAT_DATASETS_BY_METHOD["brinson"]),
                "missing_datasets": [ds for ds in _FLAT_DATASETS_BY_METHOD["brinson"] if ds not in present],
            },
            "barra": {
                "datasets_ready": all(ds in present for ds in _FLAT_DATASETS_BY_METHOD["barra"]),
                "missing_datasets": [ds for ds in _FLAT_DATASETS_BY_METHOD["barra"] if ds not in present],
            },
        }
    es = get_execution_status_module()
    if es is None:
        return out
    exec_status = es.evaluate_execution_status(
        entry="portfolio-attribution",
        operation="inventory",
        exit_code=exit_code,
        legacy_status="ok" if exit_code == 0 else "error",
        cache_reuse=planned,
        business_confirmed=("catalog" in out and "calendar_start" in out),
    )
    return es.attach_execution_status(out, exec_status)


def _infer_attribution_error_code(
    message: str,
    details: Mapping[str, Any] | None,
    preflight: Mapping[str, Any] | None,
) -> str | None:
    """Infer canonical gap/error code for legacy Store/DataError messages."""
    if isinstance(preflight, Mapping):
        reasons = preflight.get("blocking_reasons")
        if isinstance(reasons, Sequence) and not isinstance(reasons, (str, bytes)):
            for item in reasons:
                if isinstance(item, Mapping) and isinstance(item.get("code"), str) and item["code"].strip():
                    c = item["code"].strip()
                    if c in {
                        "missing_snapshot", "holdings_gap", "missing_dataset", "missing_manifest",
                        "return_gap", "return_gap_propagated", "date_coverage_gap",
                        "authorization_denied", "authorization_required",
                    }:
                        return c
    msg = str(message or "")
    if "期初权重快照" in msg or "权重快照" in msg or "真实持仓" in msg:
        return "holdings_gap"
    if "区间收益缺失" in msg or "日收益面板缺少交易日" in msg:
        return "return_gap"
    if "交易日历" in msg or "没有完整周期" in msg or "未覆盖请求区间" in msg:
        return "date_coverage_gap"
    if "barra-exposures" in msg or "industry-classification" in msg or "attribution-market" in msg:
        if "manifest.json" in msg:
            return "missing_manifest"
        return "missing_dataset"
    return None


def _infer_method_error_code(
    method: str,
    message: str,
    details: Mapping[str, Any] | None,
    preflight: Mapping[str, Any] | None,
    fallback_code: str | None,
) -> str | None:
    if isinstance(preflight, Mapping):
        avail = preflight.get("available_range")
        if isinstance(avail, Mapping):
            by_method = avail.get("by_method")
            if isinstance(by_method, Mapping):
                m_info = by_method.get(method)
                if isinstance(m_info, Mapping) and isinstance(m_info.get("reason_code"), str) and m_info["reason_code"].strip():
                    return m_info["reason_code"].strip()
    return fallback_code


def evaluate_attribution_error(
    *,
    message: str,
    details: Mapping[str, Any] | None = None,
    code: str | None = None,
    requested_method: str | None = None,
    operation: str = "run",
    exit_code: int = 2,
    preflight: Mapping[str, Any] | None = None,
    cache_reuse: Mapping[str, Any] | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Build backward-compatible error dict with canonical ``execution_status`` attached."""
    payload: dict[str, Any] = {
        "status": "error",
        "message": message,
        "details": dict(details) if isinstance(details, Mapping) else {},
    }
    if code is not None:
        payload["code"] = code
    es = get_execution_status_module()
    if es is None:
        return payload
    effective_code = code or _infer_attribution_error_code(message, details, preflight)
    eval_payload = dict(payload)
    if effective_code is not None and "code" not in eval_payload:
        eval_payload["code"] = effective_code
    if operation == "run" and requested_method in ("barra", "brinson", "both"):
        if effective_code is not None and not payload["details"].get("method_errors"):
            req_methods = ["barra", "brinson"] if requested_method == "both" else [requested_method]
            eval_payload["method_errors"] = {
                m: {
                    "code": _infer_method_error_code(m, message, details, preflight, effective_code),
                    "message": message,
                    "details": payload["details"],
                }
                for m in req_methods
            }
        exec_status = es.adapt_attribution_result(
            eval_payload,
            requested_method=requested_method,
            exit_code=exit_code,
            run_id=run_id,
            preflight=preflight,
            cache_reuse=cache_reuse,
        )
    else:
        exec_status = es.evaluate_execution_status(
            entry="portfolio-attribution",
            operation=operation,
            exit_code=exit_code,
            legacy_status="error",
            error_code=effective_code,
            error_message=message,
            error_details=payload["details"],
            preflight=preflight,
            cache_reuse=cache_reuse,
            run_id=run_id,
        )
    return es.attach_execution_status(payload, exec_status)


def attach_original_cache_status(
    payload: Mapping[str, Any],
    *,
    version: str | None = None,
    manifest_sha256: str | None = None,
    exit_code: int = 0,
    error_code: str | None = None,
    error_message: str | None = None,
) -> dict[str, Any]:
    """Attach deterministic ``execution_status`` to ``download_original.py`` responses.

    Deterministic (no random run_id/timestamps) so concurrent idempotency and
    ``check() == save()`` equality assertions remain strictly satisfied.
    """
    es = get_execution_status_module()
    if es is None:
        return dict(payload)
    raw_status = payload.get("status")
    cache_summary: dict[str, Any] | None = None
    if raw_status == "ready":
        cache_summary = {
            "schema_version": _cache_schema_version(),
            "decision": "hit",
            "status": "hit",
            "reused": True,
            "hit": True,
            "verified_sha256": True,
            "data_version": version,
            "hits": [{
                "cache_kind": "holdings_cache",
                "resource": version or "original_attribution",
                "fingerprint": manifest_sha256,
                "data_version": version,
                "scope_verified": True,
                "reused": True,
            }],
            "misses": [],
            "warnings": [],
        }
        exec_status = es.evaluate_execution_status(
            entry="portfolio-attribution",
            operation="original_attribution",
            exit_code=exit_code,
            legacy_status="ready",
            cache_reuse=cache_summary,
            business_confirmed=True,
        )
    elif raw_status == "missing":
        cache_summary = {
            "schema_version": _cache_schema_version(),
            "decision": "miss",
            "status": "miss",
            "reused": False,
            "hit": False,
            "verified_sha256": False,
            "data_version": version,
            "hits": [],
            "misses": [{
                "cache_kind": "holdings_cache",
                "resource": version or "original_attribution",
                "reason": "not_found",
                "authorization_required": False,
            }],
            "warnings": [_OFFLINE_AUTH_WARNING],
        }
        exec_status = es.evaluate_execution_status(
            entry="portfolio-attribution",
            operation="original_attribution",
            exit_code=exit_code,
            status=es.STATUS_INSUFFICIENT_DATA,
            legacy_status="missing",
            reason_code="missing_original_cache",
            message="本地尚未安装对应版本的原版归因数据包",
            cache_reuse=cache_summary,
        )
    else:
        exec_status = es.evaluate_execution_status(
            entry="portfolio-attribution",
            operation="original_attribution",
            exit_code=exit_code,
            legacy_status="error",
            error_code=error_code,
            error_message=error_message or str(payload.get("message", "")),
        )
    return es.attach_execution_status(payload, exec_status)


def attach_flat_download_status(
    payload: Mapping[str, Any],
    *,
    exit_code: int = 0,
    error_code: str | None = None,
    error_message: str | None = None,
) -> dict[str, Any]:
    """Attach deterministic ``execution_status`` to ``download_data.py`` responses."""
    es = get_execution_status_module()
    if es is None:
        return dict(payload)
    raw_status = payload.get("status")
    if raw_status == "ready":
        ds_ids = payload.get("dataset_ids")
        resource = ds_ids[0] if isinstance(ds_ids, list) and ds_ids else "attribution_public"
        cache_kind = "attribution_flat" if isinstance(ds_ids, list) and ds_ids else "other"
        fp = payload.get("dataset_manifest_sha256") or payload.get("manifest_sha256")
        dv = payload.get("data_version")
        cache_summary = {
            "schema_version": _cache_schema_version(),
            "decision": "hit",
            "status": "hit",
            "reused": True,
            "hit": True,
            "verified_sha256": True,
            "data_version": dv if isinstance(dv, str) else None,
            "hits": [{
                "cache_kind": cache_kind,
                "resource": str(resource),
                "fingerprint": fp if isinstance(fp, str) else None,
                "data_version": dv if isinstance(dv, str) else None,
                "scope_verified": True,
                "reused": True,
            }],
            "misses": [],
            "warnings": [],
        }
        exec_status = es.evaluate_execution_status(
            entry="portfolio-attribution",
            operation="download_data",
            exit_code=exit_code,
            legacy_status="ready",
            cache_reuse=cache_summary,
            business_confirmed=True,
        )
    else:
        exec_status = es.evaluate_execution_status(
            entry="portfolio-attribution",
            operation="download_data",
            exit_code=exit_code,
            legacy_status="error",
            error_code=error_code,
            error_message=error_message or str(payload.get("message", "")),
        )
    return es.attach_execution_status(payload, exec_status)
