"""Unified offline data preflight & gap identification for XYQuant (RC15 Group B).

Aligned with:
- Group A: ``plugins/xyquant/shared/execution_status.py`` (``.rc15-stability/A/API.md`` v1.1)
- Group C: ``plugins/xyquant/shared/cache_reuse.py`` (``.rc15-stability/C/API.md``)

Public entry points:
- ``run_preflight(...)`` -> ``PreflightResult``
- ``preflight_attribution(...)`` -> ``PreflightResult``
- ``preflight_quant_lab(...)`` -> ``PreflightResult``
- ``preflight_factor_operation(...)`` -> ``PreflightResult``
- ``accept_cache_reuse_summary(...)`` -> normalized Group C cache summary
- ``to_execution_status(result, ...)`` -> thin adapter to Group A ``execution_status.py``

Guarantees:
1. Purely offline and read-only: never contacts network, never reads credentials,
   never auto-downloads, never creates output directories, never mutates inputs.
2. Strictly respects stage data boundaries: prior to strict OOS registration,
   test-partition files are never opened, stat'd, hashed, or touched.
3. Never zero-fills missing data, never silently shrinks windows or pools, and
   never silently degrades requested methods.
4. Explicitly separates normal trailing immature windows (``is_trailing_immature=True``,
   non-blocking warning when mature periods exist) from real interior/held-stock gaps.
5. Distinguishes offline authorization ``unknown`` (non-blocking, never permits cross-account
   reuse) from explicit authorization denial (``denied``/``required``, blocking).
6. Preflight passing NEVER equals business execution success (``execution_completed=False``).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import importlib
from pathlib import Path
from typing import Any, Mapping, Sequence

import pandas as pd


def _import_checks():
    """Import sibling ``data_preflight_checks`` under any supported sys.path layout."""
    if __package__:
        try:
            return importlib.import_module(".data_preflight_checks", __package__)
        except ImportError:
            pass
    for mod_name in (
        "shared.data_preflight_checks",
        "plugins.xyquant.shared.data_preflight_checks",
        "data_preflight_checks",
    ):
        try:
            return importlib.import_module(mod_name)
        except ImportError:
            continue
    raise ImportError("Unable to import data_preflight_checks")


_chk = _import_checks()

AUTHORIZATION_STATES = _chk.AUTHORIZATION_STATES
CHECK_STATUSES = _chk.CHECK_STATUSES
DIMENSIONS = _chk.DIMENSIONS
OPERATION_ALIASES = _chk.OPERATION_ALIASES
OPERATION_PROFILES = _chk.OPERATION_PROFILES
OVERALL_STATUSES = _chk.OVERALL_STATUSES
PREFLIGHT_SCHEMA_VERSION = _chk.PREFLIGHT_SCHEMA_VERSION
PREFLIGHT_SCHEMA_ALIASES = _chk.PREFLIGHT_SCHEMA_ALIASES
DimensionResult = _chk.DimensionResult
GapRecord = _chk.GapRecord
PreflightIssue = _chk.PreflightIssue
_json_safe = _chk._json_safe
_load_table_from_path = _chk._load_table_from_path
check_authorization = _chk.check_authorization
check_available_date = _chk.check_available_date
check_dependencies_environment = _chk.check_dependencies_environment
check_historical_pool_weights = _chk.check_historical_pool_weights
check_listing_return_gaps = _chk.check_listing_return_gaps
check_required_factors = _chk.check_required_factors
check_safe_local_path = _chk.check_safe_local_path
check_stage_isolation = _chk.check_stage_isolation
check_time_coverage = _chk.check_time_coverage
parse_iso_date = _chk.parse_iso_date
resolve_operation = _chk.resolve_operation


__all__ = [
    "AUTHORIZATION_STATES",
    "CHECK_STATUSES",
    "DIMENSIONS",
    "OPERATION_ALIASES",
    "OPERATION_PROFILES",
    "OVERALL_STATUSES",
    "PREFLIGHT_SCHEMA_ALIASES",
    "PREFLIGHT_SCHEMA_VERSION",
    "DimensionResult",
    "GapRecord",
    "PreflightIssue",
    "PreflightRequest",
    "PreflightResult",
    "accept_cache_reuse_summary",
    "preflight_attribution",
    "preflight_factor_operation",
    "preflight_quant_lab",
    "run_preflight",
    "to_execution_status",
]


def _load_execution_status_module(explicit: Any = None) -> Any:
    if explicit is not None:
        return explicit
    candidates = []
    if __package__:
        candidates.append(f"{__package__}.execution_status")
    candidates.extend(
        ("shared.execution_status", "plugins.xyquant.shared.execution_status", "execution_status")
    )
    for name in candidates:
        try:
            return importlib.import_module(name)
        except ImportError:
            continue
    return None


@dataclass
class PreflightRequest:
    operation: str
    project: str | Path | None = None
    data_root: str | Path | None = None
    start: str | None = None
    end: str | None = None
    as_of: str | None = None
    frequency: str | None = None
    methods: Sequence[str] | None = None
    required_factors: Sequence[str] | None = None
    required_datasets: Sequence[str] | None = None
    required_packages: Sequence[str] | None = None
    pool: Mapping[str, Any] | None = None
    portfolio: str | None = None
    benchmark: str | None = None
    horizons: Sequence[int] | None = None
    stage: str | None = None
    strict_oos: bool = False
    test_registered: bool = False
    freeze_id: str | None = None
    split: Mapping[str, Any] | None = None
    partitions: Mapping[str, Any] | None = None
    tables: Mapping[str, Any] | None = None
    sources: Mapping[str, Any] | None = None
    output_dir: str | Path | None = None
    output_must_not_exist: bool | None = None
    authorization_catalog: Any = None
    cache_reuse: Any = None
    extra: Mapping[str, Any] | None = None


@dataclass
class PreflightResult:
    schema_version: str
    operation: str
    overall_status: str  # "ready" | "ready_with_warnings" | "partial_ready" | "blocked" | "unknown"
    can_proceed: bool
    authorization_state: str  # "verified" | "unknown" | "required" | "denied" | "expired"
    requested_scope: dict[str, Any]
    available_range: dict[str, Any]
    blocking_reasons: list[PreflightIssue] = field(default_factory=list)
    warnings: list[PreflightIssue] = field(default_factory=list)
    unknowns: list[PreflightIssue] = field(default_factory=list)
    gaps: list[GapRecord] = field(default_factory=list)
    checks: dict[str, DimensionResult] = field(default_factory=dict)
    policy_guards: dict[str, bool] = field(default_factory=dict)
    cache_reuse_applied: dict[str, Any] | None = None

    @property
    def ready(self) -> bool:
        return bool(self.can_proceed)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "phase": "preflight",
            "execution_completed": False,
            "operation": self.operation,
            "overall_status": self.overall_status,
            "ready": bool(self.can_proceed),
            "can_proceed": bool(self.can_proceed),
            "authorization_state": self.authorization_state,
            "requested_scope": _json_safe(self.requested_scope),
            "available_range": _json_safe(self.available_range),
            "blocking_reasons": [item.to_dict() for item in self.blocking_reasons],
            "warnings": [item.to_dict() for item in self.warnings],
            "unknowns": [item.to_dict() for item in self.unknowns],
            "gaps": [item.to_dict() for item in self.gaps],
            "checks": {name: dim.to_dict() for name, dim in self.checks.items()},
            "checked_resources": list(self.checks.keys()),
            "policy_guards": dict(self.policy_guards),
            "cache_reuse_applied": _json_safe(self.cache_reuse_applied),
        }

    def to_preflight_summary(self, *, sanitize: bool = True, status_module: Any = None) -> dict[str, Any]:
        """Return a dict ready to pass into ``evaluate_execution_status(..., preflight=...)``."""
        raw = self.to_dict()
        if not sanitize:
            return raw
        mod = _load_execution_status_module(status_module)
        if mod is not None and callable(getattr(mod, "normalize_preflight", None)):
            normalized = mod.normalize_preflight(raw)
            if isinstance(normalized, Mapping):
                return dict(normalized)
        return raw

    def to_execution_payload(self, **kwargs: Any) -> dict[str, Any]:
        """Convert via thin adapter. Preflight passing NEVER equals execution success."""
        return to_execution_status(self, **kwargs)


def accept_cache_reuse_summary(cache_reuse: Any) -> dict[str, Any] | None:
    """Thin adapter normalizing Group C ``cache_reuse.py`` results without hard coupling.

    Accepts:
    - Group C ``CacheReusePlan`` (uses ``to_preflight_summary(include_codes=False)``)
    - Group C ``MethodCacheReuseReport`` (uses ``to_dict(include_codes=False)``)
    - Plain dict / Mapping from ``to_preflight_summary()`` or ``to_execution_status_summary()``
    """
    if cache_reuse is None:
        return None
    if hasattr(cache_reuse, "to_preflight_summary") and callable(cache_reuse.to_preflight_summary):
        raw = cache_reuse.to_preflight_summary(include_codes=False)
    elif hasattr(cache_reuse, "to_dict") and callable(cache_reuse.to_dict):
        try:
            raw = cache_reuse.to_dict(include_codes=False)
        except TypeError:
            raw = cache_reuse.to_dict()
    elif isinstance(cache_reuse, Mapping):
        raw = dict(cache_reuse)
    else:
        return {"status": "invalid", "decision": "rejected", "error": f"unsupported cache_reuse payload: {type(cache_reuse).__name__}"}

    covered_factors = raw.get("covered_factors") or raw.get("factors") or raw.get("available_factors") or []
    missing_factors = raw.get("missing_factors") or []
    missing_ranges = raw.get("missing_ranges") or raw.get("missing_date_ranges") or []
    norm_ranges: list[dict[str, str]] = []
    if isinstance(missing_ranges, (list, tuple)):
        for item in missing_ranges:
            if isinstance(item, Mapping) and item.get("start") and item.get("end"):
                norm_ranges.append({"start": str(item["start"]), "end": str(item["end"])})
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                norm_ranges.append({"start": str(item[0]), "end": str(item[1])})

    raw_status = str(raw.get("status") or raw.get("decision") or raw.get("overall_decision") or ("hit" if raw.get("hit") or raw.get("reused") else "miss")).strip().lower()
    raw_decision = str(raw.get("decision") or raw.get("overall_decision") or raw_status).strip().lower()
    decision_alias = {"partial": "partial_hit", "invalid": "rejected"}
    decision = decision_alias.get(raw_decision, raw_decision)

    codes_raw = raw.get("codes")
    codes_list = list(codes_raw) if isinstance(codes_raw, (list, tuple, set)) else []
    codes_count = raw.get("codes_count")
    if not isinstance(codes_count, int) or isinstance(codes_count, bool):
        codes_count = len(codes_list) if codes_list else None

    return {
        "schema_version": raw.get("schema_version", "xyquant-rc15-cache-v1"),
        "decision": decision,
        "status": raw_status,
        "hit": bool(raw.get("hit", raw.get("reused", decision == "hit"))),
        "reused": bool(raw.get("reused", raw.get("hit", False))),
        "outcome": raw.get("outcome"),
        "reusable_without_fetch": bool(raw.get("reusable_without_fetch", decision == "hit")),
        "fast_scan_only": bool(raw.get("fast_scan_only", False)),
        "content_verified": bool(raw.get("content_verified", raw.get("verified_sha256", False))),
        "verified_sha256": bool(raw.get("verified_sha256", False)),
        "authorization_state": raw.get("authorization_state"),
        "covered_factors": [str(f) for f in covered_factors] if isinstance(covered_factors, (list, tuple, set)) else [],
        "missing_factors": [str(f) for f in missing_factors] if isinstance(missing_factors, (list, tuple, set)) else [],
        "covered_start": parse_iso_date(raw.get("covered_start") or raw.get("start")),
        "covered_end": parse_iso_date(raw.get("covered_end") or raw.get("end")),
        "missing_ranges": norm_ranges,
        "missing_code_count": int(raw["missing_code_count"]) if isinstance(raw.get("missing_code_count"), int) else 0,
        "full_cross_section": raw.get("full_cross_section"),
        "codes": codes_list,
        "codes_count": codes_count,
        "rejection_codes": [str(r) for r in (raw.get("rejection_codes") or ())],
        "data_version": raw.get("data_version"),
        "cache_key": raw.get("cache_key") or raw.get("job_id"),
        "hits": list(raw.get("hits", ())) if isinstance(raw.get("hits"), (list, tuple)) else [],
        "misses": list(raw.get("misses", ())) if isinstance(raw.get("misses"), (list, tuple)) else [],
        "warnings": list(raw.get("warnings", ())) if isinstance(raw.get("warnings"), (list, tuple)) else [],
        "by_method": dict(raw["by_method"]) if isinstance(raw.get("by_method"), Mapping) else None,
        "executable_methods": list(raw.get("executable_methods", ())) if isinstance(raw.get("executable_methods"), (list, tuple)) else None,
        "blocked_methods": list(raw.get("blocked_methods", ())) if isinstance(raw.get("blocked_methods"), (list, tuple)) else None,
    }


def _select_active_stage_inputs(ctx: dict[str, Any]) -> None:
    """Populate ctx['active_tables'] and ctx['active_sources'] ONLY from allowed periods.

    CRITICAL: Never opens, stats, or accesses any file in ``partitions['test']``
    unless ``'test'`` is explicitly in ``ctx['allowed_periods']``.
    """
    if ctx.get("halt_data_reads"):
        ctx["active_tables"] = {}
        ctx["active_sources"] = {}
        return

    allowed = tuple(ctx.get("allowed_periods") or ())
    raw_tables = ctx.get("tables")
    raw_sources = ctx.get("sources")
    partitions = ctx.get("partitions")
    project = ctx.get("project_path")

    active_tables: dict[str, Any] = {}
    active_sources: dict[str, Any] = {}

    if isinstance(raw_tables, Mapping):
        for key, frame in raw_tables.items():
            skey = str(key)
            if "." in skey:
                period, _, table_name = skey.partition(".")
                if period in ("train", "validation", "test"):
                    if allowed and period not in allowed:
                        continue
                    if (
                        table_name in active_tables
                        and isinstance(active_tables[table_name], pd.DataFrame)
                        and isinstance(frame, pd.DataFrame)
                    ):
                        active_tables[table_name] = pd.concat([active_tables[table_name], frame], ignore_index=True)
                    else:
                        active_tables[table_name] = frame
                    continue
            active_tables[skey] = frame

    if isinstance(partitions, Mapping) and allowed:
        for period in allowed:
            if period == "test":
                ctx["touched_test_files"] = True
            part_spec = partitions.get(period)
            if not isinstance(part_spec, Mapping):
                continue
            for tbl_name, desc in part_spec.items():
                raw_p = desc.get("path") if isinstance(desc, Mapping) else desc
                if not raw_p:
                    continue
                safe_p, err = check_safe_local_path(raw_p, root=project, allow_missing=False)
                if err or safe_p is None:
                    active_sources.setdefault("_partition_errors", []).append(
                        {"period": period, "table": tbl_name, "error": err}
                    )
                    continue
                df, lerr = _load_table_from_path(safe_p)
                if lerr or df is None:
                    active_sources.setdefault("_partition_errors", []).append(
                        {"period": period, "table": tbl_name, "error": lerr}
                    )
                    continue
                if tbl_name in active_tables and isinstance(active_tables[tbl_name], pd.DataFrame):
                    active_tables[tbl_name] = pd.concat([active_tables[tbl_name], df], ignore_index=True)
                else:
                    active_tables[tbl_name] = df

    if isinstance(raw_sources, Mapping):
        for key, val in raw_sources.items():
            if key == "partitions":
                continue
            active_sources[key] = val

    ctx["active_tables"] = active_tables
    ctx["active_sources"] = active_sources


def _derive_effective_requirements(
    canonical_op: str,
    profile: Mapping[str, Any],
    req: PreflightRequest,
) -> tuple[list[str], list[str], list[str]]:
    if req.methods is not None:
        raw_methods = [str(m).strip().lower() for m in req.methods]
        methods: list[str] = []
        for m in raw_methods:
            if m == "both":
                for sub in ("brinson", "barra"):
                    if sub not in methods:
                        methods.append(sub)
            elif m not in methods:
                methods.append(m)
    elif canonical_op == "portfolio-attribution":
        raw_op = str(req.operation).strip().lower()
        if raw_op == "brinson":
            methods = ["brinson"]
        elif raw_op == "barra":
            methods = ["barra"]
        else:
            methods = ["brinson", "barra"]
    else:
        methods = []

    if req.required_datasets is not None:
        datasets = [str(d) for d in req.required_datasets]
    else:
        datasets = list(profile.get("default_datasets", ()))
        if canonical_op == "portfolio-attribution":
            if "brinson" in methods and "industry-classification" not in datasets:
                datasets.append("industry-classification")
            if "barra" in methods and "barra-exposures" not in datasets:
                datasets.append("barra-exposures")
        elif canonical_op in ("factor-rankic", "factor-research", "factor-lab", "factor-selection"):
            pool_type = str((req.pool or {}).get("type", "")).lower() if isinstance(req.pool, Mapping) else ""
            if pool_type == "all_a" and "listed-history" not in datasets:
                datasets.append("listed-history")
            if req.project is None:
                datasets = []

    if req.required_factors is not None:
        factors = [str(f) for f in req.required_factors]
    else:
        factors = list(profile.get("default_factors", ()))

    return methods, datasets, factors


def _build_available_range(
    canonical_op: str,
    checks: Mapping[str, DimensionResult],
    cache_reuse: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    by_dimension = {
        name: dim.available_range
        for name, dim in checks.items()
        if dim.available_range
    }
    gap_range = checks["listing_return_gaps"].available_range
    time_range = checks["time_coverage"].available_range

    result: dict[str, Any] = {
        "overall_usable_start": None,
        "overall_usable_end": None,
        "usable_subranges": [],
        "blocked_subranges": [],
        "by_method": {},
        "executable_methods": [],
        "blocked_methods": [],
        "by_dimension": by_dimension,
    }

    if canonical_op == "portfolio-attribution" and gap_range:
        result["overall_usable_start"] = gap_range.get("overall_usable_start")
        result["overall_usable_end"] = gap_range.get("overall_usable_end")
        result["usable_subranges"] = gap_range.get("usable_subranges", [])
        result["blocked_subranges"] = gap_range.get("blocked_subranges", [])
        result["by_method"] = gap_range.get("by_method", {})
        result["executable_methods"] = gap_range.get("executable_methods", [])
        result["blocked_methods"] = gap_range.get("blocked_methods", [])
    elif gap_range and gap_range.get("mature_start"):
        result["overall_usable_start"] = gap_range.get("mature_start")
        result["overall_usable_end"] = gap_range.get("mature_end")
        result["mature_periods"] = gap_range.get("mature_periods", 0)
        result["trailing_immature_periods"] = gap_range.get("trailing_immature_periods", 0)
    elif time_range:
        starts = [v for k, v in time_range.items() if k.endswith("_start") and isinstance(v, str)]
        ends = [v for k, v in time_range.items() if k.endswith("_end") and isinstance(v, str)]
        if starts:
            result["overall_usable_start"] = max(starts)
        if ends:
            result["overall_usable_end"] = min(ends)

    # Propagate per-method breakdown from Group C MethodCacheReuseReport when present
    if not result["by_method"] and isinstance(cache_reuse, Mapping) and isinstance(cache_reuse.get("by_method"), Mapping):
        for m_name, m_val in cache_reuse["by_method"].items():
            if not isinstance(m_val, Mapping):
                continue
            m_exec = bool(m_val.get("executable", m_val.get("reusable_without_fetch", m_val.get("hit", False))))
            result["by_method"][str(m_name)] = {
                "status": "ready" if m_exec else "blocked",
                "executable": m_exec,
                "reason_code": None if m_exec else ((m_val.get("rejection_codes") or [m_val.get("outcome") or "cache_miss"])[0]),
                "usable_start": m_val.get("covered_start"),
                "usable_end": m_val.get("covered_end"),
            }
            if m_exec:
                result["executable_methods"].append(str(m_name))
            else:
                result["blocked_methods"].append(str(m_name))

    pool_range = checks["historical_pool_weights"].available_range
    earliest_snap = pool_range.get("earliest_universe_snapshot")
    if earliest_snap and result["overall_usable_start"]:
        if earliest_snap > result["overall_usable_start"]:
            result["overall_usable_start"] = earliest_snap
            if result["overall_usable_end"] and result["overall_usable_start"] > result["overall_usable_end"]:
                result["overall_usable_start"] = None
                result["overall_usable_end"] = None

    return result


def _is_method_only_blocker(issue: PreflightIssue, blocked_methods: Sequence[str]) -> bool:
    if not blocked_methods:
        return False
    m = issue.details.get("method") if isinstance(issue.details, Mapping) else None
    return isinstance(m, str) and m in blocked_methods


def run_preflight(
    operation: str | PreflightRequest,
    *,
    project: str | Path | None = None,
    data_root: str | Path | None = None,
    start: str | None = None,
    end: str | None = None,
    as_of: str | None = None,
    frequency: str | None = None,
    methods: Sequence[str] | None = None,
    required_factors: Sequence[str] | None = None,
    required_datasets: Sequence[str] | None = None,
    required_packages: Sequence[str] | None = None,
    pool: Mapping[str, Any] | None = None,
    portfolio: str | None = None,
    benchmark: str | None = None,
    horizons: Sequence[int] | None = None,
    stage: str | None = None,
    strict_oos: bool = False,
    test_registered: bool = False,
    freeze_id: str | None = None,
    split: Mapping[str, Any] | None = None,
    partitions: Mapping[str, Any] | None = None,
    tables: Mapping[str, Any] | None = None,
    sources: Mapping[str, Any] | None = None,
    output_dir: str | Path | None = None,
    output_must_not_exist: bool | None = None,
    authorization_catalog: Any = None,
    cache_reuse: Any = None,
    extra: Mapping[str, Any] | None = None,
) -> PreflightResult:
    """Execute read-only, offline data preflight checks across all 8 dimensions."""
    if isinstance(operation, PreflightRequest):
        req = operation
    else:
        req = PreflightRequest(
            operation=operation,
            project=project,
            data_root=data_root,
            start=start,
            end=end,
            as_of=as_of,
            frequency=frequency,
            methods=methods,
            required_factors=required_factors,
            required_datasets=required_datasets,
            required_packages=required_packages,
            pool=pool,
            portfolio=portfolio,
            benchmark=benchmark,
            horizons=horizons,
            stage=stage,
            strict_oos=strict_oos,
            test_registered=test_registered,
            freeze_id=freeze_id,
            split=split,
            partitions=partitions,
            tables=tables,
            sources=sources,
            output_dir=output_dir,
            output_must_not_exist=output_must_not_exist,
            authorization_catalog=authorization_catalog,
            cache_reuse=cache_reuse,
            extra=extra,
        )

    canonical_op, profile = resolve_operation(req.operation)
    eff_methods, eff_datasets, eff_factors = _derive_effective_requirements(canonical_op, profile, req)
    normalized_cache = accept_cache_reuse_summary(req.cache_reuse)

    project_path: Path | None = None
    project_path_error: str | None = None
    if req.project is not None:
        project_path, project_path_error = check_safe_local_path(req.project, allow_missing=False)

    data_root_path: Path | None = None
    data_root_error: str | None = None
    if req.data_root is not None:
        data_root_path, data_root_error = check_safe_local_path(req.data_root, allow_missing=False)

    eff_start = req.start
    eff_end = req.end
    if req.split and (eff_start is None or eff_end is None):
        stage_key = req.stage or "learning"
        if stage_key in ("train", "validation", "test") and isinstance(req.split.get(stage_key), Mapping):
            eff_start = eff_start or req.split[stage_key].get("start")
            eff_end = eff_end or req.split[stage_key].get("end")
        elif stage_key in ("learning", "train_validation", "fit", "freeze"):
            t_b = req.split.get("train") if isinstance(req.split.get("train"), Mapping) else {}
            v_b = req.split.get("validation") if isinstance(req.split.get("validation"), Mapping) else {}
            eff_start = eff_start or t_b.get("start")
            eff_end = eff_end or v_b.get("end")

    ctx: dict[str, Any] = {
        "operation": req.operation,
        "canonical_operation": canonical_op,
        "profile": profile,
        "project_path": project_path,
        "data_root_path": data_root_path,
        "start": eff_start,
        "end": eff_end,
        "as_of": req.as_of,
        "frequency": req.frequency,
        "effective_methods": eff_methods,
        "effective_required_datasets": eff_datasets,
        "effective_required_factors": eff_factors,
        "required_packages": req.required_packages,
        "pool": req.pool,
        "portfolio": req.portfolio,
        "benchmark": req.benchmark,
        "horizons": req.horizons,
        "stage": req.stage,
        "strict_oos": req.strict_oos,
        "test_registered": req.test_registered,
        "freeze_id": req.freeze_id,
        "split": req.split,
        "partitions": req.partitions,
        "tables": req.tables,
        "sources": req.sources,
        "output_dir": req.output_dir,
        "output_must_not_exist": (
            req.output_must_not_exist
            if req.output_must_not_exist is not None
            else profile.get("output_must_not_exist", False)
        ),
        "authorization_catalog": req.authorization_catalog,
        "cache_reuse": normalized_cache,
        "extra": dict(req.extra or {}),
    }

    checks: dict[str, DimensionResult] = {}

    # 1. Stage isolation FIRST — must run before ANY partition file is touched!
    checks["stage_isolation"] = check_stage_isolation(ctx)

    # 2. Dependencies & output environment
    dep_dim = check_dependencies_environment(ctx)
    if project_path_error:
        dep_dim.add_issue("invalid_project_path", "blocked", f"项目目录无效或不安全：{project_path_error}")
    if data_root_error:
        dep_dim.add_issue("invalid_data_root_path", "blocked", f"持仓数据根目录无效或不安全：{data_root_error}")
    checks["dependencies_environment"] = dep_dim

    # Load ONLY stage-allowed tables/files into active context
    _select_active_stage_inputs(ctx)

    part_errors = (ctx.get("active_sources") or {}).get("_partition_errors") or []
    for perr in part_errors:
        checks["stage_isolation"].add_issue(
            "partition_file_unreadable",
            "blocked",
            f"允许阶段 {perr['period']} 的表 {perr['table']} 读取失败：{perr['error']}",
            details=perr,
        )

    # 3. Authorization (offline -> unknown unless explicitly denied)
    checks["authorization"] = check_authorization(ctx)

    # 4. Required factors & managed datasets
    checks["required_factors"] = check_required_factors(ctx)

    # 5. Time coverage & schedule
    checks["time_coverage"] = check_time_coverage(ctx)

    # 6. Available date / PIT disclosure
    checks["available_date"] = check_available_date(ctx)

    # 7. Historical pool & weights
    checks["historical_pool_weights"] = check_historical_pool_weights(ctx)

    # 8. Listing & return gaps (separating trailing immature from real gaps)
    checks["listing_return_gaps"] = check_listing_return_gaps(ctx)

    blocking_reasons: list[PreflightIssue] = []
    warnings: list[PreflightIssue] = []
    unknowns: list[PreflightIssue] = []
    gaps: list[GapRecord] = []

    for dim_name in DIMENSIONS:
        dim = checks[dim_name]
        for issue in dim.issues:
            if issue.severity == "blocked":
                blocking_reasons.append(issue)
            elif issue.severity == "warn":
                warnings.append(issue)
            elif issue.severity == "unknown":
                unknowns.append(issue)
        gaps.extend(dim.gaps)

    available_range = _build_available_range(canonical_op, checks, normalized_cache)
    executable_methods = available_range.get("executable_methods") or []
    blocked_methods = available_range.get("blocked_methods") or []

    # Distinguish all-blocked vs multi-method partial_ready (e.g. Jan-Feb both: brinson ready, barra missing dataset)
    global_blockers = [b for b in blocking_reasons if not _is_method_only_blocker(b, blocked_methods)]

    if global_blockers:
        overall_status = "blocked"
        can_proceed = False
    elif blocking_reasons and executable_methods and blocked_methods:
        overall_status = "partial_ready"
        can_proceed = True
    elif blocking_reasons:
        overall_status = "blocked"
        can_proceed = False
    elif warnings or unknowns:
        overall_status = "ready_with_warnings"
        can_proceed = True
    else:
        overall_status = "ready"
        can_proceed = True

    auth_state = str(checks["authorization"].summary.get("authorization_state") or "unknown")
    if auth_state not in AUTHORIZATION_STATES:
        auth_state = "unknown"

    requested_scope = {
        "operation": canonical_op,
        "start": eff_start,
        "end": eff_end,
        "as_of": req.as_of,
        "frequency": ctx.get("resolved_frequency", req.frequency),
        "methods": eff_methods,
        "required_factors": eff_factors,
        "portfolio": req.portfolio,
        "benchmark": req.benchmark,
        "stage": req.stage,
        "strict_oos": req.strict_oos,
    }

    policy_guards = {
        "no_zero_fill": True,
        "no_silent_window_change": True,
        "no_silent_pool_change": True,
        "no_silent_degrade": True,
        "offline_only": True,
        "credentials_read": False,
        "test_files_touched": bool(ctx.get("touched_test_files", False)),
    }

    return PreflightResult(
        schema_version=PREFLIGHT_SCHEMA_VERSION,
        operation=canonical_op,
        overall_status=overall_status,
        can_proceed=can_proceed,
        authorization_state=auth_state,
        requested_scope=requested_scope,
        available_range=available_range,
        blocking_reasons=blocking_reasons,
        warnings=warnings,
        unknowns=unknowns,
        gaps=gaps,
        checks=checks,
        policy_guards=policy_guards,
        cache_reuse_applied=normalized_cache,
    )


def preflight_attribution(
    *,
    project: str | Path | None = None,
    data_root: str | Path,
    portfolio: str,
    benchmark: str,
    start: str,
    end: str,
    frequency: str = "monthly",
    method: str = "both",
    output_dir: str | Path | None = None,
    authorization_catalog: Any = None,
) -> PreflightResult:
    """Convenience wrapper for portfolio-attribution (Brinson / Barra / both)."""
    methods = ["brinson", "barra"] if method == "both" else [method]
    return run_preflight(
        "portfolio-attribution",
        project=project,
        data_root=data_root,
        portfolio=portfolio,
        benchmark=benchmark,
        start=start,
        end=end,
        frequency=frequency,
        methods=methods,
        output_dir=output_dir,
        authorization_catalog=authorization_catalog,
    )


def preflight_quant_lab(
    *,
    operation: str = "quant-lab",
    project: str | Path | None = None,
    start: str | None = None,
    end: str | None = None,
    as_of: str | None = None,
    frequency: str | None = None,
    stage: str | None = None,
    strict_oos: bool = False,
    test_registered: bool = False,
    freeze_id: str | None = None,
    split: Mapping[str, Any] | None = None,
    partitions: Mapping[str, Any] | None = None,
    tables: Mapping[str, Any] | None = None,
    sources: Mapping[str, Any] | None = None,
    required_factors: Sequence[str] | None = None,
    horizons: Sequence[int] | None = None,
    output_dir: str | Path | None = None,
    output_must_not_exist: bool = True,
    authorization_catalog: Any = None,
    cache_reuse: Any = None,
    extra: Mapping[str, Any] | None = None,
) -> PreflightResult:
    """Convenience wrapper for Quant Lab (idea / hypothesis / strict OOS stages)."""
    return run_preflight(
        operation,
        project=project,
        start=start,
        end=end,
        as_of=as_of,
        frequency=frequency,
        stage=stage,
        strict_oos=strict_oos,
        test_registered=test_registered,
        freeze_id=freeze_id,
        split=split,
        partitions=partitions,
        tables=tables,
        sources=sources,
        required_factors=required_factors,
        horizons=horizons,
        output_dir=output_dir,
        output_must_not_exist=output_must_not_exist,
        authorization_catalog=authorization_catalog,
        cache_reuse=cache_reuse,
        extra=extra,
    )


def preflight_factor_operation(
    operation: str,
    *,
    project: str | Path | None = None,
    start: str | None = None,
    end: str | None = None,
    as_of: str | None = None,
    frequency: str | None = None,
    required_factors: Sequence[str] | None = None,
    pool: Mapping[str, Any] | None = None,
    horizons: Sequence[int] | None = None,
    tables: Mapping[str, Any] | None = None,
    sources: Mapping[str, Any] | None = None,
    output_dir: str | Path | None = None,
    authorization_catalog: Any = None,
    cache_reuse: Any = None,
    extra: Mapping[str, Any] | None = None,
) -> PreflightResult:
    """Convenience wrapper for factor-rankic, selection, synthesis, diagnosis, and timing."""
    return run_preflight(
        operation,
        project=project,
        start=start,
        end=end,
        as_of=as_of,
        frequency=frequency,
        required_factors=required_factors,
        pool=pool,
        horizons=horizons,
        tables=tables,
        sources=sources,
        output_dir=output_dir,
        authorization_catalog=authorization_catalog,
        cache_reuse=cache_reuse,
        extra=extra,
    )


# =============================================================================
# Thin Adapter Layer for Group A (shared/execution_status.py v1.1)
# =============================================================================


def to_execution_status(
    result: PreflightResult,
    *,
    entry: str | None = None,
    operation: str | None = None,
    run_id: str | None = None,
    status_module: Any = None,
    extra_fields: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Adapt ``PreflightResult`` to Group A ``execution_status.py`` v1.1.

    CRITICAL INVARIANT ("预检通过不等于执行成功"):
    - When ``result.can_proceed`` is False (blocked preflight): delegates to
      ``execution_status.preflight_to_execution_status(...)`` so callers get a
      canonical blocking ``ExecutionStatus`` (``insufficient_data`` /
      ``authorization_required`` / ``failed`` with ``ok=False, usable_result=False``).
    - When ``result.can_proceed`` is True (preflight ready / partial_ready):
      NEVER emits final execution ``status="success"`` or ``ok=True``. Instead returns
      a preflight-stage payload with ``execution_completed=False, ok=False, usable_result=False``
      and sanitized ``preflight`` summary so D/E/F must still run the business engine and
      verify current-run artifacts before calling ``evaluate_execution_status(...)``.
    """
    mod = _load_execution_status_module(status_module)
    raw = result.to_dict()

    if not result.can_proceed:
        if mod is not None and callable(getattr(mod, "preflight_to_execution_status", None)):
            exec_obj = mod.preflight_to_execution_status(
                raw,
                entry=entry or result.operation,
                operation=operation or result.operation,
                run_id=run_id,
                cache_reuse=result.cache_reuse_applied,
            )
            payload = exec_obj.to_dict() if hasattr(exec_obj, "to_dict") else dict(exec_obj)
            payload["execution_completed"] = False
            if extra_fields:
                payload.update(extra_fields)
            return payload

        # Fallback if execution_status.py is absent
        status = "authorization_required" if result.authorization_state in ("denied", "required", "expired") else "insufficient_data"
        payload = {
            "schema_version": "xyquant-rc15-execution-status-v1",
            "status": status,
            "ok": False,
            "usable_result": False,
            "execution_completed": False,
            "authorization_state": result.authorization_state,
            "entry": entry or result.operation,
            "operation": operation or result.operation,
            "run_id": run_id,
            "preflight": raw,
            "blocking_reasons": raw["blocking_reasons"],
            "warnings": raw["warnings"],
            "unknowns": raw["unknowns"],
            "available_range": raw["available_range"],
            "gaps": raw["gaps"],
        }
        if extra_fields:
            payload.update(extra_fields)
        return payload

    # Preflight passed (ready / ready_with_warnings / partial_ready):
    # Explicitly NOT an execution success!
    sanitized_pf = result.to_preflight_summary(sanitize=True, status_module=mod)
    payload = {
        "schema_version": result.schema_version,
        "phase": "preflight",
        "execution_completed": False,
        "preflight_status": result.overall_status,
        "can_proceed": True,
        "ok": False,
        "usable_result": False,
        "authorization_state": result.authorization_state,
        "entry": entry or result.operation,
        "operation": operation or result.operation,
        "run_id": run_id,
        "message": "数据预检通过（仅表示前置检查就绪，不代表业务执行成功；须完成实际业务计算并核验当次产物后再判定 execution_status）",
        "preflight": sanitized_pf,
        "available_range": sanitized_pf.get("available_range", raw["available_range"]),
        "blocking_reasons": sanitized_pf.get("blocking_reasons", raw["blocking_reasons"]),
        "warnings": sanitized_pf.get("warnings", raw["warnings"]),
        "unknowns": sanitized_pf.get("unknowns", raw["unknowns"]),
        "gaps": sanitized_pf.get("gaps", raw["gaps"]),
    }
    if extra_fields:
        payload.update(extra_fields)
    return payload
