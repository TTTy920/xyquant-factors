"""RC15 unified read-only cache reuse, multi-dimensional validation, and gap identification.

Validates local MCP factor caches strictly offline and read-only across 7 dimensions:
1. Account & authorization scope (never treats unknown auth as permitting cross-account reuse)
2. Data version (strict anti-cross-version isolation)
3. Dates & point-in-time bounds (anti-wrong-time, never silently shrinks requested window)
4. Factors (exact, safe superset trim, partial coverage with gap listing, or reject)
5. Stock scope (full cross-section vs explicit pool, strict project containment)
6. Statistical semantics (blocks denominator fabrication, preserves full cross-section & exclusive task contracts)
7. Digest & two-phase verification (fast scan followed by mandatory SHA-256 + actual load verification)

Guarantees:
- Strictly offline: zero network requests, zero auto-downloads, zero credential reads.
- Strictly read-only: never writes, rewrites, fabricates, or mutates any cache file or task scope.
- Interoperates cleanly with ``shared/execution_status.py`` (Group A) and ``shared/data_preflight.py`` (Group B).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
import io
import json
import math
from pathlib import Path
import stat
import sys
from typing import Any, Mapping, Sequence
from zipfile import BadZipFile, ZipFile

import numpy as np
import pandas as pd
import pyarrow.parquet as pq


def _import_shared_deps():
    """Import sibling shared modules cleanly regardless of sys.path style."""
    try:
        from . import factor_lab_data as fld
        from . import security_scope as sec_scope
        return fld, sec_scope
    except ImportError:
        pass
    try:
        from shared import factor_lab_data as fld
        from shared import security_scope as sec_scope
        return fld, sec_scope
    except ImportError:
        pass
    plugin_root = str(Path(__file__).resolve().parent.parent)
    if plugin_root not in sys.path:
        sys.path.insert(0, plugin_root)
    from shared import factor_lab_data as fld
    from shared import security_scope as sec_scope
    return fld, sec_scope


_fld, _sec_scope = _import_shared_deps()

CachedFactorExport = _fld.CachedFactorExport
DataContractError = _fld.DataContractError
ExportPlan = _fld.ExportPlan
ExportShard = _fld.ExportShard
FactorCatalog = _fld.FactorCatalog
FactorSourceSpec = _fld.FactorSourceSpec
canonical_date = _fld.canonical_date
is_a_share = _fld.is_a_share
iso_date = _fld.iso_date
locate_managed_factor_cache = _fld.locate_managed_factor_cache
normalize_code = _fld.normalize_code
prune_parquet_row_groups = _fld.prune_parquet_row_groups
resolve_managed_cache_record = _fld.resolve_managed_cache_record
scan_cached_exports = _fld.scan_cached_exports
sha256_file = _fld.sha256_file
validate_account_scope = _fld.validate_account_scope
validate_factor_id = _fld.validate_factor_id
validate_sha256 = _fld.validate_sha256
validate_version_id = _fld.validate_version_id
verify_cached_export = _fld.verify_cached_export
verify_managed_cache_project = _fld.verify_managed_cache_project


# ---------------------------------------------------------------------------
# Public constants & closed vocabularies (aligned with Group A & Group B)
# ---------------------------------------------------------------------------

CACHE_REUSE_SCHEMA_VERSION = "xyquant-rc15-cache-v1"

# Group A canonical CacheReuseSummary decisions
CACHE_DECISION_HIT = "hit"
CACHE_DECISION_PARTIAL_HIT = "partial_hit"
CACHE_DECISION_MISS = "miss"
CACHE_DECISION_REJECTED = "rejected"
CACHE_DECISION_BYPASSED = "bypassed"
CACHE_DECISIONS = (
    CACHE_DECISION_HIT,
    CACHE_DECISION_PARTIAL_HIT,
    CACHE_DECISION_MISS,
    CACHE_DECISION_REJECTED,
    CACHE_DECISION_BYPASSED,
)

# Group C fine-grained cache reuse outcomes
OUTCOME_EXACT_HIT = "exact_hit"
OUTCOME_SUPERSET_TRIM = "superset_trim"
OUTCOME_PARTIAL_COVERAGE = "partial_coverage"
OUTCOME_INCOMPATIBLE = "incompatible_rejected"
VALID_OUTCOMES = frozenset(
    {
        OUTCOME_EXACT_HIT,
        OUTCOME_SUPERSET_TRIM,
        OUTCOME_PARTIAL_COVERAGE,
        OUTCOME_INCOMPATIBLE,
    }
)

# Statistical semantics (prevents denominator fabrication)
SEMANTICS_FULL_CROSS_SECTION = "full_cross_section"
SEMANTICS_POOL_CROSS_SECTION = "pool_cross_section"
SEMANTICS_PER_STOCK_SERIES = "per_stock_series"
VALID_STATISTICAL_SEMANTICS = frozenset(
    {
        SEMANTICS_FULL_CROSS_SECTION,
        SEMANTICS_POOL_CROSS_SECTION,
        SEMANTICS_PER_STOCK_SERIES,
    }
)

# Exclusive task restrictions (preserves existing task-pinned scope contracts)
TASK_GENERAL = "general"
TASK_DIAGNOSIS = "diagnosis"
TASK_SYNTHESIS = "synthesis"
TASK_RANKIC = "rankic"
TASK_BACKTEST = "backtest"
VALID_EXCLUSIVE_TASKS = frozenset(
    {
        TASK_GENERAL,
        TASK_DIAGNOSIS,
        TASK_SYNTHESIS,
        TASK_RANKIC,
        TASK_BACKTEST,
    }
)

# Authorization state (distinguishes offline unknown vs explicit rejection vs verified)
AUTH_STATE_VERIFIED = "verified"
AUTH_STATE_UNKNOWN = "unknown"
AUTH_STATE_REJECTED = "rejected"
VALID_AUTH_STATES = frozenset({AUTH_STATE_VERIFIED, AUTH_STATE_UNKNOWN, AUTH_STATE_REJECTED})

# Fixed contracts from existing skills
DIAGNOSIS_FACTORS: tuple[str, ...] = (
    "ROE_TTM",
    "EP_TTM",
    "CloseTrend_240D_Reg",
    "Amount_20D_Avg",
)
MAX_DIAGNOSIS_BYTES = 16 * 1024 * 1024
MAX_SYNTHESIS_BYTES = 32 * 1024 * 1024
MAX_IN_MEMORY_MEMBER_BYTES = 128 * 1024 * 1024
DEFAULT_BATCH_SIZE = 100_000
DEFAULT_MAX_ROWS = 5_000_000
DEFAULT_MAX_MEMORY_MB = 512.0

# Structured rejection / incompatibility reason codes
REASON_CROSS_PROJECT = "cross_project_rejected"
REASON_ACCOUNT_SCOPE_MISMATCH = "account_scope_mismatch"
REASON_ACCOUNT_SCOPE_UNKNOWN = "account_scope_unknown"
REASON_ACCOUNT_SCOPE_CONFLICT = "account_scope_conflict"
REASON_UNAUTHORIZED_FACTOR = "unauthorized_factor"
REASON_UNAUTHORIZED_WINDOW = "unauthorized_window"
REASON_SECURITY_SCOPE_MISMATCH = "security_scope_mismatch"
REASON_VERSION_MISMATCH = "version_mismatch"
REASON_VERSION_UNKNOWN = "version_unknown"
REASON_VERSION_CONFLICT = "version_conflict"
REASON_DATE_MISMATCH = "date_mismatch"
REASON_WRONG_TIME = "wrong_time_range"
REASON_FACTOR_MISMATCH = "factor_mismatch"
REASON_STOCK_SCOPE_MISMATCH = "stock_scope_mismatch"
REASON_DENOMINATOR_FABRICATION = "denominator_fabrication_blocked"
REASON_FULL_CROSS_SECTION_REQUIRED = "full_cross_section_required"
REASON_EXCLUSIVE_TASK_MISMATCH = "exclusive_task_scope_mismatch"
REASON_EXCLUSIVE_EXACT_REQUIRED = "exclusive_task_exact_match_required"
REASON_MISSING_SCOPE_RECORD = "missing_scope_record"
REASON_JOB_ID_MISMATCH = "job_id_mismatch"
REASON_DIGEST_MISMATCH = "digest_mismatch"
REASON_CORRUPT_CACHE = "corrupt_cache_artifact"
REASON_NOT_READY = "cache_not_ready"
REASON_UNSAFE_PATH = "unsafe_path"
REASON_SUPERSET_TRIM_FORBIDDEN = "superset_trim_forbidden"
REASON_LOAD_VERIFICATION_FAILED = "load_verification_failed"
REASON_NO_CACHE_FOUND = "no_cache_found"

_GROUP_A_REASON_MAP: dict[str, str] = {
    REASON_NO_CACHE_FOUND: "not_found",
    REASON_CROSS_PROJECT: "unsafe_path",
    REASON_UNSAFE_PATH: "unsafe_path",
    REASON_ACCOUNT_SCOPE_MISMATCH: "scope_mismatch",
    REASON_ACCOUNT_SCOPE_UNKNOWN: "scope_mismatch",
    REASON_ACCOUNT_SCOPE_CONFLICT: "scope_mismatch",
    REASON_UNAUTHORIZED_FACTOR: "scope_mismatch",
    REASON_UNAUTHORIZED_WINDOW: "scope_mismatch",
    REASON_SECURITY_SCOPE_MISMATCH: "scope_mismatch",
    REASON_VERSION_MISMATCH: "version_mismatch",
    REASON_VERSION_UNKNOWN: "version_mismatch",
    REASON_VERSION_CONFLICT: "version_mismatch",
    REASON_DATE_MISMATCH: "coverage_insufficient",
    REASON_WRONG_TIME: "coverage_insufficient",
    REASON_FACTOR_MISMATCH: "coverage_insufficient",
    REASON_STOCK_SCOPE_MISMATCH: "scope_mismatch",
    REASON_DENOMINATOR_FABRICATION: "scope_mismatch",
    REASON_FULL_CROSS_SECTION_REQUIRED: "scope_mismatch",
    REASON_EXCLUSIVE_TASK_MISMATCH: "scope_mismatch",
    REASON_EXCLUSIVE_EXACT_REQUIRED: "scope_mismatch",
    REASON_MISSING_SCOPE_RECORD: "scope_mismatch",
    REASON_JOB_ID_MISMATCH: "scope_mismatch",
    REASON_DIGEST_MISMATCH: "checksum_mismatch",
    REASON_CORRUPT_CACHE: "corrupt",
    REASON_NOT_READY: "corrupt",
    REASON_SUPERSET_TRIM_FORBIDDEN: "scope_mismatch",
    REASON_LOAD_VERIFICATION_FAILED: "corrupt",
}

_AUTH_REQUIRED_REASONS = frozenset(
    {
        REASON_ACCOUNT_SCOPE_MISMATCH,
        REASON_ACCOUNT_SCOPE_UNKNOWN,
        REASON_ACCOUNT_SCOPE_CONFLICT,
        REASON_UNAUTHORIZED_FACTOR,
        REASON_UNAUTHORIZED_WINDOW,
    }
)


class CacheReuseVerificationError(DataContractError):
    """Raised when Phase-2 cache load verification fails or a complete cache hit is required."""

    def __init__(self, message: str, *, reason_code: str = REASON_LOAD_VERIFICATION_FAILED, plan: "CacheReusePlan | None" = None):
        super().__init__(message)
        self.reason_code = reason_code
        self.plan = plan


# ---------------------------------------------------------------------------
# Helper utilities (strictly offline, privacy-safe, deterministic)
# ---------------------------------------------------------------------------


def _canonical_project_path(project: str | Path) -> Path:
    raw = Path(project).expanduser()
    if str(raw).startswith(("\\\\", "//")) or ".." in raw.parts:
        raise DataContractError("Project path must be a local directory without parent traversal")
    try:
        resolved = raw.resolve(strict=True)
    except OSError as exc:
        raise DataContractError(f"Project directory does not exist: {raw.name}") from exc
    if not resolved.is_dir():
        raise DataContractError(f"Project path is not a directory: {raw.name}")
    return resolved


def _prev_day(iso_str: str) -> str:
    return (date.fromisoformat(iso_str) - timedelta(days=1)).isoformat()


def _next_day(iso_str: str) -> str:
    return (date.fromisoformat(iso_str) + timedelta(days=1)).isoformat()


def _subtract_date_range(
    req_start: str,
    req_end: str,
    covered_ranges: Sequence[tuple[str, str]],
) -> tuple[tuple[str, str], ...]:
    """Return sorted disjoint uncovered sub-ranges within [req_start, req_end]."""
    clipped: list[tuple[str, str]] = []
    for s, e in covered_ranges:
        cs = max(req_start, s)
        ce = min(req_end, e)
        if cs <= ce:
            clipped.append((cs, ce))
    if not clipped:
        return ((req_start, req_end),)
    clipped.sort()
    merged: list[tuple[str, str]] = []
    for cs, ce in clipped:
        if not merged:
            merged.append((cs, ce))
        else:
            ms, me = merged[-1]
            if cs <= _next_day(me):
                merged[-1] = (ms, max(me, ce))
            else:
                merged.append((cs, ce))
    missing: list[tuple[str, str]] = []
    cursor = req_start
    for ms, me in merged:
        if cursor < ms:
            missing.append((cursor, _prev_day(ms)))
        cursor = _next_day(me)
        if cursor > req_end:
            break
    if cursor <= req_end:
        missing.append((cursor, req_end))
    return tuple(missing)


def _merge_date_ranges(ranges: Sequence[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    if not ranges:
        return ()
    ordered = sorted(ranges)
    merged: list[tuple[str, str]] = [ordered[0]]
    for s, e in ordered[1:]:
        ms, me = merged[-1]
        if s <= _next_day(me):
            merged[-1] = (ms, max(me, e))
        else:
            merged.append((s, e))
    return tuple(merged)


def _date_span_days(start: str, end: str) -> int:
    return (date.fromisoformat(end) - date.fromisoformat(start)).days + 1


def _safe_filename(path: str | Path) -> str:
    return Path(path).name


def _map_group_a_reason(reason_code: str) -> str:
    return _GROUP_A_REASON_MAP.get(reason_code, "other")


# ---------------------------------------------------------------------------
# Request & Scope Data Models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AccountAuthScope:
    """Credential-free account & factor authorization scope for offline cache verification.

    Never stores tickets, tokens, cookies, passwords, or download URLs.
    """

    account_scope: str | None = None
    authorized_factors: tuple[str, ...] = ()
    authorized_windows: Mapping[str, tuple[str | None, str | None]] = field(default_factory=dict)
    authorized_start: str | None = None
    authorized_end: str | None = None
    security_scope: str | None = None
    require_explicit_account_scope: bool = False

    def __post_init__(self) -> None:
        if self.account_scope is not None:
            object.__setattr__(self, "account_scope", validate_account_scope(self.account_scope, "account_scope"))
        if self.authorized_factors:
            norm_f = tuple(sorted({validate_factor_id(f) for f in self.authorized_factors}))
            object.__setattr__(self, "authorized_factors", norm_f)
        if self.authorized_windows:
            norm_w: dict[str, tuple[str | None, str | None]] = {}
            for fid, win in self.authorized_windows.items():
                vfid = validate_factor_id(fid)
                ws = iso_date(win[0]) if win[0] is not None else None
                we = iso_date(win[1]) if win[1] is not None else None
                if ws and we and ws > we:
                    raise DataContractError(f"Inverted authorized window for factor {vfid}: {ws} > {we}")
                norm_w[vfid] = (ws, we)
            object.__setattr__(self, "authorized_windows", norm_w)
        if self.authorized_start is not None:
            object.__setattr__(self, "authorized_start", iso_date(self.authorized_start))
        if self.authorized_end is not None:
            object.__setattr__(self, "authorized_end", iso_date(self.authorized_end))
        if self.authorized_start and self.authorized_end and self.authorized_start > self.authorized_end:
            raise DataContractError("AccountAuthScope authorized_start cannot exceed authorized_end")
        if self.security_scope is not None:
            if self.security_scope not in _sec_scope.SCOPES:
                raise DataContractError(
                    f"security_scope must be one of {_sec_scope.SCOPES}, got {self.security_scope!r}"
                )

    @property
    def has_catalog_authorization(self) -> bool:
        return bool(
            self.authorized_factors
            or self.authorized_windows
            or self.authorized_start is not None
            or self.authorized_end is not None
        )

    @classmethod
    def from_catalog(
        cls,
        catalog: FactorCatalog,
        *,
        account_scope: str | None = None,
        security_scope: str | None = None,
        require_explicit_account_scope: bool = False,
    ) -> "AccountAuthScope":
        windows = {
            fid: (entry.authorized_start, entry.authorized_end)
            for fid, entry in catalog.entries.items()
        }
        return cls(
            account_scope=account_scope,
            authorized_factors=catalog.factor_ids,
            authorized_windows=windows,
            security_scope=security_scope,
            require_explicit_account_scope=require_explicit_account_scope,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "account_scope_configured": self.account_scope is not None,
            "authorized_factor_count": len(self.authorized_factors),
            "authorized_start": self.authorized_start,
            "authorized_end": self.authorized_end,
            "security_scope": self.security_scope,
            "require_explicit_account_scope": self.require_explicit_account_scope,
            "has_catalog_authorization": self.has_catalog_authorization,
        }


@dataclass(frozen=True)
class CacheReuseRequest:
    """Validated request specifying exact cache reuse and statistical semantics requirements."""

    project: Path
    factors: tuple[str, ...]
    start: str
    end: str
    codes: tuple[str, ...] = ()
    target_codes: tuple[str, ...] = ()
    required_dates: tuple[str, ...] = ()
    as_of_date: str | None = None
    expected_version: str | None = None
    allow_unversioned_legacy: bool = True
    statistical_semantics: str = SEMANTICS_FULL_CROSS_SECTION
    exclusive_task: str = TASK_GENERAL
    auth_scope: AccountAuthScope | None = None
    expected_sha256: str | None = None
    expected_job_id: str | None = None
    allow_superset_trim: bool = True
    allow_partial_coverage: bool = True

    def __post_init__(self) -> None:
        canon_proj = _canonical_project_path(self.project)
        object.__setattr__(self, "project", canon_proj)

        if isinstance(self.factors, str) or not self.factors:
            raise DataContractError("CacheReuseRequest requires a non-empty sequence of factor IDs")
        clean_factors: list[str] = []
        seen_f: set[str] = set()
        for raw_f in self.factors:
            fid = validate_factor_id(raw_f)
            if fid not in seen_f:
                seen_f.add(fid)
                clean_factors.append(fid)
        object.__setattr__(self, "factors", tuple(clean_factors))

        s_iso = iso_date(self.start)
        e_iso = iso_date(self.end)
        if s_iso > e_iso:
            raise DataContractError(f"Request start ({s_iso}) cannot exceed end ({e_iso})")
        object.__setattr__(self, "start", s_iso)
        object.__setattr__(self, "end", e_iso)

        if self.as_of_date is not None:
            as_of_iso = iso_date(self.as_of_date)
            if e_iso > as_of_iso:
                raise DataContractError(f"Request end ({e_iso}) exceeds as_of_date ({as_of_iso}); lookahead refused")
            object.__setattr__(self, "as_of_date", as_of_iso)

        if self.required_dates:
            norm_rd = tuple(sorted({iso_date(d) for d in self.required_dates}))
            if norm_rd[0] < s_iso or norm_rd[-1] > e_iso:
                raise DataContractError("required_dates must all fall within [start, end]")
            object.__setattr__(self, "required_dates", norm_rd)

        if self.codes:
            if isinstance(self.codes, str):
                raise DataContractError("codes must be a sequence of stock codes, not a string")
            norm_codes = tuple(sorted({normalize_code(c) for c in self.codes}))
            if any(not is_a_share(c) for c in norm_codes):
                raise DataContractError("Request stock codes must be valid A-share codes")
            object.__setattr__(self, "codes", norm_codes)
        else:
            object.__setattr__(self, "codes", ())

        if self.target_codes:
            if isinstance(self.target_codes, str):
                raise DataContractError("target_codes must be a sequence of stock codes, not a string")
            norm_tc = tuple(sorted({normalize_code(c) for c in self.target_codes}))
            object.__setattr__(self, "target_codes", norm_tc)
        else:
            object.__setattr__(self, "target_codes", ())

        if self.expected_version is not None:
            object.__setattr__(self, "expected_version", validate_version_id(self.expected_version, "expected_version"))
        if self.expected_sha256 is not None:
            object.__setattr__(self, "expected_sha256", validate_sha256(self.expected_sha256, "expected_sha256"))
        if self.expected_job_id is not None:
            if not isinstance(self.expected_job_id, str) or len(self.expected_job_id) != 32 or not all(
                ch in "0123456789abcdef" for ch in self.expected_job_id
            ):
                raise DataContractError(f"Invalid expected_job_id: {self.expected_job_id!r}")

        if self.statistical_semantics not in VALID_STATISTICAL_SEMANTICS:
            raise DataContractError(f"Invalid statistical_semantics: {self.statistical_semantics!r}")
        if self.exclusive_task not in VALID_EXCLUSIVE_TASKS:
            raise DataContractError(f"Invalid exclusive_task: {self.exclusive_task!r}")

        # Enforce statistical_semantics <-> codes consistency
        if self.statistical_semantics == SEMANTICS_FULL_CROSS_SECTION and self.codes:
            raise DataContractError(
                "full_cross_section semantics requires codes=() (use target_codes for subject stocks)"
            )
        if self.statistical_semantics == SEMANTICS_POOL_CROSS_SECTION and not self.codes:
            raise DataContractError("pool_cross_section semantics requires non-empty codes")

        # Enforce exclusive task invariants
        if self.exclusive_task == TASK_DIAGNOSIS:
            if s_iso != e_iso:
                raise DataContractError("Exclusive diagnosis task requires a single date (start == end)")
            if self.codes:
                raise DataContractError("Exclusive diagnosis task requires authorized full cross-section (codes=())")
            if set(self.factors) != set(DIAGNOSIS_FACTORS):
                raise DataContractError(f"Exclusive diagnosis task requires exact 4 factors: {DIAGNOSIS_FACTORS}")
            object.__setattr__(self, "statistical_semantics", SEMANTICS_FULL_CROSS_SECTION)
            object.__setattr__(self, "allow_superset_trim", False)
        elif self.exclusive_task == TASK_SYNTHESIS:
            if s_iso != e_iso:
                raise DataContractError("Exclusive synthesis task requires a single date (start == end)")
            object.__setattr__(self, "allow_superset_trim", False)
        elif self.exclusive_task == TASK_RANKIC:
            if len(self.factors) != 1:
                raise DataContractError("Exclusive rankic task requires exactly 1 factor")
            object.__setattr__(self, "allow_superset_trim", False)
        elif self.exclusive_task == TASK_BACKTEST:
            if len(self.factors) != 1:
                raise DataContractError("Exclusive backtest task requires exactly 1 factor")
            if self.codes:
                raise DataContractError("Exclusive backtest task requires authorized full cross-section (codes=())")
            object.__setattr__(self, "statistical_semantics", SEMANTICS_FULL_CROSS_SECTION)
            object.__setattr__(self, "allow_superset_trim", False)

    @property
    def requires_full_cross_section(self) -> bool:
        return self.statistical_semantics == SEMANTICS_FULL_CROSS_SECTION or (
            self.statistical_semantics == SEMANTICS_PER_STOCK_SERIES and not self.codes
        )


# ---------------------------------------------------------------------------
# Evaluation, Trim, Gap & Plan Data Models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TrimSpec:
    """Exact safe local trimming specification for ``superset_trim`` hits."""

    trim_factors: bool
    keep_factors: tuple[str, ...]
    dropped_factors: tuple[str, ...]
    trim_dates: bool
    keep_start: str
    keep_end: str
    cache_start: str
    cache_end: str
    trim_codes: bool
    keep_codes: tuple[str, ...]
    from_full_cross_section: bool
    cache_code_count: int | None
    trim_security_scope: str | None
    denominator_safe: bool
    denominator_note: str

    def to_dict(self, *, include_codes: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "trim_factors": self.trim_factors,
            "keep_factors": list(self.keep_factors),
            "dropped_factors": list(self.dropped_factors),
            "trim_dates": self.trim_dates,
            "keep_start": self.keep_start,
            "keep_end": self.keep_end,
            "cache_start": self.cache_start,
            "cache_end": self.cache_end,
            "trim_codes": self.trim_codes,
            "keep_code_count": len(self.keep_codes),
            "from_full_cross_section": self.from_full_cross_section,
            "cache_code_count": self.cache_code_count,
            "trim_security_scope": self.trim_security_scope,
            "denominator_safe": self.denominator_safe,
            "denominator_note": self.denominator_note,
        }
        if include_codes:
            payload["keep_codes"] = list(self.keep_codes)
        return payload


@dataclass(frozen=True)
class CacheGap:
    """Structured uncovered data slice identified during cache reuse analysis."""

    gap_kind: str  # "missing_factors" | "missing_date_range" | "missing_codes" | "missing_slice"
    factors: tuple[str, ...] = ()
    start: str | None = None
    end: str | None = None
    codes: tuple[str, ...] = ()
    full_cross_section: bool = False
    reason: str = ""
    authorization_required: bool = False

    def to_dict(self, *, include_codes: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "gap_kind": self.gap_kind,
            "factors": list(self.factors),
            "start": self.start,
            "end": self.end,
            "code_count": len(self.codes),
            "full_cross_section": self.full_cross_section,
            "reason": self.reason,
            "authorization_required": self.authorization_required,
        }
        if include_codes and self.codes:
            payload["codes"] = list(self.codes)
        return payload

    def to_group_a_data_gap(self, *, index: int = 0) -> dict[str, Any]:
        kind_map = {
            "missing_factors": "missing_factor",
            "missing_date_range": "date_coverage_gap",
            "missing_codes": "missing_scope",
            "missing_slice": "date_coverage_gap",
        }
        gap_kind = kind_map.get(self.gap_kind, "other")
        resource = ",".join(self.factors) if self.factors else "factor_cache"
        missing_count: int | None = None
        if self.gap_kind == "missing_factors":
            missing_count = len(self.factors)
        elif self.gap_kind == "missing_codes":
            missing_count = len(self.codes)
        elif self.start and self.end:
            missing_count = _date_span_days(self.start, self.end)
        return {
            "gap_id": f"cache:{self.gap_kind}:{index}",
            "kind": gap_kind,
            "severity": "blocking",
            "resource": resource,
            "requested_scope": {
                "factors": list(self.factors),
                "start": self.start,
                "end": self.end,
                "full_cross_section": self.full_cross_section,
                "code_count": len(self.codes),
            },
            "available_scope": {},
            "missing_count": missing_count,
            "authorization_required": self.authorization_required,
            "remediation": "请通过已授权 MCP 导出补齐缺口数据，系统不会自动下载或静默缩窗。",
            "message": self.reason or f"本地缓存存在缺口：{self.gap_kind}",
        }


@dataclass(frozen=True)
class CandidateEvaluation:
    """Detailed 7-dimension evaluation of a single cached export against a request."""

    job_id: str
    filename: str
    sha256: str
    bytes: int
    data_version: str | None
    account_scope: str | None
    security_scope: str | None
    scope_kinds: tuple[str, ...]
    outcome: str
    reusable_without_fetch: bool
    requires_load_verification: bool
    sha256_verified: bool
    content_verified: bool
    authorization_state: str
    trim_spec: TrimSpec | None
    covered_factors: tuple[str, ...]
    missing_factors: tuple[str, ...]
    covered_date_range: tuple[str, str] | None
    missing_date_ranges: tuple[tuple[str, str], ...]
    covered_code_count: int | None
    missing_codes: tuple[str, ...]
    gaps: tuple[CacheGap, ...]
    rejection_codes: tuple[str, ...]
    rejection_reasons: tuple[str, ...]
    checks: Mapping[str, str]
    cache_start: str
    cache_end: str
    cache_full_cross_section: bool
    cache_factors: tuple[str, ...]

    def to_dict(self, *, include_codes: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "job_id": self.job_id,
            "filename": self.filename,
            "sha256": self.sha256,
            "bytes": self.bytes,
            "data_version": self.data_version,
            "account_scope_present": self.account_scope is not None,
            "security_scope": self.security_scope,
            "scope_kinds": list(self.scope_kinds),
            "outcome": self.outcome,
            "reusable_without_fetch": self.reusable_without_fetch,
            "requires_load_verification": self.requires_load_verification,
            "sha256_verified": self.sha256_verified,
            "content_verified": self.content_verified,
            "authorization_state": self.authorization_state,
            "trim_spec": self.trim_spec.to_dict(include_codes=include_codes) if self.trim_spec else None,
            "covered_factors": list(self.covered_factors),
            "missing_factors": list(self.missing_factors),
            "covered_date_range": (
                {"start": self.covered_date_range[0], "end": self.covered_date_range[1]}
                if self.covered_date_range
                else None
            ),
            "missing_date_ranges": [{"start": s, "end": e} for s, e in self.missing_date_ranges],
            "covered_code_count": self.covered_code_count,
            "missing_code_count": len(self.missing_codes),
            "gaps": [g.to_dict(include_codes=include_codes) for g in self.gaps],
            "rejection_codes": list(self.rejection_codes),
            "rejection_reasons": list(self.rejection_reasons),
            "checks": dict(self.checks),
            "cache_start": self.cache_start,
            "cache_end": self.cache_end,
            "cache_full_cross_section": self.cache_full_cross_section,
        }
        if include_codes and self.missing_codes:
            payload["missing_codes"] = list(self.missing_codes)
        return payload


@dataclass(frozen=True)
class CacheReusePlan:
    """Aggregate read-only cache reuse decision, gap inventory, and Group A/B adapters."""

    schema_version: str
    outcome: str
    decision: str  # Group A canonical: hit | partial_hit | miss | rejected | bypassed
    reusable_without_fetch: bool
    requires_load_verification: bool
    fast_scan_only: bool
    verified_sha256: bool
    content_verified: bool
    authorization_state: str  # verified | unknown | rejected
    requested_factors: tuple[str, ...]
    requested_start: str
    requested_end: str
    requested_full_cross_section: bool
    requested_code_count: int
    statistical_semantics: str
    exclusive_task: str
    expected_version: str | None
    resolved_version: str | None
    selected_candidates: tuple[CandidateEvaluation, ...]
    rejected_candidates: tuple[CandidateEvaluation, ...]
    unusable_cache_dirs: tuple[dict[str, Any], ...]
    covered_factors: tuple[str, ...]
    covered_start: str | None
    covered_end: str | None
    missing_factors: tuple[str, ...]
    missing_date_ranges: tuple[tuple[str, str], ...]
    missing_codes: tuple[str, ...]
    gaps: tuple[CacheGap, ...]
    rejection_codes: tuple[str, ...]
    warnings: tuple[str, ...]
    summary: str
    no_silent_window_shrink: bool = True
    network_requests_sent: int = 0
    cache_mutated: bool = False

    @property
    def hit(self) -> bool:
        return self.outcome in (OUTCOME_EXACT_HIT, OUTCOME_SUPERSET_TRIM)

    @property
    def planned_reusable(self) -> bool:
        """Whether local cache metadata/plan covers the request without network fetch (Phase-1 or Phase-2)."""
        return bool(self.reusable_without_fetch)

    @property
    def actually_reused(self) -> bool:
        """Whether local cache has completed full SHA-256 + actual load verification (Phase-2 only)."""
        return bool(self.reusable_without_fetch and self.verified_sha256 and self.content_verified)

    @property
    def reuse_stage(self) -> str:
        if self.actually_reused:
            return "verified_loaded"
        if self.reusable_without_fetch:
            return "planned_fast_scan" if self.fast_scan_only else "planned_sha256_checked"
        return "not_reusable"

    @property
    def preflight_status(self) -> str:
        if self.outcome in (OUTCOME_EXACT_HIT, OUTCOME_SUPERSET_TRIM):
            return "hit"
        if self.outcome == OUTCOME_PARTIAL_COVERAGE:
            return "partial"
        if self.decision == CACHE_DECISION_MISS:
            return "miss"
        return "invalid"

    def to_execution_status_summary(self) -> dict[str, Any]:
        """Return privacy-safe Group A v1.1 ``CacheReuseSummary`` dict (no raw host paths or stock lists).

        Explicitly distinguishes plan-usable (``planned_reusable=True, reused=False`` during fast scan)
        from actually reused (``actually_reused=True, reused=True`` only after Phase-2 load verification).
        """
        actually_reused = self.actually_reused
        planned_reusable = self.planned_reusable
        hits_list: list[dict[str, Any]] = []
        for cand in self.selected_candidates:
            hits_list.append(
                {
                    "cache_kind": "factor_export",
                    "resource": f"job:{cand.job_id}:{cand.filename}",
                    "fingerprint": cand.sha256,
                    "data_version": cand.data_version,
                    "scope_verified": True,
                    "planned_reusable": planned_reusable,
                    "reused": actually_reused,
                    "match_mode": cand.outcome,
                    "trim_applied": cand.trim_spec is not None,
                    "scope_kinds": list(cand.scope_kinds),
                }
            )

        misses_list: list[dict[str, Any]] = []
        if self.outcome == OUTCOME_PARTIAL_COVERAGE:
            for gap in self.gaps:
                misses_list.append(
                    {
                        "cache_kind": "factor_export",
                        "resource": ",".join(gap.factors) if gap.factors else "factor_cache",
                        "reason": "coverage_insufficient",
                        "authorization_required": gap.authorization_required,
                        "detail_code": gap.gap_kind,
                    }
                )
        elif self.outcome == OUTCOME_INCOMPATIBLE:
            if not self.rejected_candidates and not self.unusable_cache_dirs:
                misses_list.append(
                    {
                        "cache_kind": "factor_export",
                        "resource": ",".join(self.requested_factors),
                        "reason": "not_found",
                        "authorization_required": self.authorization_state == AUTH_STATE_REJECTED,
                        "detail_code": self.rejection_codes[0] if self.rejection_codes else REASON_NO_CACHE_FOUND,
                    }
                )
            else:
                for rej in self.rejected_candidates:
                    primary = rej.rejection_codes[0] if rej.rejection_codes else REASON_CORRUPT_CACHE
                    misses_list.append(
                        {
                            "cache_kind": "factor_export",
                            "resource": f"job:{rej.job_id}:{rej.filename}",
                            "reason": _map_group_a_reason(primary),
                            "authorization_required": primary in _AUTH_REQUIRED_REASONS,
                            "detail_code": primary,
                        }
                    )
                for bad in self.unusable_cache_dirs:
                    code = str(bad.get("reason_code") or REASON_CORRUPT_CACHE)
                    misses_list.append(
                        {
                            "cache_kind": "factor_export",
                            "resource": f"job:{bad.get('job_id', 'unknown')}",
                            "reason": _map_group_a_reason(code),
                            "authorization_required": code in _AUTH_REQUIRED_REASONS,
                            "detail_code": code,
                        }
                    )

        return {
            "schema_version": self.schema_version,
            "decision": self.decision,
            "status": self.decision,
            "reused": actually_reused,
            "hit": self.hit,
            "planned_reusable": planned_reusable,
            "actually_reused": actually_reused,
            "reuse_stage": self.reuse_stage,
            "verified_sha256": bool(self.verified_sha256),
            "data_version": self.resolved_version or self.expected_version,
            "covered_factors": list(self.covered_factors),
            "covered_start": self.covered_start,
            "covered_end": self.covered_end,
            "codes_count": self.requested_code_count,
            "missing_factors": list(self.missing_factors),
            "missing_ranges": [{"start": s, "end": e} for s, e in self.missing_date_ranges],
            "authorization_state": self.authorization_state,
            "hits": hits_list,
            "misses": misses_list,
            "warnings": list(self.warnings),
        }

    def to_data_gaps(self) -> list[dict[str, Any]]:
        """Convert uncovered slices and blocking rejections into Group A/B canonical ``DataGap`` dicts."""
        out: list[dict[str, Any]] = []
        for idx, gap in enumerate(self.gaps):
            out.append(gap.to_group_a_data_gap(index=idx))
        if self.outcome == OUTCOME_INCOMPATIBLE and not out:
            primary = self.rejection_codes[0] if self.rejection_codes else REASON_NO_CACHE_FOUND
            if primary in _AUTH_REQUIRED_REASONS:
                kind = "authorization_required"
            elif primary in (REASON_VERSION_MISMATCH, REASON_VERSION_UNKNOWN, REASON_VERSION_CONFLICT):
                kind = "version_mismatch"
            elif primary in (REASON_DIGEST_MISMATCH, REASON_CORRUPT_CACHE, REASON_NOT_READY):
                kind = "corrupt_data"
            elif primary in (
                REASON_MISSING_SCOPE_RECORD,
                REASON_EXCLUSIVE_TASK_MISMATCH,
                REASON_EXCLUSIVE_EXACT_REQUIRED,
                REASON_DENOMINATOR_FABRICATION,
                REASON_FULL_CROSS_SECTION_REQUIRED,
                REASON_STOCK_SCOPE_MISMATCH,
            ):
                kind = "missing_scope"
            elif primary in (REASON_DATE_MISMATCH, REASON_WRONG_TIME):
                kind = "date_coverage_gap"
            elif primary == REASON_FACTOR_MISMATCH:
                kind = "missing_factor"
            else:
                kind = "missing_dataset"
            out.append(
                {
                    "gap_id": f"cache:{primary}",
                    "kind": kind,
                    "severity": "blocking",
                    "resource": ",".join(self.requested_factors),
                    "requested_scope": {
                        "factors": list(self.requested_factors),
                        "start": self.requested_start,
                        "end": self.requested_end,
                        "full_cross_section": self.requested_full_cross_section,
                        "code_count": self.requested_code_count,
                        "exclusive_task": self.exclusive_task,
                    },
                    "available_scope": {
                        "covered_factors": list(self.covered_factors),
                        "covered_start": self.covered_start,
                        "covered_end": self.covered_end,
                    },
                    "missing_count": len(self.requested_factors),
                    "authorization_required": primary in _AUTH_REQUIRED_REASONS,
                    "remediation": "请按所需时间、因子、股票范围与任务契约准备已校验的本地导出，严禁改写或伪造缓存。",
                    "message": self.summary,
                }
            )
        return out

    def to_preflight_summary(self, *, include_codes: bool = False) -> dict[str, Any]:
        """Return Group B ``data_preflight.py`` compatible summary dict (also carries Group A v1.1 fields)."""
        base = self.to_execution_status_summary()
        cache_key = self.selected_candidates[0].job_id if self.selected_candidates else None
        payload: dict[str, Any] = {
            **base,
            "hit": self.hit,
            "status": self.preflight_status,
            "outcome": self.outcome,
            "cache_key": cache_key,
            "reusable_without_fetch": self.reusable_without_fetch,
            "planned_reusable": self.planned_reusable,
            "actually_reused": self.actually_reused,
            "reuse_stage": self.reuse_stage,
            "requires_load_verification": self.requires_load_verification,
            "fast_scan_only": self.fast_scan_only,
            "content_verified": self.content_verified,
            "authorization_state": self.authorization_state,
            "covered_factors": list(self.covered_factors),
            "covered_start": self.covered_start,
            "covered_end": self.covered_end,
            "requested_start": self.requested_start,
            "requested_end": self.requested_end,
            "full_cross_section": self.requested_full_cross_section,
            "requested_code_count": self.requested_code_count,
            "data_version": self.resolved_version or self.expected_version,
            "missing_factors": list(self.missing_factors),
            "missing_ranges": [{"start": s, "end": e} for s, e in self.missing_date_ranges],
            "missing_code_count": len(self.missing_codes),
            "rejection_codes": list(self.rejection_codes),
            "gaps": [g.to_dict(include_codes=include_codes) for g in self.gaps],
            "data_gaps": self.to_data_gaps(),
            "no_silent_window_shrink": self.no_silent_window_shrink,
            "network_requests_sent": self.network_requests_sent,
            "cache_mutated": self.cache_mutated,
            "summary": self.summary,
        }
        if include_codes:
            payload["missing_codes"] = list(self.missing_codes)
        return payload

    def to_dict(self, *, include_codes: bool = False) -> dict[str, Any]:
        """Full strict-JSON serializable representation combining Group A, B, and C fields."""
        payload = self.to_preflight_summary(include_codes=include_codes)
        payload.update(
            {
                "requested_factors": list(self.requested_factors),
                "statistical_semantics": self.statistical_semantics,
                "exclusive_task": self.exclusive_task,
                "expected_version": self.expected_version,
                "resolved_version": self.resolved_version,
                "selected_candidates": [c.to_dict(include_codes=include_codes) for c in self.selected_candidates],
                "rejected_candidates": [c.to_dict(include_codes=include_codes) for c in self.rejected_candidates],
                "unusable_cache_dirs": [dict(item) for item in self.unusable_cache_dirs],
            }
        )
        return payload

    def to_json(self, *, include_codes: bool = False) -> str:
        return json.dumps(self.to_dict(include_codes=include_codes), ensure_ascii=False, allow_nan=False)


@dataclass(frozen=True)
class VerifiedCacheLoadResult:
    """Result of Phase-2 full SHA-256 + content verification and safe superset trimming."""

    plan: CacheReusePlan
    dataframe: pd.DataFrame
    verified_exports: tuple[CachedFactorExport, ...]
    load_audit: dict[str, Any]
    provenance: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class MethodCacheReuseReport:
    """Per-method executable vs blocked cache reuse report (never shrinks windows or hides blocked methods)."""

    schema_version: str
    methods: Mapping[str, CacheReusePlan]
    executable_methods: tuple[str, ...]
    blocked_methods: tuple[str, ...]
    overall_decision: str
    no_silent_window_shrink: bool = True

    def to_dict(self, *, include_codes: bool = False) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "overall_decision": self.overall_decision,
            "executable_methods": list(self.executable_methods),
            "blocked_methods": list(self.blocked_methods),
            "no_silent_window_shrink": self.no_silent_window_shrink,
            "by_method": {
                name: {
                    "executable": plan.reusable_without_fetch,
                    "blocked": not plan.reusable_without_fetch,
                    "outcome": plan.outcome,
                    "decision": plan.decision,
                    "authorization_state": plan.authorization_state,
                    "requested_start": plan.requested_start,
                    "requested_end": plan.requested_end,
                    "covered_start": plan.covered_start,
                    "covered_end": plan.covered_end,
                    "missing_factors": list(plan.missing_factors),
                    "missing_ranges": [{"start": s, "end": e} for s, e in plan.missing_date_ranges],
                    "rejection_codes": list(plan.rejection_codes),
                    "plan": plan.to_dict(include_codes=include_codes),
                }
                for name, plan in self.methods.items()
            },
        }


# ---------------------------------------------------------------------------
# Single-Candidate 7-Dimension Evaluator
# ---------------------------------------------------------------------------


def _resolve_candidate_project_root(candidate: CachedFactorExport) -> Path | None:
    if candidate.project_root is not None:
        try:
            return Path(candidate.project_root).expanduser().resolve()
        except OSError:
            return None
    try:
        located = locate_managed_factor_cache(candidate.path)
    except DataContractError:
        return None
    if located is not None:
        try:
            return located[0].resolve()
        except OSError:
            return None
    return None


def _evaluate_auth_scope(
    candidate: CachedFactorExport,
    request: CacheReuseRequest,
) -> tuple[str, str, list[str], list[str], str | None]:
    """Evaluate account & authorization scope without ever allowing unknown auth for cross-account reuse.

    Returns ``(check_verdict, authorization_state, rejection_codes, rejection_reasons, trim_security_scope)``.
    """
    auth = request.auth_scope
    req_acc = auth.account_scope if auth is not None else None
    cand_acc = candidate.account_scope
    rej_codes: list[str] = []
    rej_reasons: list[str] = []
    trim_sec_scope: str | None = None

    # 1. Account identity isolation: NEVER treat unknown account as allowing cross-account reuse
    # Privacy: never interpolate raw account_scope identifiers into rejection messages.
    if req_acc is not None:
        if cand_acc is None:
            rej_codes.append(REASON_ACCOUNT_SCOPE_UNKNOWN)
            rej_reasons.append("缓存缺少账户授权作用域声明，拒绝按未知授权跨账号复用")
        elif cand_acc != req_acc:
            rej_codes.append(REASON_ACCOUNT_SCOPE_MISMATCH)
            rej_reasons.append("缓存账户作用域与当前请求作用域不一致，拒绝跨账号复用")
    else:
        if cand_acc is not None:
            rej_codes.append(REASON_ACCOUNT_SCOPE_UNKNOWN)
            rej_reasons.append("缓存绑定了显式账户作用域，但当前离线请求账户作用域未知，拒绝跨账号复用")
        elif auth is not None and auth.require_explicit_account_scope:
            rej_codes.append(REASON_ACCOUNT_SCOPE_UNKNOWN)
            rej_reasons.append("请求要求显式账户作用域匹配，但离线账户与缓存作用域均未知，拒绝复用")

    # 2. Factor & date authorization catalog check (if supplied)
    if auth is not None:
        if auth.authorized_factors:
            unauth = [f for f in request.factors if f not in auth.authorized_factors]
            if unauth:
                rej_codes.append(REASON_UNAUTHORIZED_FACTOR)
                rej_reasons.append(f"请求因子不在已授权目录中：{', '.join(unauth)}")
        for fid in request.factors:
            win = auth.authorized_windows.get(fid)
            win_start = win[0] if win is not None else auth.authorized_start
            win_end = win[1] if win is not None else auth.authorized_end
            if win_start is not None and request.start < win_start:
                rej_codes.append(REASON_UNAUTHORIZED_WINDOW)
                rej_reasons.append(f"因子 {fid} 请求起始日 {request.start} 早于授权起始日 {win_start}")
                break
            if win_end is not None and request.end > win_end:
                rej_codes.append(REASON_UNAUTHORIZED_WINDOW)
                rej_reasons.append(f"因子 {fid} 请求结束日 {request.end} 晚于授权截止日 {win_end}")
                break

        # 3. Security scope compatibility (ordinary_a vs authorized_a_cdr)
        req_sec = auth.security_scope
        cand_sec = candidate.security_scope
        if req_sec is not None and cand_sec is not None and req_sec != cand_sec:
            if (
                req_sec == "ordinary_a"
                and cand_sec == "authorized_a_cdr"
                and request.allow_superset_trim
                and request.exclusive_task == TASK_GENERAL
            ):
                trim_sec_scope = "ordinary_a"
            else:
                rej_codes.append(REASON_SECURITY_SCOPE_MISMATCH)
                rej_reasons.append(
                    f"证券代码范围不兼容：缓存为 {cand_sec!r}，请求为 {req_sec!r}"
                )

    if rej_codes:
        return "fail", AUTH_STATE_REJECTED, rej_codes, rej_reasons, None

    if auth is not None and auth.has_catalog_authorization and (req_acc is not None or not auth.require_explicit_account_scope):
        if req_acc is not None:
            return "pass", AUTH_STATE_VERIFIED, [], [], trim_sec_scope
        # Catalog was explicitly verified offline, but account identity itself was not specified
        return "pass_unknown_offline", AUTH_STATE_UNKNOWN, [], [], trim_sec_scope

    if req_acc is not None and cand_acc == req_acc:
        # Account scope matched, but without catalog proof online factor auth remains offline unknown
        return "pass_unknown_offline", AUTH_STATE_UNKNOWN, [], [], trim_sec_scope

    return "pass_unknown_offline", AUTH_STATE_UNKNOWN, [], [], trim_sec_scope


def _evaluate_exclusive_task(
    candidate: CachedFactorExport,
    request: CacheReuseRequest,
) -> tuple[str, list[str], list[str]]:
    """Enforce exclusive task contracts (diagnosis / synthesis / rankic / backtest)."""
    task = request.exclusive_task
    if task == TASK_GENERAL:
        return "pass", [], []

    kinds = candidate.all_scope_kinds
    rej_codes: list[str] = []
    rej_reasons: list[str] = []

    if task == TASK_DIAGNOSIS:
        if "diagnosis" not in kinds:
            rej_codes.append(REASON_EXCLUSIVE_TASK_MISMATCH)
            rej_reasons.append("个股诊断专属任务需要已核对的 .xyquant-diagnosis-scope.json 范围标记")
        if not candidate.is_full_cross_section:
            rej_codes.append(REASON_DENOMINATOR_FABRICATION)
            rej_reasons.append("个股诊断必须使用无代码过滤的授权全截面缓存，禁止以子池缓存伪造分母")
        if candidate.path.suffix.lower() != ".zip" or candidate.bytes > MAX_DIAGNOSIS_BYTES:
            rej_codes.append(REASON_EXCLUSIVE_TASK_MISMATCH)
            rej_reasons.append("个股诊断缓存必须为不超过 16 MiB 的同日四因子 ZIP")
        if candidate.start != request.start or candidate.end != request.end:
            rej_codes.append(REASON_EXCLUSIVE_EXACT_REQUIRED)
            rej_reasons.append(
                f"个股诊断要求同日精确匹配 {request.start}，缓存范围为 {candidate.start}..{candidate.end}"
            )
        if set(candidate.factors) != set(DIAGNOSIS_FACTORS):
            rej_codes.append(REASON_EXCLUSIVE_EXACT_REQUIRED)
            rej_reasons.append("个股诊断缓存因子集合必须精确为 4 个固定诊断因子")

    elif task == TASK_SYNTHESIS:
        if "synthesis" not in kinds:
            rej_codes.append(REASON_EXCLUSIVE_TASK_MISMATCH)
            rej_reasons.append("单日多因子合成专属任务需要已核对的 .xyquant-synthesis-scope.json 范围标记")
        if candidate.path.suffix.lower() != ".zip" or candidate.bytes > MAX_SYNTHESIS_BYTES:
            rej_codes.append(REASON_EXCLUSIVE_TASK_MISMATCH)
            rej_reasons.append("单日多因子合成缓存必须为不超过 32 MiB 的 ZIP")
        if candidate.start != request.start or candidate.end != request.end:
            rej_codes.append(REASON_EXCLUSIVE_EXACT_REQUIRED)
            rej_reasons.append(
                f"单日多因子合成要求精确单日 {request.start}，缓存范围为 {candidate.start}..{candidate.end}"
            )
        if set(candidate.factors) != set(request.factors):
            rej_codes.append(REASON_EXCLUSIVE_EXACT_REQUIRED)
            rej_reasons.append("单日多因子合成要求因子集合完全一致")
        if candidate.codes != request.codes:
            if not request.codes and candidate.codes:
                rej_codes.append(REASON_DENOMINATOR_FABRICATION)
                rej_reasons.append("全截面合成拒绝使用股票子池缓存伪造分母")
            else:
                rej_codes.append(REASON_EXCLUSIVE_EXACT_REQUIRED)
                rej_reasons.append("单日多因子合成要求股票范围与专属缓存完全一致")

    elif task == TASK_RANKIC:
        if "rankic" not in kinds:
            rej_codes.append(REASON_EXCLUSIVE_TASK_MISMATCH)
            rej_reasons.append("RankIC 专属任务需要已核对的 .xyquant-rankic-scope.json 范围标记")
        if len(candidate.factors) != 1 or candidate.factors[0] != request.factors[0]:
            rej_codes.append(REASON_EXCLUSIVE_EXACT_REQUIRED)
            rej_reasons.append("RankIC 专属缓存必须为精确匹配的单因子导出")
        if candidate.start != request.start or candidate.end != request.end:
            rej_codes.append(REASON_EXCLUSIVE_EXACT_REQUIRED)
            rej_reasons.append(
                f"RankIC 专属缓存要求起止日精确匹配 {request.start}..{request.end}，缓存为 {candidate.start}..{candidate.end}"
            )
        if candidate.codes != request.codes:
            if not request.codes and candidate.codes:
                rej_codes.append(REASON_DENOMINATOR_FABRICATION)
                rej_reasons.append("全市场 RankIC 拒绝使用股票子池缓存伪造分母")
            else:
                rej_codes.append(REASON_EXCLUSIVE_EXACT_REQUIRED)
                rej_reasons.append("RankIC 专属缓存要求股票池完全一致")

    elif task == TASK_BACKTEST:
        if "rankic" not in kinds:
            rej_codes.append(REASON_EXCLUSIVE_TASK_MISMATCH)
            rej_reasons.append("回测批量因子专属任务需要已核对的单因子全截面 .xyquant-rankic-scope.json 缓存")
        if not candidate.is_full_cross_section:
            rej_codes.append(REASON_DENOMINATOR_FABRICATION)
            rej_reasons.append("回测批量因子仅接收授权全截面缓存，拒绝子池缓存")
        if len(candidate.factors) != 1 or candidate.factors[0] != request.factors[0]:
            rej_codes.append(REASON_EXCLUSIVE_EXACT_REQUIRED)
            rej_reasons.append("回测批量因子缓存必须精确匹配单个请求因子")
        if candidate.start != request.start or candidate.end != request.end:
            rej_codes.append(REASON_EXCLUSIVE_EXACT_REQUIRED)
            rej_reasons.append("回测批量因子缓存必须精确匹配请求起止日")

    if rej_codes:
        return "fail", rej_codes, rej_reasons
    return "pass", [], []


def evaluate_cached_export(
    candidate: CachedFactorExport,
    request: CacheReuseRequest,
    *,
    project_root: Path | None = None,
) -> CandidateEvaluation:
    """Evaluate a single cached export across all 7 dimensions without touching disk or network."""
    checks: dict[str, str] = {}
    rej_codes: list[str] = []
    rej_reasons: list[str] = []

    def add_rej(code: str, reason: str) -> None:
        if code not in rej_codes:
            rej_codes.append(code)
        if reason not in rej_reasons:
            rej_reasons.append(reason)

    # 1. Project isolation (anti-cross-project)
    cand_root = project_root.resolve() if project_root is not None else _resolve_candidate_project_root(candidate)
    if cand_root is None or cand_root != request.project:
        checks["project_isolation"] = "fail"
        add_rej(REASON_CROSS_PROJECT, "缓存不属于当前项目隔离目录，拒绝跨项目复用")
    else:
        checks["project_isolation"] = "pass"

    # 2. Account & authorization scope
    auth_check, auth_state, auth_codes, auth_reasons, trim_sec_scope = _evaluate_auth_scope(candidate, request)
    checks["account_auth_scope"] = auth_check
    for c, r in zip(auth_codes, auth_reasons):
        add_rej(c, r)

    # 3. Data version isolation (anti-cross-version)
    if request.expected_version is not None:
        if candidate.data_version is None:
            checks["data_version"] = "fail"
            add_rej(
                REASON_VERSION_UNKNOWN,
                f"请求锁定版本 {request.expected_version!r}，但缓存版本未知，拒绝跨版本复用",
            )
        elif candidate.data_version != request.expected_version:
            checks["data_version"] = "fail"
            add_rej(
                REASON_VERSION_MISMATCH,
                f"缓存版本 {candidate.data_version!r} 与请求版本 {request.expected_version!r} 不一致，拒绝跨版本复用",
            )
        else:
            checks["data_version"] = "pass"
    else:
        if candidate.data_version is None and not request.allow_unversioned_legacy:
            checks["data_version"] = "fail"
            add_rej(REASON_VERSION_UNKNOWN, "缓存缺少版本声明且当前请求禁止复用无版本缓存")
        else:
            checks["data_version"] = "pass"

    # 4. Pinned job_id / digest
    digest_fail = False
    if request.expected_job_id is not None and candidate.job_id != request.expected_job_id:
        add_rej(REASON_JOB_ID_MISMATCH, f"缓存任务编号 {candidate.job_id} 与指定任务 {request.expected_job_id} 不符")
        digest_fail = True
    if request.expected_sha256 is not None and candidate.sha256 != request.expected_sha256:
        add_rej(REASON_DIGEST_MISMATCH, "缓存摘要与指定 SHA-256 不一致")
        digest_fail = True
    if digest_fail:
        checks["digest"] = "fail"
    else:
        checks["digest"] = "verified" if candidate.sha256_verified else "fast_scan_pending"

    # 5. Dates (anti-wrong-time, never silently shrink requested window)
    if candidate.start > candidate.end:
        checks["dates"] = "fail"
        add_rej(REASON_WRONG_TIME, "缓存起止日期倒置")
        covered_date_range: tuple[str, str] | None = None
        missing_date_ranges: tuple[tuple[str, str], ...] = ((request.start, request.end),)
        date_status = "fail"
    elif request.as_of_date is not None and candidate.start > request.as_of_date:
        checks["dates"] = "fail"
        add_rej(REASON_WRONG_TIME, f"缓存起始日 {candidate.start} 晚于观察截止日 {request.as_of_date}")
        covered_date_range = None
        missing_date_ranges = ((request.start, request.end),)
        date_status = "fail"
    else:
        ov_start = max(request.start, candidate.start)
        ov_end = min(request.end, candidate.end)
        if ov_start > ov_end:
            checks["dates"] = "fail"
            add_rej(
                REASON_DATE_MISMATCH,
                f"缓存日期 {candidate.start}..{candidate.end} 与请求日期 {request.start}..{request.end} 无交集",
            )
            covered_date_range = None
            missing_date_ranges = ((request.start, request.end),)
            date_status = "fail"
        elif candidate.start == request.start and candidate.end == request.end:
            checks["dates"] = "exact"
            covered_date_range = (request.start, request.end)
            missing_date_ranges = ()
            date_status = "exact"
        elif candidate.start <= request.start and candidate.end >= request.end:
            checks["dates"] = "superset"
            covered_date_range = (request.start, request.end)
            missing_date_ranges = ()
            date_status = "superset"
        else:
            checks["dates"] = "partial"
            covered_date_range = (ov_start, ov_end)
            missing_date_ranges = _subtract_date_range(request.start, request.end, [(ov_start, ov_end)])
            date_status = "partial"

    # 6. Factors
    req_f_set = set(request.factors)
    cand_f_set = set(candidate.factors)
    cov_f = tuple(f for f in request.factors if f in cand_f_set)
    miss_f = tuple(f for f in request.factors if f not in cand_f_set)
    if not cov_f:
        checks["factors"] = "fail"
        add_rej(REASON_FACTOR_MISMATCH, "缓存不包含任何请求因子")
        factor_status = "fail"
    elif not miss_f and cand_f_set == req_f_set:
        checks["factors"] = "exact"
        factor_status = "exact"
    elif not miss_f:
        checks["factors"] = "superset"
        factor_status = "superset"
    else:
        checks["factors"] = "partial"
        factor_status = "partial"

    # 7. Stock scope & statistical semantics (anti-denominator-fabrication)
    missing_codes: tuple[str, ...] = ()
    covered_code_count: int | None = None
    denominator_safe = True
    denominator_note = "exact_scope"
    stock_status = "exact"

    if request.requires_full_cross_section:
        if candidate.is_full_cross_section:
            checks["stock_scope"] = "exact"
            checks["statistical_semantics"] = "pass"
            covered_code_count = None
            denominator_note = "authorized_full_cross_section_preserved"
            stock_status = "exact"
        else:
            checks["stock_scope"] = "fail"
            checks["statistical_semantics"] = "fail"
            denominator_safe = False
            denominator_note = "blocked_filtered_cache_for_full_cross_section"
            stock_status = "fail"
            add_rej(
                REASON_DENOMINATOR_FABRICATION,
                f"请求需要授权全截面分母，缓存仅为 {len(candidate.codes)} 只股票子池，严禁伪造分母",
            )
            add_rej(REASON_FULL_CROSS_SECTION_REQUIRED, "子池缓存不能满足全截面请求")
    else:
        # Request has explicit non-empty codes (pool_cross_section or per_stock_series)
        req_c_set = set(request.codes)
        if candidate.is_full_cross_section:
            checks["stock_scope"] = "superset"
            checks["statistical_semantics"] = "pass"
            covered_code_count = len(request.codes)
            denominator_safe = True
            denominator_note = (
                "full_cross_section_safely_trimmed_to_requested_pool"
                if request.statistical_semantics == SEMANTICS_POOL_CROSS_SECTION
                else "full_cross_section_safely_trimmed_to_requested_stocks"
            )
            stock_status = "superset"
        else:
            cand_c_set = set(candidate.codes)
            cov_c = req_c_set & cand_c_set
            miss_c = tuple(sorted(req_c_set - cand_c_set))
            if not cov_c:
                checks["stock_scope"] = "fail"
                checks["statistical_semantics"] = "fail"
                covered_code_count = 0
                missing_codes = request.codes
                denominator_safe = False
                stock_status = "fail"
                add_rej(REASON_STOCK_SCOPE_MISMATCH, "缓存股票范围与请求股票池无交集")
            elif not miss_c and cand_c_set == req_c_set:
                checks["stock_scope"] = "exact"
                checks["statistical_semantics"] = "pass"
                covered_code_count = len(request.codes)
                denominator_note = "exact_pool_match"
                stock_status = "exact"
            elif not miss_c:
                checks["stock_scope"] = "superset"
                checks["statistical_semantics"] = "pass"
                covered_code_count = len(request.codes)
                denominator_note = "filtered_superset_safely_trimmed_to_requested_pool"
                stock_status = "superset"
            else:
                checks["stock_scope"] = "partial"
                checks["statistical_semantics"] = (
                    "partial_denominator_incomplete"
                    if request.statistical_semantics == SEMANTICS_POOL_CROSS_SECTION
                    else "pass"
                )
                covered_code_count = len(cov_c)
                missing_codes = miss_c
                denominator_safe = False
                denominator_note = "incomplete_pool_cannot_fabricate_denominator"
                stock_status = "partial"

    # 8. Exclusive task contract
    task_check, task_codes, task_reasons = _evaluate_exclusive_task(candidate, request)
    checks["exclusive_task"] = task_check
    for c, r in zip(task_codes, task_reasons):
        add_rej(c, r)

    # Determine final single-candidate outcome
    needs_trim = (
        date_status == "superset"
        or factor_status == "superset"
        or stock_status == "superset"
        or trim_sec_scope is not None
    )
    has_partial = (
        date_status == "partial"
        or factor_status == "partial"
        or stock_status == "partial"
    )

    gaps: list[CacheGap] = []
    trim_spec: TrimSpec | None = None

    if rej_codes:
        outcome = OUTCOME_INCOMPATIBLE
        reusable = False
    elif has_partial:
        if not request.allow_partial_coverage or request.exclusive_task != TASK_GENERAL:
            outcome = OUTCOME_INCOMPATIBLE
            reusable = False
            if miss_f:
                add_rej(REASON_FACTOR_MISMATCH, f"缓存缺少必需因子：{', '.join(miss_f)}")
            if missing_date_ranges:
                add_rej(REASON_DATE_MISMATCH, "缓存日期未完整覆盖请求区间，拒绝静默缩期")
            if missing_codes:
                add_rej(REASON_STOCK_SCOPE_MISMATCH, f"缓存缺少 {len(missing_codes)} 只请求股票")
        else:
            outcome = OUTCOME_PARTIAL_COVERAGE
            reusable = False
            if miss_f:
                gaps.append(
                    CacheGap(
                        gap_kind="missing_factors",
                        factors=miss_f,
                        start=request.start,
                        end=request.end,
                        codes=request.codes,
                        full_cross_section=request.requires_full_cross_section,
                        reason=f"缓存缺少因子：{', '.join(miss_f)}",
                    )
                )
            for ms, me in missing_date_ranges:
                gaps.append(
                    CacheGap(
                        gap_kind="missing_date_range",
                        factors=cov_f,
                        start=ms,
                        end=me,
                        codes=request.codes,
                        full_cross_section=request.requires_full_cross_section,
                        reason=f"缓存缺少日期区间 {ms}..{me}（严禁静默缩期）",
                    )
                )
            if missing_codes:
                gaps.append(
                    CacheGap(
                        gap_kind="missing_codes",
                        factors=cov_f,
                        start=covered_date_range[0] if covered_date_range else request.start,
                        end=covered_date_range[1] if covered_date_range else request.end,
                        codes=missing_codes,
                        full_cross_section=False,
                        reason=f"缓存缺少 {len(missing_codes)} 只请求股票，不可用残缺子集伪造股票池分母",
                    )
                )
    elif needs_trim:
        if not request.allow_superset_trim:
            outcome = OUTCOME_INCOMPATIBLE
            reusable = False
            add_rej(REASON_SUPERSET_TRIM_FORBIDDEN, "当前请求禁止超集裁剪，要求精确匹配缓存")
        else:
            outcome = OUTCOME_SUPERSET_TRIM
            reusable = True
            trim_spec = TrimSpec(
                trim_factors=(factor_status == "superset"),
                keep_factors=request.factors,
                dropped_factors=tuple(sorted(cand_f_set - req_f_set)),
                trim_dates=(date_status == "superset"),
                keep_start=request.start,
                keep_end=request.end,
                cache_start=candidate.start,
                cache_end=candidate.end,
                trim_codes=(stock_status == "superset"),
                keep_codes=request.codes,
                from_full_cross_section=candidate.is_full_cross_section and bool(request.codes),
                cache_code_count=None if candidate.is_full_cross_section else len(candidate.codes),
                trim_security_scope=trim_sec_scope,
                denominator_safe=denominator_safe,
                denominator_note=denominator_note,
            )
    else:
        outcome = OUTCOME_EXACT_HIT
        reusable = True

    return CandidateEvaluation(
        job_id=candidate.job_id,
        filename=candidate.filename,
        sha256=candidate.sha256,
        bytes=candidate.bytes,
        data_version=candidate.data_version,
        account_scope=candidate.account_scope,
        security_scope=candidate.security_scope,
        scope_kinds=candidate.all_scope_kinds,
        outcome=outcome,
        reusable_without_fetch=reusable,
        requires_load_verification=not candidate.sha256_verified,
        sha256_verified=candidate.sha256_verified,
        content_verified=False,
        authorization_state=auth_state,
        trim_spec=trim_spec,
        covered_factors=cov_f,
        missing_factors=miss_f,
        covered_date_range=covered_date_range,
        missing_date_ranges=missing_date_ranges,
        covered_code_count=covered_code_count,
        missing_codes=missing_codes,
        gaps=tuple(gaps),
        rejection_codes=tuple(rej_codes),
        rejection_reasons=tuple(rej_reasons),
        checks=checks,
        cache_start=candidate.start,
        cache_end=candidate.end,
        cache_full_cross_section=candidate.is_full_cross_section,
        cache_factors=candidate.factors,
    )


# ---------------------------------------------------------------------------
# Aggregate Cache Reuse Planner (Phase 1 Fast Scan or Verified Scan)
# ---------------------------------------------------------------------------


def _superset_rank_key(ev: CandidateEvaluation) -> tuple[int, int, int, int, str]:
    ts = ev.trim_spec
    dropped_f = len(ts.dropped_factors) if ts else 0
    extra_days = (
        _date_span_days(ev.cache_start, ev.cache_end) - _date_span_days(ts.keep_start, ts.keep_end)
        if ts
        else 0
    )
    from_full = 1 if (ts and ts.from_full_cross_section) else 0
    unversioned_penalty = 0 if ev.data_version is not None else 1
    return (unversioned_penalty, dropped_f, extra_days, from_full, ev.job_id)


def _compose_partial_candidates(
    partials: Sequence[CandidateEvaluation],
    request: CacheReuseRequest,
) -> tuple[list[CandidateEvaluation], list[CacheGap], list[str], tuple[str, ...], tuple[tuple[str, str], ...], tuple[str, ...], str | None]:
    """Safely compose partial candidates sharing a single consistent version & account_scope.

    Never mixes conflicting versions or account scopes, never shrinks requested windows,
    and never fabricates a full cross-section or pool denominator from partial stock lists.
    """
    # Filter to candidates that cover ALL requested stocks (for pool/full cross-section safety),
    # or if none cover all stocks, keep best partial stock candidate to report gaps honestly.
    full_stock_partials = [p for p in partials if not p.missing_codes]
    pool_to_group = full_stock_partials if full_stock_partials else list(partials)

    # Group by (data_version, account_scope) to strictly prevent cross-version/cross-account mixing
    groups: dict[tuple[str | None, str | None], list[CandidateEvaluation]] = {}
    for item in pool_to_group:
        key = (item.data_version, item.account_scope)
        groups.setdefault(key, []).append(item)

    best_group_result = None
    best_score = (-1, -1, -1)

    for (ver, _acc), members in sorted(groups.items(), key=lambda kv: (kv[0][0] is None, kv[0][0] or "", kv[0][1] or "")):
        # Greedy deterministic set cover over (factor, uncovered_date_ranges)
        remaining_by_factor: dict[str, tuple[tuple[str, str], ...]] = {
            fid: ((request.start, request.end),) for fid in request.factors
        }
        chosen: list[CandidateEvaluation] = []
        used_ids: set[str] = set()

        while True:
            best_cand: CandidateEvaluation | None = None
            best_gain = 0
            for cand in sorted(members, key=lambda c: c.job_id):
                if cand.job_id in used_ids or cand.covered_date_range is None:
                    continue
                gain = 0
                c_start, c_end = cand.covered_date_range
                for fid in cand.covered_factors:
                    for rs, re_ in remaining_by_factor.get(fid, ()):
                        os_ = max(rs, c_start)
                        oe_ = min(re_, c_end)
                        if os_ <= oe_:
                            gain += _date_span_days(os_, oe_)
                if gain > best_gain:
                    best_gain = gain
                    best_cand = cand
            if best_cand is None or best_gain == 0:
                break
            chosen.append(best_cand)
            used_ids.add(best_cand.job_id)
            c_start, c_end = best_cand.covered_date_range  # type: ignore[misc]
            for fid in best_cand.covered_factors:
                cur_rem = remaining_by_factor.get(fid, ())
                new_rem: list[tuple[str, str]] = []
                for rs, re_ in cur_rem:
                    new_rem.extend(_subtract_date_range(rs, re_, [(c_start, c_end)]))
                remaining_by_factor[fid] = tuple(new_rem)

        # Compute covered vs uncovered summary
        total_req_days = _date_span_days(request.start, request.end) * len(request.factors)
        uncovered_days = sum(
            _date_span_days(rs, re_)
            for ranges in remaining_by_factor.values()
            for rs, re_ in ranges
        )
        covered_days = total_req_days - uncovered_days
        has_all_stocks = all(not c.missing_codes for c in chosen)
        score = (1 if (uncovered_days == 0 and has_all_stocks) else 0, 1 if has_all_stocks else 0, covered_days)
        if score > best_score:
            best_score = score
            best_group_result = (chosen, remaining_by_factor, ver, has_all_stocks)

    if best_group_result is None:
        return [], [], [], request.factors, ((request.start, request.end),), request.codes, None

    chosen, remaining_by_factor, resolved_ver, has_all_stocks = best_group_result
    gaps: list[CacheGap] = []
    covered_factors_set: set[str] = set()
    for c in chosen:
        covered_factors_set.update(c.covered_factors)
    completely_missing_factors = tuple(f for f in request.factors if f not in covered_factors_set)

    if completely_missing_factors:
        gaps.append(
            CacheGap(
                gap_kind="missing_factors",
                factors=completely_missing_factors,
                start=request.start,
                end=request.end,
                codes=request.codes,
                full_cross_section=request.requires_full_cross_section,
                reason=f"本地缓存缺少因子：{', '.join(completely_missing_factors)}",
            )
        )

    # Group uncovered date ranges for partially covered factors
    range_to_factors: dict[tuple[str, str], list[str]] = {}
    all_missing_ranges: list[tuple[str, str]] = []
    for fid in request.factors:
        if fid in completely_missing_factors:
            continue
        for rs, re_ in remaining_by_factor.get(fid, ()):
            range_to_factors.setdefault((rs, re_), []).append(fid)
            all_missing_ranges.append((rs, re_))

    for (rs, re_), fids in sorted(range_to_factors.items()):
        gaps.append(
            CacheGap(
                gap_kind="missing_date_range",
                factors=tuple(fids),
                start=rs,
                end=re_,
                codes=request.codes,
                full_cross_section=request.requires_full_cross_section,
                reason=f"因子 {', '.join(fids)} 缺少日期区间 {rs}..{re_}（严禁静默缩期）",
            )
        )

    missing_codes: tuple[str, ...] = ()
    if not has_all_stocks and chosen:
        # Intersect missing codes across chosen? Actually if chosen didn't cover all stocks, report union of uncovered stocks
        covered_any: set[str] = set()
        for c in chosen:
            covered_any |= (set(request.codes) - set(c.missing_codes))
        missing_codes = tuple(sorted(set(request.codes) - covered_any))
        if missing_codes:
            gaps.append(
                CacheGap(
                    gap_kind="missing_codes",
                    factors=tuple(f for f in request.factors if f in covered_factors_set),
                    start=request.start,
                    end=request.end,
                    codes=missing_codes,
                    full_cross_section=False,
                    reason=f"本地缓存缺少 {len(missing_codes)} 只请求股票，不可伪造股票池分母",
                )
            )

    warnings: list[str] = []
    if len(groups) > 1:
        warnings.append("检测到多个不同版本或作用域的局部缓存，已按单一一致版本分组，拒绝跨版本混拼")

    merged_missing_ranges = _merge_date_ranges(all_missing_ranges)
    return (
        chosen,
        gaps,
        warnings,
        completely_missing_factors,
        merged_missing_ranges,
        missing_codes,
        resolved_ver,
    )


def plan_cache_reuse(
    request: CacheReuseRequest,
    *,
    verify_sha256: bool = False,
    extra_candidates: Sequence[CachedFactorExport] | None = None,
) -> CacheReusePlan:
    """Scan local managed cache read-only and classify reuse decision + exact gaps.

    - ``verify_sha256=False`` (default): fast metadata scan; marks ``fast_scan_only=True``
      and ``requires_load_verification=True``. Caller MUST call ``verify_and_load_cache_reuse``
      before computing on any fast-scan hit.
    - ``verify_sha256=True``: verifies SHA-256 and archive structure during scan (still
      requires actual data load verification via ``verify_and_load_cache_reuse`` before computing).
    - Never creates files, never modifies caches, never issues network requests.
    """
    req_acc = request.auth_scope.account_scope if request.auth_scope is not None else None
    discovered, unusable = scan_cached_exports(
        request.project,
        verify_sha256=verify_sha256,
        expected_account_scope=req_acc,
    )
    candidates: list[CachedFactorExport] = list(discovered)
    if extra_candidates:
        candidates.extend(extra_candidates)

    evaluations = [evaluate_cached_export(cand, request) for cand in candidates]
    exact_hits = sorted(
        [ev for ev in evaluations if ev.outcome == OUTCOME_EXACT_HIT],
        key=lambda e: (e.data_version is None, e.job_id),
    )
    superset_hits = sorted(
        [ev for ev in evaluations if ev.outcome == OUTCOME_SUPERSET_TRIM],
        key=_superset_rank_key,
    )
    partials = [ev for ev in evaluations if ev.outcome == OUTCOME_PARTIAL_COVERAGE]
    rejected = [ev for ev in evaluations if ev.outcome == OUTCOME_INCOMPATIBLE]

    warnings: list[str] = []
    if not verify_sha256:
        warnings.append("快扫阶段未完成文件摘要与实际内容加载校验，计算前必须执行 verify_and_load_cache_reuse")

    # 1. Single exact hit
    if exact_hits:
        best = exact_hits[0]
        if best.authorization_state == AUTH_STATE_UNKNOWN:
            warnings.append("authorization_unverified_offline: 离线模式无法确认在线账户授权，仅限同项目隔离缓存复核")
        return CacheReusePlan(
            schema_version=CACHE_REUSE_SCHEMA_VERSION,
            outcome=OUTCOME_EXACT_HIT,
            decision=CACHE_DECISION_HIT,
            reusable_without_fetch=True,
            requires_load_verification=True,  # content load verification still required before computation
            fast_scan_only=not verify_sha256,
            verified_sha256=bool(best.sha256_verified),
            content_verified=False,
            authorization_state=best.authorization_state,
            requested_factors=request.factors,
            requested_start=request.start,
            requested_end=request.end,
            requested_full_cross_section=request.requires_full_cross_section,
            requested_code_count=len(request.codes),
            statistical_semantics=request.statistical_semantics,
            exclusive_task=request.exclusive_task,
            expected_version=request.expected_version,
            resolved_version=best.data_version,
            selected_candidates=(best,),
            rejected_candidates=tuple(rejected),
            unusable_cache_dirs=tuple(unusable),
            covered_factors=best.covered_factors,
            covered_start=request.start,
            covered_end=request.end,
            missing_factors=(),
            missing_date_ranges=(),
            missing_codes=(),
            gaps=(),
            rejection_codes=(),
            warnings=tuple(warnings),
            summary=f"完全命中本地缓存任务 {best.job_id}（{best.filename}），需在加载时完成摘要与内容复核。",
        )

    # 2. Single safe superset trim hit
    if superset_hits:
        best = superset_hits[0]
        if best.authorization_state == AUTH_STATE_UNKNOWN:
            warnings.append("authorization_unverified_offline: 离线模式无法确认在线账户授权，仅限同项目隔离缓存复核")
        return CacheReusePlan(
            schema_version=CACHE_REUSE_SCHEMA_VERSION,
            outcome=OUTCOME_SUPERSET_TRIM,
            decision=CACHE_DECISION_HIT,
            reusable_without_fetch=True,
            requires_load_verification=True,
            fast_scan_only=not verify_sha256,
            verified_sha256=bool(best.sha256_verified),
            content_verified=False,
            authorization_state=best.authorization_state,
            requested_factors=request.factors,
            requested_start=request.start,
            requested_end=request.end,
            requested_full_cross_section=request.requires_full_cross_section,
            requested_code_count=len(request.codes),
            statistical_semantics=request.statistical_semantics,
            exclusive_task=request.exclusive_task,
            expected_version=request.expected_version,
            resolved_version=best.data_version,
            selected_candidates=(best,),
            rejected_candidates=tuple(rejected),
            unusable_cache_dirs=tuple(unusable),
            covered_factors=best.covered_factors,
            covered_start=request.start,
            covered_end=request.end,
            missing_factors=(),
            missing_date_ranges=(),
            missing_codes=(),
            gaps=(),
            rejection_codes=(),
            warnings=tuple(warnings),
            summary=f"命中安全超集缓存任务 {best.job_id}（{best.filename}），可本地裁剪且不改变统计分母语义。",
        )

    # 3. Partial coverage (and multi-cache safe composition for TASK_GENERAL)
    if partials and request.exclusive_task == TASK_GENERAL and request.allow_partial_coverage:
        (
            chosen,
            comp_gaps,
            comp_warnings,
            miss_factors,
            miss_ranges,
            miss_codes,
            resolved_ver,
        ) = _compose_partial_candidates(partials, request)
        warnings.extend(comp_warnings)
        if chosen:
            auth_states = {c.authorization_state for c in chosen}
            agg_auth = AUTH_STATE_VERIFIED if auth_states == {AUTH_STATE_VERIFIED} else AUTH_STATE_UNKNOWN
            if agg_auth == AUTH_STATE_UNKNOWN:
                warnings.append("authorization_unverified_offline: 离线模式无法确认在线账户授权，仅限同项目隔离缓存复核")
            cov_factors = tuple(f for f in request.factors if f not in set(miss_factors))
            cov_starts = [c.covered_date_range[0] for c in chosen if c.covered_date_range]
            cov_ends = [c.covered_date_range[1] for c in chosen if c.covered_date_range]
            cov_start = min(cov_starts) if cov_starts else None
            cov_end = max(cov_ends) if cov_ends else None
            all_verified = all(c.sha256_verified for c in chosen)

            if not comp_gaps and request.allow_superset_trim:
                # Multi-shard composition covers 100% of request!
                return CacheReusePlan(
                    schema_version=CACHE_REUSE_SCHEMA_VERSION,
                    outcome=OUTCOME_SUPERSET_TRIM,
                    decision=CACHE_DECISION_HIT,
                    reusable_without_fetch=True,
                    requires_load_verification=True,
                    fast_scan_only=not verify_sha256,
                    verified_sha256=all_verified,
                    content_verified=False,
                    authorization_state=agg_auth,
                    requested_factors=request.factors,
                    requested_start=request.start,
                    requested_end=request.end,
                    requested_full_cross_section=request.requires_full_cross_section,
                    requested_code_count=len(request.codes),
                    statistical_semantics=request.statistical_semantics,
                    exclusive_task=request.exclusive_task,
                    expected_version=request.expected_version,
                    resolved_version=resolved_ver,
                    selected_candidates=tuple(chosen),
                    rejected_candidates=tuple(rejected),
                    unusable_cache_dirs=tuple(unusable),
                    covered_factors=cov_factors,
                    covered_start=request.start,
                    covered_end=request.end,
                    missing_factors=(),
                    missing_date_ranges=(),
                    missing_codes=(),
                    gaps=(),
                    rejection_codes=(),
                    warnings=tuple(warnings),
                    summary=f"由 {len(chosen)} 个同版本隔离缓存组合完全覆盖请求范围，需在加载时完成摘要与内容复核。",
                )

            return CacheReusePlan(
                schema_version=CACHE_REUSE_SCHEMA_VERSION,
                outcome=OUTCOME_PARTIAL_COVERAGE,
                decision=CACHE_DECISION_PARTIAL_HIT,
                reusable_without_fetch=False,
                requires_load_verification=True,
                fast_scan_only=not verify_sha256,
                verified_sha256=all_verified,
                content_verified=False,
                authorization_state=agg_auth,
                requested_factors=request.factors,
                requested_start=request.start,
                requested_end=request.end,
                requested_full_cross_section=request.requires_full_cross_section,
                requested_code_count=len(request.codes),
                statistical_semantics=request.statistical_semantics,
                exclusive_task=request.exclusive_task,
                expected_version=request.expected_version,
                resolved_version=resolved_ver,
                selected_candidates=tuple(chosen),
                rejected_candidates=tuple(rejected),
                unusable_cache_dirs=tuple(unusable),
                covered_factors=cov_factors,
                covered_start=cov_start,
                covered_end=cov_end,
                missing_factors=miss_factors,
                missing_date_ranges=miss_ranges,
                missing_codes=miss_codes,
                gaps=tuple(comp_gaps),
                rejection_codes=(),
                warnings=tuple(warnings),
                summary=(
                    f"本地缓存部分覆盖（已覆盖因子 {len(cov_factors)}/{len(request.factors)}，"
                    f"缺口 {len(comp_gaps)} 项）；拒绝静默缩期或伪造分母，需按缺口补齐。"
                ),
            )

    # 4. Incompatible / No cache found
    agg_rej_codes: list[str] = []
    for rej in rejected:
        for code in rej.rejection_codes:
            if code not in agg_rej_codes:
                agg_rej_codes.append(code)
    for bad in unusable:
        code = str(bad.get("reason_code") or REASON_CORRUPT_CACHE)
        if code not in agg_rej_codes:
            agg_rej_codes.append(code)

    # Also check request-level authorization failure even when cache directory is empty
    req_auth_rejected = False
    if request.auth_scope is not None:
        if request.auth_scope.authorized_factors:
            unauth = [f for f in request.factors if f not in request.auth_scope.authorized_factors]
            if unauth:
                req_auth_rejected = True
                if REASON_UNAUTHORIZED_FACTOR not in agg_rej_codes:
                    agg_rej_codes.insert(0, REASON_UNAUTHORIZED_FACTOR)
        for fid in request.factors:
            win = request.auth_scope.authorized_windows.get(fid)
            ws = win[0] if win is not None else request.auth_scope.authorized_start
            we = win[1] if win is not None else request.auth_scope.authorized_end
            if (ws is not None and request.start < ws) or (we is not None and request.end > we):
                req_auth_rejected = True
                if REASON_UNAUTHORIZED_WINDOW not in agg_rej_codes:
                    agg_rej_codes.insert(0, REASON_UNAUTHORIZED_WINDOW)
                break

    if not agg_rej_codes:
        agg_rej_codes.append(REASON_NO_CACHE_FOUND)

    has_any_cache = bool(rejected or unusable)
    if req_auth_rejected or any(c in _AUTH_REQUIRED_REASONS for c in agg_rej_codes):
        agg_auth_state = AUTH_STATE_REJECTED
    elif request.auth_scope is not None and request.auth_scope.has_catalog_authorization and request.auth_scope.account_scope is not None:
        agg_auth_state = AUTH_STATE_VERIFIED
    else:
        agg_auth_state = AUTH_STATE_UNKNOWN

    decision = CACHE_DECISION_REJECTED if (has_any_cache or req_auth_rejected) else CACHE_DECISION_MISS
    if decision == CACHE_DECISION_MISS:
        summary = "当前项目未发现可用本地因子缓存，未发起网络请求。"
    else:
        summary = f"本地缓存均不兼容已被拒绝（原因：{', '.join(agg_rej_codes[:4])}），未改写缓存且未发起网络请求。"

    return CacheReusePlan(
        schema_version=CACHE_REUSE_SCHEMA_VERSION,
        outcome=OUTCOME_INCOMPATIBLE,
        decision=decision,
        reusable_without_fetch=False,
        requires_load_verification=False,
        fast_scan_only=not verify_sha256,
        verified_sha256=bool(verify_sha256),
        content_verified=False,
        authorization_state=agg_auth_state,
        requested_factors=request.factors,
        requested_start=request.start,
        requested_end=request.end,
        requested_full_cross_section=request.requires_full_cross_section,
        requested_code_count=len(request.codes),
        statistical_semantics=request.statistical_semantics,
        exclusive_task=request.exclusive_task,
        expected_version=request.expected_version,
        resolved_version=None,
        selected_candidates=(),
        rejected_candidates=tuple(rejected),
        unusable_cache_dirs=tuple(unusable),
        covered_factors=(),
        covered_start=None,
        covered_end=None,
        missing_factors=request.factors,
        missing_date_ranges=((request.start, request.end),),
        missing_codes=request.codes,
        gaps=(),
        rejection_codes=tuple(agg_rej_codes),
        warnings=tuple(warnings),
        summary=summary,
    )


# ---------------------------------------------------------------------------
# Phase-2 Mandatory Full SHA-256 + Actual Load Verification
# ---------------------------------------------------------------------------


def _resolve_parquet_columns(schema_names: Sequence[str]) -> tuple[str, str, str]:
    available = set(schema_names)
    date_col = "date"
    code_col = "stock_cd" if "stock_cd" in available else "stock_code"
    val_col = "alpha" if "alpha" in available else "value"
    missing = {date_col, code_col, val_col} - available
    if missing:
        raise CacheReuseVerificationError(
            f"缓存 Parquet 缺少必需字段：{sorted(missing)}",
            reason_code=REASON_CORRUPT_CACHE,
        )
    return date_col, code_col, val_col


def _normalize_date_col(series: pd.Series) -> pd.Series:
    if pd.api.types.is_datetime64_any_dtype(series):
        if getattr(series.dt, "tz", None) is not None:
            raise CacheReuseVerificationError("缓存日期含时区信息，违反午夜日期契约", reason_code=REASON_CORRUPT_CACHE)
        if ((series.dt.hour != 0) | (series.dt.minute != 0) | (series.dt.second != 0) | (series.dt.microsecond != 0)).any():
            raise CacheReuseVerificationError("缓存日期含日内时间，违反午夜日期契约", reason_code=REASON_CORRUPT_CACHE)
        return series.dt.strftime("%Y-%m-%d").astype(object)
    return series.map(canonical_date)


def _normalize_code_col(series: pd.Series) -> pd.Series:
    if series.dtype == object or pd.api.types.is_string_dtype(series):
        s = series.astype(str).str.strip().str.upper()
        if s.str.fullmatch(r"\d{6}\.(SH|SZ|BJ)").all():
            return s.astype(object)
    return series.map(normalize_code)


def _read_parquet_member_chunks(
    pf: pq.ParquetFile,
    fid: str,
    *,
    request: CacheReuseRequest,
    verified: CachedFactorExport,
    security_scope_filter: str | None,
    batch_size: int,
) -> list[pd.DataFrame]:
    date_col, code_col, val_col = _resolve_parquet_columns(pf.schema_arrow.names)

    # For exclusive single-day tasks, verify raw archive contains NO out-of-request dates
    strict_single_day = request.exclusive_task in (TASK_DIAGNOSIS, TASK_SYNTHESIS)
    strict_pool_exact = request.exclusive_task == TASK_SYNTHESIS and bool(request.codes)

    req_dates_set = set(request.required_dates) if request.required_dates else None
    code_filter = set(request.codes) if (request.codes and not request.requires_full_cross_section) else None

    if strict_single_day:
        row_groups = None  # Inspect all row groups to catch out-of-date rows in exclusive archive
    else:
        row_groups = prune_parquet_row_groups(
            pf,
            date_col,
            start=request.start,
            end=request.end,
            selected_dates=req_dates_set,
        )
        if row_groups == []:
            return []

    out_chunks: list[pd.DataFrame] = []
    for batch in pf.iter_batches(
        batch_size=batch_size,
        columns=[date_col, code_col, val_col],
        row_groups=row_groups,
    ):
        frame = batch.to_pandas(ignore_metadata=True)
        if frame.empty:
            continue
        dates = _normalize_date_col(frame[date_col])
        if strict_single_day:
            if (dates != request.start).any():
                raise CacheReuseVerificationError(
                    f"专属单日缓存 {verified.filename} 包含请求日 {request.start} 以外的日期",
                    reason_code=REASON_WRONG_TIME,
                )
        # Ensure rows do not lie outside cache's own declared scope bounds
        if (dates < verified.start).any() or (dates > verified.end).any():
            raise CacheReuseVerificationError(
                f"缓存 {verified.filename} 实际行日期超出其范围声明 {verified.start}..{verified.end}",
                reason_code=REASON_WRONG_TIME,
            )

        mask = (dates >= request.start) & (dates <= request.end)
        if req_dates_set is not None:
            mask &= dates.isin(req_dates_set)
        if not mask.any():
            continue

        sub = frame.loc[mask]
        sub_dates = dates.loc[mask]
        sub_codes = _normalize_code_col(sub[code_col])

        if strict_pool_exact and code_filter is not None:
            if (~sub_codes.isin(code_filter)).any():
                raise CacheReuseVerificationError(
                    f"专属股票池缓存 {verified.filename} 包含范围外的股票记录",
                    reason_code=REASON_STOCK_SCOPE_MISMATCH,
                )

        if security_scope_filter is not None:
            code_mask = sub_codes.map(lambda c: _sec_scope.contains(c, security_scope_filter))
        else:
            code_mask = sub_codes.map(is_a_share)

        if code_filter is not None:
            code_mask &= sub_codes.isin(code_filter)
        if not code_mask.any():
            continue

        values = pd.to_numeric(sub.loc[code_mask, val_col], errors="raise").astype("float64")
        values = values.where(np.isfinite(values), np.nan)

        out_chunks.append(
            pd.DataFrame(
                {
                    "date": sub_dates.loc[code_mask].to_numpy(dtype=object),
                    "stock_code": sub_codes.loc[code_mask].to_numpy(dtype=object),
                    "factor": fid,
                    "value": values.to_numpy(dtype="float64"),
                }
            )
        )
    return out_chunks


def _load_single_verified_export(
    verified: CachedFactorExport,
    *,
    request: CacheReuseRequest,
    keep_factors: set[str],
    security_scope_filter: str | None,
    batch_size: int,
    max_rows: int,
    max_memory_mb: float,
    scratch_dir: Path | None,
) -> pd.DataFrame:
    """Load verified Parquet/ZIP strictly read-only without mutating cache or writing to system temp."""
    path = verified.path
    suffix = path.suffix.lower()
    chunks: list[pd.DataFrame] = []
    total_rows = 0
    total_bytes = 0
    max_bytes = int(max_memory_mb * 1024 * 1024)

    def _accumulate(new_chunks: list[pd.DataFrame]) -> None:
        nonlocal total_rows, total_bytes
        for ch in new_chunks:
            total_rows += len(ch)
            if total_rows > max_rows:
                raise CacheReuseVerificationError(
                    f"缓存加载行数 {total_rows} 超过上限 {max_rows}",
                    reason_code=REASON_LOAD_VERIFICATION_FAILED,
                )
            total_bytes += int(ch.memory_usage(deep=True).sum())
            if total_bytes > max_bytes:
                raise CacheReuseVerificationError(
                    f"缓存加载内存超过上限 {max_memory_mb:.1f} MiB",
                    reason_code=REASON_LOAD_VERIFICATION_FAILED,
                )
            chunks.append(ch)

    if suffix == ".parquet":
        if len(verified.factors) != 1:
            raise CacheReuseVerificationError("单 Parquet 缓存必须仅声明 1 个因子", reason_code=REASON_CORRUPT_CACHE)
        fid = verified.factors[0]
        if fid in keep_factors:
            pf = pq.ParquetFile(path)
            try:
                _accumulate(
                    _read_parquet_member_chunks(
                        pf,
                        fid,
                        request=request,
                        verified=verified,
                        security_scope_filter=security_scope_filter,
                        batch_size=batch_size,
                    )
                )
            finally:
                pf.close()
    elif suffix == ".zip":
        try:
            with ZipFile(path) as zf:
                seen_names: set[str] = set()
                zip_factors: set[str] = set()
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    if stat.S_ISLNK(info.external_attr >> 16):
                        raise CacheReuseVerificationError(
                            f"缓存 ZIP 包含符号链接成员：{info.filename}", reason_code=REASON_UNSAFE_PATH
                        )
                    if "/" in info.filename or "\\" in info.filename or ".." in info.filename:
                        raise CacheReuseVerificationError(
                            f"缓存 ZIP 包含不安全路径成员：{info.filename}", reason_code=REASON_UNSAFE_PATH
                        )
                    if not info.filename.endswith(".parquet"):
                        continue
                    if info.filename in seen_names:
                        raise CacheReuseVerificationError(
                            f"缓存 ZIP 包含重复成员：{info.filename}", reason_code=REASON_CORRUPT_CACHE
                        )
                    seen_names.add(info.filename)
                    fid = validate_factor_id(info.filename[: -len(".parquet")])
                    zip_factors.add(fid)
                    if fid not in keep_factors:
                        continue
                    if scratch_dir is not None:
                        scratch_path = Path(scratch_dir)
                        scratch_path.mkdir(parents=True, exist_ok=True)
                        tmp_member = scratch_path / f"._verify_{verified.job_id}_{fid}.parquet"
                        try:
                            with zf.open(info) as src, tmp_member.open("wb") as dst:
                                written = 0
                                while True:
                                    buf = src.read(1024 * 1024)
                                    if not buf:
                                        break
                                    written += len(buf)
                                    dst.write(buf)
                            if written != info.file_size:
                                raise CacheReuseVerificationError(
                                    f"ZIP 成员解压大小不符：{info.filename}", reason_code=REASON_CORRUPT_CACHE
                                )
                            pf = pq.ParquetFile(tmp_member)
                            try:
                                _accumulate(
                                    _read_parquet_member_chunks(
                                        pf,
                                        fid,
                                        request=request,
                                        verified=verified,
                                        security_scope_filter=security_scope_filter,
                                        batch_size=batch_size,
                                    )
                                )
                            finally:
                                pf.close()
                        finally:
                            tmp_member.unlink(missing_ok=True)
                    else:
                        if not 0 < info.file_size <= MAX_IN_MEMORY_MEMBER_BYTES:
                            raise CacheReuseVerificationError(
                                f"ZIP 成员大小超限：{info.filename}", reason_code=REASON_CORRUPT_CACHE
                            )
                        with zf.open(info) as src:
                            raw = src.read(MAX_IN_MEMORY_MEMBER_BYTES + 1)
                        if len(raw) != info.file_size:
                            raise CacheReuseVerificationError(
                                f"ZIP 成员实际大小与清单不符：{info.filename}", reason_code=REASON_CORRUPT_CACHE
                            )
                        pf = pq.ParquetFile(io.BytesIO(raw))
                        try:
                            _accumulate(
                                _read_parquet_member_chunks(
                                    pf,
                                    fid,
                                    request=request,
                                    verified=verified,
                                    security_scope_filter=security_scope_filter,
                                    batch_size=batch_size,
                                )
                            )
                        finally:
                            pf.close()
                if not set(verified.factors).issubset(zip_factors):
                    raise CacheReuseVerificationError(
                        f"缓存 ZIP {verified.filename} 缺少声明因子", reason_code=REASON_CORRUPT_CACHE
                    )
        except CacheReuseVerificationError:
            raise
        except (BadZipFile, OSError, RuntimeError, DataContractError) as exc:
            raise CacheReuseVerificationError(
                f"无法读取已校验缓存 ZIP {verified.filename}: {exc}", reason_code=REASON_CORRUPT_CACHE
            ) from exc
    else:
        raise CacheReuseVerificationError(f"不支持的缓存格式：{path.suffix}", reason_code=REASON_CORRUPT_CACHE)

    if not chunks:
        return pd.DataFrame(columns=["date", "stock_code", "factor", "value"])
    df = pd.concat(chunks, ignore_index=True)
    if df.duplicated(subset=["date", "stock_code", "factor"]).any():
        raise CacheReuseVerificationError(
            f"缓存 {verified.filename} 含重复的 (date, stock_code, factor) 主键",
            reason_code=REASON_CORRUPT_CACHE,
        )
    return df


def verify_and_load_cache_reuse(
    request: CacheReuseRequest,
    *,
    plan: CacheReusePlan | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_rows: int = DEFAULT_MAX_ROWS,
    max_memory_mb: float = DEFAULT_MAX_MEMORY_MB,
    scratch_dir: Path | None = None,
    strict_complete: bool = True,
) -> VerifiedCacheLoadResult:
    """Phase-2 mandatory SHA-256 + structural + actual data load verification.

    - Re-verifies every selected candidate from disk (defeats TOCTOU, truncation, tampering,
      symlink swap, and cross-project/cross-account substitution after fast scan).
    - Never writes, mutates, or fabricates any cache file or task scope marker.
    - Never sends any network request.
    """
    active_plan = plan if plan is not None else plan_cache_reuse(request, verify_sha256=False)

    if active_plan.outcome == OUTCOME_INCOMPATIBLE:
        primary = active_plan.rejection_codes[0] if active_plan.rejection_codes else REASON_NO_CACHE_FOUND
        raise CacheReuseVerificationError(active_plan.summary, reason_code=primary, plan=active_plan)

    if strict_complete and not active_plan.reusable_without_fetch:
        raise CacheReuseVerificationError(
            f"缓存仅部分覆盖请求范围（缺口 {len(active_plan.gaps)} 项），拒绝静默缩期或直接计算",
            reason_code=REASON_DATE_MISMATCH if active_plan.missing_date_ranges else REASON_FACTOR_MISMATCH,
            plan=active_plan,
        )

    if not active_plan.selected_candidates:
        raise CacheReuseVerificationError(
            "没有可供加载校验的候选缓存", reason_code=REASON_NO_CACHE_FOUND, plan=active_plan
        )

    req_acc = request.auth_scope.account_scope if request.auth_scope is not None else None
    req_sec = request.auth_scope.security_scope if request.auth_scope is not None else None
    if request.auth_scope is not None and request.auth_scope.require_explicit_account_scope and req_acc is None:
        raise CacheReuseVerificationError(
            "请求要求显式账户作用域匹配，但当前离线请求账户作用域未知，拒绝实读复用",
            reason_code=REASON_ACCOUNT_SCOPE_UNKNOWN,
            plan=active_plan,
        )

    def _classify_verify_error(exc: Exception) -> str:
        low = str(exc).lower()
        if "cross-project" in low:
            return REASON_CROSS_PROJECT
        if "unknown account_scope" in low or "unknown caller account" in low:
            return REASON_ACCOUNT_SCOPE_UNKNOWN
        if "account_scope" in low:
            return REASON_ACCOUNT_SCOPE_MISMATCH
        if "sha-256" in low or "file_changed" in low or "checksum" in low:
            return REASON_DIGEST_MISMATCH
        return REASON_LOAD_VERIFICATION_FAILED

    verified_exports: list[CachedFactorExport] = []
    verified_evals: list[CandidateEvaluation] = []
    frames: list[pd.DataFrame] = []
    provenance: list[dict[str, Any]] = []

    for cand_eval in active_plan.selected_candidates:
        # 1. Re-verify full SHA-256, file size, structure, version, account_scope & project isolation on disk!
        try:
            verified = verify_cached_export(
                request.project,
                cand_eval.job_id,
                expected_version=request.expected_version,
                expected_account_scope=req_acc,
                expected_sha256=request.expected_sha256 or cand_eval.sha256,
            )
            resolved_root, _, _, _ = verify_managed_cache_project(verified.path, request.project)
        except DataContractError as exc:
            raise CacheReuseVerificationError(
                f"快扫后实际加载校验失败（任务 {cand_eval.job_id}）：{exc}",
                reason_code=_classify_verify_error(exc),
                plan=active_plan,
            ) from exc

        # Explicit identity verification before reading Parquet/ZIP content
        if resolved_root != request.project or verified.project_root != request.project:
            raise CacheReuseVerificationError(
                f"加载复核拒绝任务 {verified.job_id}：缓存项目隔离校验不通过",
                reason_code=REASON_CROSS_PROJECT,
                plan=active_plan,
            )
        if verified.account_scope != req_acc:
            code = REASON_ACCOUNT_SCOPE_UNKNOWN if (verified.account_scope is None or req_acc is None) else REASON_ACCOUNT_SCOPE_MISMATCH
            raise CacheReuseVerificationError(
                f"加载复核拒绝任务 {verified.job_id}：缓存账户作用域与请求身份不匹配",
                reason_code=code,
                plan=active_plan,
            )

        # 2. Re-evaluate all 7 dimensions against freshly verified metadata (defeats scope tampering!)
        re_eval = evaluate_cached_export(verified, request, project_root=verified.project_root)
        if re_eval.outcome == OUTCOME_INCOMPATIBLE:
            primary = re_eval.rejection_codes[0] if re_eval.rejection_codes else REASON_LOAD_VERIFICATION_FAILED
            raise CacheReuseVerificationError(
                f"加载复核拒绝任务 {verified.job_id}：{'; '.join(re_eval.rejection_reasons)}",
                reason_code=primary,
                plan=active_plan,
            )
        if strict_complete and len(active_plan.selected_candidates) == 1 and not re_eval.reusable_without_fetch:
            raise CacheReuseVerificationError(
                f"加载复核发现任务 {verified.job_id} 不再完整覆盖请求范围",
                reason_code=REASON_LOAD_VERIFICATION_FAILED,
                plan=active_plan,
            )

        # 3. Actually load and validate Parquet contents (with safe superset trimming)
        keep_factors = set(re_eval.covered_factors)
        sec_filter = req_sec
        df_part = _load_single_verified_export(
            verified,
            request=request,
            keep_factors=keep_factors,
            security_scope_filter=sec_filter,
            batch_size=batch_size,
            max_rows=max_rows,
            max_memory_mb=max_memory_mb,
            scratch_dir=scratch_dir,
        )

        # Re-verify digest, size, project containment, and account_scope were not altered mid-read
        post_sha = sha256_file(verified.path)
        if post_sha != verified.sha256 or verified.path.stat().st_size != verified.bytes:
            raise CacheReuseVerificationError(
                f"缓存 {verified.filename} 在加载期间发生变化，拒绝使用",
                reason_code=REASON_DIGEST_MISMATCH,
                plan=active_plan,
            )
        try:
            post_record = resolve_managed_cache_record(
                verified.path,
                expected_sha256=verified.sha256,
                expected_job_id=verified.job_id,
                expected_version=request.expected_version,
                expected_project=request.project,
                expected_account_scope=req_acc,
            )
        except DataContractError as exc:
            raise CacheReuseVerificationError(
                f"缓存 {verified.filename} 在加载后身份复核失败：{exc}",
                reason_code=_classify_verify_error(exc),
                plan=active_plan,
            ) from exc
        if post_record is None or post_record.account_scope != req_acc or post_record.project_root != request.project:
            raise CacheReuseVerificationError(
                f"缓存 {verified.filename} 在加载后项目或账户身份发生变化，拒绝使用",
                reason_code=REASON_ACCOUNT_SCOPE_MISMATCH if req_acc is not None else REASON_ACCOUNT_SCOPE_UNKNOWN,
                plan=active_plan,
            )

        verified_exports.append(verified)
        verified_evals.append(
            CandidateEvaluation(
                **{
                    **re_eval.__dict__,
                    "requires_load_verification": False,
                    "sha256_verified": True,
                    "content_verified": True,
                }
            )
        )
        frames.append(df_part)
        provenance.append(
            {
                "job_id": verified.job_id,
                "filename": verified.filename,
                "sha256": verified.sha256,
                "bytes": verified.bytes,
                "data_version": verified.data_version,
                "account_scope_verified": verified.account_scope is not None,
                "scope_kinds": list(verified.all_scope_kinds),
                "match_mode": re_eval.outcome,
                "trim_applied": re_eval.trim_spec is not None,
                "sha256_verified": True,
                "content_verified": True,
            }
        )

    # Combine frames cleanly; detect conflicting values on any overlapping keys across shards
    if not frames:
        combined = pd.DataFrame(columns=["date", "stock_code", "factor", "value"])
    elif len(frames) == 1:
        combined = frames[0]
    else:
        non_empty = [f for f in frames if not f.empty]
        if not non_empty:
            combined = pd.DataFrame(columns=["date", "stock_code", "factor", "value"])
        else:
            raw_concat = pd.concat(non_empty, ignore_index=True)
            dup_mask = raw_concat.duplicated(subset=["date", "stock_code", "factor"], keep=False)
            if dup_mask.any():
                dups = raw_concat.loc[dup_mask]
                for (_d, _c, _f), grp in dups.groupby(["date", "stock_code", "factor"], sort=False):
                    vals = grp["value"].to_numpy(dtype="float64")
                    finite_vals = vals[np.isfinite(vals)]
                    has_nan = bool(np.isnan(vals).any())
                    if has_nan and len(finite_vals) > 0:
                        raise CacheReuseVerificationError(
                            "多个分片缓存的重叠主键存在冲突数值（NaN 与有限值冲突）",
                            reason_code=REASON_CORRUPT_CACHE,
                            plan=active_plan,
                        )
                    if len(finite_vals) > 1 and not np.allclose(finite_vals, finite_vals[0], rtol=0.0, atol=1e-12):
                        raise CacheReuseVerificationError(
                            "多个分片缓存的重叠主键存在冲突数值，拒绝静默覆盖",
                            reason_code=REASON_CORRUPT_CACHE,
                            plan=active_plan,
                        )
                combined = raw_concat.drop_duplicates(subset=["date", "stock_code", "factor"], keep="first")
            else:
                combined = raw_concat

    if not combined.empty:
        combined = combined.sort_values(["date", "factor", "stock_code"], kind="mergesort").reset_index(drop=True)

    loaded_factors = tuple(sorted(combined["factor"].unique().tolist())) if not combined.empty else ()
    loaded_dates = sorted(combined["date"].unique().tolist()) if not combined.empty else []
    loaded_stocks = set(combined["stock_code"].unique().tolist()) if not combined.empty else set()

    # For exclusive single-day tasks, ensure every requested factor actually decoded non-empty rows for request.start
    if request.exclusive_task in (TASK_DIAGNOSIS, TASK_SYNTHESIS):
        missing_in_data = [f for f in request.factors if f not in set(loaded_factors)]
        if missing_in_data or request.start not in set(loaded_dates):
            raise CacheReuseVerificationError(
                f"专属任务缓存加载后缺少请求日 {request.start} 或因子实际数据：{missing_in_data}",
                reason_code=REASON_LOAD_VERIFICATION_FAILED,
                plan=active_plan,
            )

    missing_req_dates = [d for d in request.required_dates if d not in set(loaded_dates)]
    subject_codes = request.target_codes or request.codes
    missing_subject_codes = [c for c in subject_codes if c not in loaded_stocks]

    load_audit: dict[str, Any] = {
        "row_count": int(len(combined)),
        "distinct_dates": len(loaded_dates),
        "min_date": loaded_dates[0] if loaded_dates else None,
        "max_date": loaded_dates[-1] if loaded_dates else None,
        "distinct_stocks": len(loaded_stocks),
        "factors_loaded": list(loaded_factors),
        "missing_factors_in_data": [f for f in request.factors if f not in set(loaded_factors)],
        "missing_required_dates": missing_req_dates,
        "missing_target_code_count": len(missing_subject_codes),
        "sha256_verified": True,
        "content_verified": True,
        "cache_mutated": False,
        "network_requests_sent": 0,
    }

    verified_plan = CacheReusePlan(
        schema_version=active_plan.schema_version,
        outcome=active_plan.outcome,
        decision=active_plan.decision,
        reusable_without_fetch=active_plan.reusable_without_fetch,
        requires_load_verification=False,
        fast_scan_only=False,
        verified_sha256=True,
        content_verified=True,
        authorization_state=active_plan.authorization_state,
        requested_factors=active_plan.requested_factors,
        requested_start=active_plan.requested_start,
        requested_end=active_plan.requested_end,
        requested_full_cross_section=active_plan.requested_full_cross_section,
        requested_code_count=active_plan.requested_code_count,
        statistical_semantics=active_plan.statistical_semantics,
        exclusive_task=active_plan.exclusive_task,
        expected_version=active_plan.expected_version,
        resolved_version=active_plan.resolved_version,
        selected_candidates=tuple(verified_evals),
        rejected_candidates=active_plan.rejected_candidates,
        unusable_cache_dirs=active_plan.unusable_cache_dirs,
        covered_factors=active_plan.covered_factors,
        covered_start=active_plan.covered_start,
        covered_end=active_plan.covered_end,
        missing_factors=active_plan.missing_factors,
        missing_date_ranges=active_plan.missing_date_ranges,
        missing_codes=active_plan.missing_codes,
        gaps=active_plan.gaps,
        rejection_codes=active_plan.rejection_codes,
        warnings=tuple(w for w in active_plan.warnings if not w.startswith("快扫阶段未完成")),
        summary=active_plan.summary.replace("需在加载时完成摘要与内容复核", "已完成 SHA-256 与实际加载内容复核"),
        no_silent_window_shrink=True,
        network_requests_sent=0,
        cache_mutated=False,
    )

    return VerifiedCacheLoadResult(
        plan=verified_plan,
        dataframe=combined,
        verified_exports=tuple(verified_exports),
        load_audit=load_audit,
        provenance=tuple(provenance),
    )


# ---------------------------------------------------------------------------
# Per-Method Evaluation & ExportPlan Bridge
# ---------------------------------------------------------------------------


def plan_cache_reuse_by_method(
    requests_by_method: Mapping[str, CacheReuseRequest],
    *,
    verify_sha256: bool = False,
) -> MethodCacheReuseReport:
    """Evaluate cache reuse independently per method, distinguishing executable vs blocked without shrinking windows."""
    if not requests_by_method:
        raise DataContractError("requests_by_method must be non-empty")
    results: dict[str, CacheReusePlan] = {}
    executable: list[str] = []
    blocked: list[str] = []
    for name, req in requests_by_method.items():
        plan = plan_cache_reuse(req, verify_sha256=verify_sha256)
        results[name] = plan
        if plan.reusable_without_fetch:
            executable.append(name)
        else:
            blocked.append(name)

    if len(executable) == len(results):
        overall = CACHE_DECISION_HIT
    elif executable:
        overall = CACHE_DECISION_PARTIAL_HIT
    else:
        decisions = {p.decision for p in results.values()}
        overall = CACHE_DECISION_REJECTED if CACHE_DECISION_REJECTED in decisions else CACHE_DECISION_MISS

    return MethodCacheReuseReport(
        schema_version=CACHE_REUSE_SCHEMA_VERSION,
        methods=results,
        executable_methods=tuple(executable),
        blocked_methods=tuple(blocked),
        overall_decision=overall,
        no_silent_window_shrink=True,
    )


def inspect_cache_for_export_plan(
    export_plan: ExportPlan,
    project: str | Path,
    *,
    verify_sha256: bool = False,
    auth_scope: AccountAuthScope | None = None,
    statistical_semantics: str | None = None,
) -> dict[str, Any]:
    """Read-only cache reuse inspection for every shard in a ``factor_lab_data.ExportPlan``."""
    proj = _canonical_project_path(project)
    shard_reports: list[dict[str, Any]] = []
    n_hit = 0
    n_partial = 0
    n_miss = 0
    for shard in export_plan.shards:
        if shard.upload_codes:
            codes = shard.upload_codes
            sem = statistical_semantics or SEMANTICS_POOL_CROSS_SECTION
        else:
            codes = ()
            sem = statistical_semantics or SEMANTICS_FULL_CROSS_SECTION
        req = CacheReuseRequest(
            project=proj,
            factors=shard.factors,
            start=shard.start,
            end=shard.end,
            codes=codes,
            expected_version=export_plan.expected_version,
            statistical_semantics=sem,
            exclusive_task=TASK_GENERAL,
            auth_scope=auth_scope,
            allow_superset_trim=True,
            allow_partial_coverage=True,
        )
        cplan = plan_cache_reuse(req, verify_sha256=verify_sha256)
        if cplan.reusable_without_fetch:
            n_hit += 1
        elif cplan.outcome == OUTCOME_PARTIAL_COVERAGE:
            n_partial += 1
        else:
            n_miss += 1
        shard_reports.append(
            {
                "shard_id": shard.shard_id,
                "factors": list(shard.factors),
                "start": shard.start,
                "end": shard.end,
                "outcome": cplan.outcome,
                "decision": cplan.decision,
                "reusable_without_fetch": cplan.reusable_without_fetch,
                "requires_load_verification": cplan.requires_load_verification,
                "gaps": [g.to_dict(include_codes=False) for g in cplan.gaps],
                "rejection_codes": list(cplan.rejection_codes),
            }
        )
    overall = (
        CACHE_DECISION_HIT
        if n_hit == len(export_plan.shards) and export_plan.shards
        else CACHE_DECISION_PARTIAL_HIT
        if (n_hit > 0 or n_partial > 0)
        else CACHE_DECISION_MISS
    )
    return {
        "schema_version": CACHE_REUSE_SCHEMA_VERSION,
        "plan_id": export_plan.plan_id,
        "overall_decision": overall,
        "total_shards": len(export_plan.shards),
        "reusable_shards": n_hit,
        "partial_shards": n_partial,
        "uncovered_shards": n_miss,
        "fast_scan_only": not verify_sha256,
        "network_requests_sent": 0,
        "cache_mutated": False,
        "shards": shard_reports,
    }


# ---------------------------------------------------------------------------
# Entrypoint Convenience Request Builders (for Group B, D, E, F)
# ---------------------------------------------------------------------------


def build_diagnosis_cache_request(
    project: str | Path,
    *,
    day: str,
    target_stock: str | None = None,
    expected_version: str | None = None,
    auth_scope: AccountAuthScope | None = None,
    expected_job_id: str | None = None,
    expected_sha256: str | None = None,
) -> CacheReuseRequest:
    return CacheReuseRequest(
        project=Path(project),
        factors=DIAGNOSIS_FACTORS,
        start=day,
        end=day,
        codes=(),
        target_codes=(target_stock,) if target_stock else (),
        expected_version=expected_version,
        statistical_semantics=SEMANTICS_FULL_CROSS_SECTION,
        exclusive_task=TASK_DIAGNOSIS,
        auth_scope=auth_scope,
        expected_job_id=expected_job_id,
        expected_sha256=expected_sha256,
        allow_superset_trim=False,
        allow_partial_coverage=False,
    )


def build_synthesis_cache_request(
    project: str | Path,
    *,
    day: str,
    factors: Sequence[str],
    codes: Sequence[str] = (),
    expected_version: str | None = None,
    auth_scope: AccountAuthScope | None = None,
    expected_job_id: str | None = None,
    expected_sha256: str | None = None,
) -> CacheReuseRequest:
    code_tuple = tuple(codes)
    return CacheReuseRequest(
        project=Path(project),
        factors=tuple(factors),
        start=day,
        end=day,
        codes=code_tuple,
        expected_version=expected_version,
        statistical_semantics=SEMANTICS_POOL_CROSS_SECTION if code_tuple else SEMANTICS_FULL_CROSS_SECTION,
        exclusive_task=TASK_SYNTHESIS,
        auth_scope=auth_scope,
        expected_job_id=expected_job_id,
        expected_sha256=expected_sha256,
        allow_superset_trim=False,
        allow_partial_coverage=False,
    )


def build_rankic_cache_request(
    project: str | Path,
    *,
    factor: str,
    start: str,
    end: str,
    codes: Sequence[str] = (),
    expected_version: str | None = None,
    auth_scope: AccountAuthScope | None = None,
    expected_job_id: str | None = None,
    expected_sha256: str | None = None,
) -> CacheReuseRequest:
    code_tuple = tuple(codes)
    return CacheReuseRequest(
        project=Path(project),
        factors=(factor,),
        start=start,
        end=end,
        codes=code_tuple,
        expected_version=expected_version,
        statistical_semantics=SEMANTICS_POOL_CROSS_SECTION if code_tuple else SEMANTICS_FULL_CROSS_SECTION,
        exclusive_task=TASK_RANKIC,
        auth_scope=auth_scope,
        expected_job_id=expected_job_id,
        expected_sha256=expected_sha256,
        allow_superset_trim=False,
        allow_partial_coverage=False,
    )


def build_backtest_cache_request(
    project: str | Path,
    *,
    factor: str,
    start: str,
    end: str,
    expected_version: str | None = None,
    auth_scope: AccountAuthScope | None = None,
    expected_job_id: str | None = None,
    expected_sha256: str | None = None,
) -> CacheReuseRequest:
    return CacheReuseRequest(
        project=Path(project),
        factors=(factor,),
        start=start,
        end=end,
        codes=(),
        expected_version=expected_version,
        statistical_semantics=SEMANTICS_FULL_CROSS_SECTION,
        exclusive_task=TASK_BACKTEST,
        auth_scope=auth_scope,
        expected_job_id=expected_job_id,
        expected_sha256=expected_sha256,
        allow_superset_trim=False,
        allow_partial_coverage=False,
    )


def build_general_cache_request(
    project: str | Path,
    *,
    factors: Sequence[str],
    start: str,
    end: str,
    codes: Sequence[str] = (),
    target_codes: Sequence[str] = (),
    required_dates: Sequence[str] = (),
    as_of_date: str | None = None,
    statistical_semantics: str | None = None,
    expected_version: str | None = None,
    allow_unversioned_legacy: bool = True,
    auth_scope: AccountAuthScope | None = None,
    allow_superset_trim: bool = True,
    allow_partial_coverage: bool = True,
) -> CacheReuseRequest:
    code_tuple = tuple(codes)
    sem = statistical_semantics or (
        SEMANTICS_POOL_CROSS_SECTION if code_tuple else SEMANTICS_FULL_CROSS_SECTION
    )
    return CacheReuseRequest(
        project=Path(project),
        factors=tuple(factors),
        start=start,
        end=end,
        codes=code_tuple,
        target_codes=tuple(target_codes),
        required_dates=tuple(required_dates),
        as_of_date=as_of_date,
        expected_version=expected_version,
        allow_unversioned_legacy=allow_unversioned_legacy,
        statistical_semantics=sem,
        exclusive_task=TASK_GENERAL,
        auth_scope=auth_scope,
        allow_superset_trim=allow_superset_trim,
        allow_partial_coverage=allow_partial_coverage,
    )


__all__ = [
    # Schema & Vocabularies
    "CACHE_REUSE_SCHEMA_VERSION",
    "CACHE_DECISION_HIT",
    "CACHE_DECISION_PARTIAL_HIT",
    "CACHE_DECISION_MISS",
    "CACHE_DECISION_REJECTED",
    "CACHE_DECISION_BYPASSED",
    "CACHE_DECISIONS",
    "OUTCOME_EXACT_HIT",
    "OUTCOME_SUPERSET_TRIM",
    "OUTCOME_PARTIAL_COVERAGE",
    "OUTCOME_INCOMPATIBLE",
    "VALID_OUTCOMES",
    "SEMANTICS_FULL_CROSS_SECTION",
    "SEMANTICS_POOL_CROSS_SECTION",
    "SEMANTICS_PER_STOCK_SERIES",
    "VALID_STATISTICAL_SEMANTICS",
    "TASK_GENERAL",
    "TASK_DIAGNOSIS",
    "TASK_SYNTHESIS",
    "TASK_RANKIC",
    "TASK_BACKTEST",
    "VALID_EXCLUSIVE_TASKS",
    "AUTH_STATE_VERIFIED",
    "AUTH_STATE_UNKNOWN",
    "AUTH_STATE_REJECTED",
    "VALID_AUTH_STATES",
    "DIAGNOSIS_FACTORS",
    # Reason codes
    "REASON_CROSS_PROJECT",
    "REASON_ACCOUNT_SCOPE_MISMATCH",
    "REASON_ACCOUNT_SCOPE_UNKNOWN",
    "REASON_ACCOUNT_SCOPE_CONFLICT",
    "REASON_UNAUTHORIZED_FACTOR",
    "REASON_UNAUTHORIZED_WINDOW",
    "REASON_SECURITY_SCOPE_MISMATCH",
    "REASON_VERSION_MISMATCH",
    "REASON_VERSION_UNKNOWN",
    "REASON_VERSION_CONFLICT",
    "REASON_DATE_MISMATCH",
    "REASON_WRONG_TIME",
    "REASON_FACTOR_MISMATCH",
    "REASON_STOCK_SCOPE_MISMATCH",
    "REASON_DENOMINATOR_FABRICATION",
    "REASON_FULL_CROSS_SECTION_REQUIRED",
    "REASON_EXCLUSIVE_TASK_MISMATCH",
    "REASON_EXCLUSIVE_EXACT_REQUIRED",
    "REASON_MISSING_SCOPE_RECORD",
    "REASON_JOB_ID_MISMATCH",
    "REASON_DIGEST_MISMATCH",
    "REASON_CORRUPT_CACHE",
    "REASON_NOT_READY",
    "REASON_UNSAFE_PATH",
    "REASON_SUPERSET_TRIM_FORBIDDEN",
    "REASON_LOAD_VERIFICATION_FAILED",
    "REASON_NO_CACHE_FOUND",
    # Exception & Data Models
    "CacheReuseVerificationError",
    "AccountAuthScope",
    "CacheReuseRequest",
    "TrimSpec",
    "CacheGap",
    "CandidateEvaluation",
    "CacheReusePlan",
    "VerifiedCacheLoadResult",
    "MethodCacheReuseReport",
    # Core API
    "evaluate_cached_export",
    "plan_cache_reuse",
    "verify_and_load_cache_reuse",
    "plan_cache_reuse_by_method",
    "inspect_cache_for_export_plan",
    # Entrypoint Request Builders
    "build_diagnosis_cache_request",
    "build_synthesis_cache_request",
    "build_rankic_cache_request",
    "build_backtest_cache_request",
    "build_general_cache_request",
]
