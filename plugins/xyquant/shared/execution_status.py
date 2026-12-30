"""Unified RC15 execution status, anti-stale artifact verification, and legacy adapters.

Contract version: ``xyquant-rc15-execution-status-v1`` (0.5.0-rc.15).
Standard-library only; safe to import as ``shared.execution_status``,
``plugins.xyquant.shared.execution_status``, or standalone ``execution_status``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import time
from typing import Any
import uuid

if __package__:
    from . import report_json_stream as _report_json
else:
    import report_json_stream as _report_json

SCHEMA_VERSION = "xyquant-rc15-execution-status-v1"
PREFLIGHT_SCHEMA_VERSION = "xyquant-rc15-preflight-v1"
PREFLIGHT_SCHEMA_ALIASES = frozenset({PREFLIGHT_SCHEMA_VERSION, "rc15-data-preflight-v1"})
CACHE_REUSE_SCHEMA_VERSION = "xyquant-rc15-cache-v1"
EXECUTION_STATUS_KEY = "execution_status"

AUTHORIZATION_STATES: tuple[str, ...] = (
    "verified",
    "unknown",
    "required",
    "denied",
    "expired",
)
_AUTHORIZATION_STATE_SET = frozenset(AUTHORIZATION_STATES)
_BLOCKING_AUTH_STATES = frozenset({"required", "denied", "expired"})

STATUS_SUCCESS = "success"
STATUS_PARTIAL_SUCCESS = "partial_success"
STATUS_INSUFFICIENT_DATA = "insufficient_data"
STATUS_NO_RESULT = "no_result"
STATUS_AUTHORIZATION_REQUIRED = "authorization_required"
STATUS_RETRYABLE_ERROR = "retryable_error"
STATUS_FAILED = "failed"

EXECUTION_STATUSES: tuple[str, ...] = (
    STATUS_SUCCESS,
    STATUS_PARTIAL_SUCCESS,
    STATUS_INSUFFICIENT_DATA,
    STATUS_NO_RESULT,
    STATUS_AUTHORIZATION_REQUIRED,
    STATUS_RETRYABLE_ERROR,
    STATUS_FAILED,
)
_STATUS_SET = frozenset(EXECUTION_STATUSES)
USABLE_STATUSES = frozenset({STATUS_SUCCESS, STATUS_PARTIAL_SUCCESS})

NON_SUCCESS_PRECEDENCE: tuple[str, ...] = (
    STATUS_FAILED,
    STATUS_AUTHORIZATION_REQUIRED,
    STATUS_RETRYABLE_ERROR,
    STATUS_INSUFFICIENT_DATA,
    STATUS_NO_RESULT,
)

ARTIFACT_STATUSES: tuple[str, ...] = (
    "verified",
    "not_checked",
    "missing",
    "stale",
    "corrupt",
    "size_limit_exceeded",
    "unsafe_path",
    "failed_marker",
)
_ARTIFACT_BLOCKING_STATUSES = frozenset({"stale", "corrupt", "size_limit_exceeded", "unsafe_path", "failed_marker"})
_ARTIFACT_SEVERITY = {
    "unsafe_path": 6,
    "failed_marker": 5,
    "corrupt": 4,
    "size_limit_exceeded": 3,
    "stale": 2,
    "missing": 1,
    "verified": 0,
    "not_checked": 0,
}

GAP_KINDS: tuple[str, ...] = (
    "missing_dataset",
    "missing_manifest",
    "missing_factor",
    "missing_scope",
    "date_coverage_gap",
    "return_gap",
    "exposure_gap",
    "holdings_gap",
    "insufficient_sample",
    "trailing_immature",
    "stale_data",
    "corrupt_data",
    "authorization_required",
    "version_mismatch",
    "other",
)
_GAP_KIND_SET = frozenset(GAP_KINDS)
_GAP_TYPE_ALIASES: dict[str, str] = {
    "return_gap_propagated": "return_gap",
    "delisted_while_held": "return_gap",
    "missing_price": "return_gap",
    "delisted_or_unlisted_return_gap": "return_gap",
    "unknown_listing": "insufficient_sample",
    "unknown_available_date": "insufficient_sample",
    "missing_snapshot": "holdings_gap",
    "missing_industry": "missing_dataset",
    "future_disclosure": "corrupt_data",
    "trailing_immature": "trailing_immature",
}
GAP_SEVERITIES: tuple[str, ...] = ("blocking", "warning", "info")
_GAP_SEVERITY_SET = frozenset(GAP_SEVERITIES)

CACHE_DECISIONS: tuple[str, ...] = ("hit", "partial_hit", "miss", "rejected", "bypassed")
_CACHE_DECISION_SET = frozenset(CACHE_DECISIONS)
_CACHE_DECISION_ALIASES: dict[str, str] = {
    "hit": "hit",
    "partial": "partial_hit",
    "partial_hit": "partial_hit",
    "miss": "miss",
    "rejected": "rejected",
    "invalid": "rejected",
    "bypassed": "bypassed",
}

DEFAULT_FAILURE_MARKERS: tuple[str, ...] = ("FAILED.txt", ".xyquant.partial")
_HASH_CHUNK_BYTES = 1024 * 1024
_MAX_JSON_ARTIFACT_BYTES = 16 * 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

# ---------------------------------------------------------------------------
# Privacy & sanitization rules
# ---------------------------------------------------------------------------

_SAFE_SCHEMA_KEYS = frozenset({
    "authorization_required",
    "authorization_state",
    "reason_code",
    "error_code",
    "status",
    "overall_status",
    "legacy_status",
    "schema_version",
    "cache_kind",
    "data_version",
    "scope_verified",
    "verified_sha256",
    "sha256",
    "fingerprint",
    "missing_count",
    "affected_count",
    "codes_count",
    "checked_count",
    "period_count",
    "usable_periods",
    "blocked_periods",
    "complete_periods",
    "mature_periods",
    "trailing_immature_periods",
    "missing_days",
    "missing_return_days",
    "listed_zero_days",
    "checked_resources",
    "covered_factors",
    "missing_factors",
    "missing_ranges",
    "covered_start",
    "covered_end",
    "requested_method",
    "requested_start",
    "requested_end",
    "period_start",
    "period_end",
    "first_gap_date",
    "last_gap_date",
    "first_missing_date",
    "last_missing_date",
    "observation_date",
    "exit_date",
    "calendar_start",
    "calendar_end",
    "price_through",
    "overall_usable_start",
    "overall_usable_end",
    "usable_start",
    "usable_end",
    "usable_subranges",
    "blocked_subranges",
    "by_method",
    "by_dimension",
    "methods",
    "frequency",
    "as_of",
    "start",
    "end",
    "mode",
    "entry",
    "operation",
    "run_id",
    "exit_code",
    "reused",
    "hit",
    "ready",
    "can_proceed",
    "decision",
    "resource",
    "dataset",
    "method",
    "dimension",
    "classification",
    "kind",
    "gap_type",
    "severity",
    "blocking",
    "is_trailing_immature",
    "offline_only",
    "no_zero_fill",
    "no_silent_window_change",
    "no_silent_pool_change",
    "no_silent_degrade",
    "test_files_touched",
    "touched_test_files",
    "missing_packages",
    "gap_id",
    "remediation",
    "message",
    "name",
    "size",
    "ok",
    "usable_result",
    "produced_result",
    "artifact_verified",
    "redactions_applied",
    "count",
    "n_valid",
    "n_pool",
    "valid_periods",
})

_SENSITIVE_KEY_WORDS = frozenset({
    "account",
    "apikey",
    "auth",
    "authorization",
    "authorised",
    "authorized",
    "bearer",
    "cookie",
    "credential",
    "dir",
    "directory",
    "directories",
    "endpoint",
    "filepath",
    "folder",
    "grant",
    "header",
    "headers",
    "holding",
    "holdings",
    "nonce",
    "oauth",
    "outputdir",
    "passwd",
    "password",
    "path",
    "pathname",
    "private",
    "secret",
    "session",
    "signature",
    "stock",
    "stocks",
    "tenant",
    "ticket",
    "token",
    "uri",
    "url",
    "watchlist",
})

_SENSITIVE_COMPACT_KEYS = frozenset({
    "abspath",
    "accesstoken",
    "affectedstocks",
    "apikey",
    "authtoken",
    "clientcodes",
    "codes",
    "customercodes",
    "datahome",
    "dataroot",
    "downloadurl",
    "filename",
    "filepath",
    "fullpath",
    "holdingsraw",
    "hostpath",
    "inputdataroot",
    "localcodes",
    "localnonce",
    "localpath",
    "outputdir",
    "outputroot",
    "portfolioholdings",
    "privatekey",
    "privatepool",
    "projectdir",
    "projectroot",
    "rawholdings",
    "refreshtoken",
    "stockcode",
    "stockcodes",
    "stockgaps",
    "stocks",
})

_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\bXYQuant-Download\s+[A-Za-z0-9_.\-/+=]{4,}"), "XYQuant-Download [REDACTED]"),
    (re.compile(r"(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9_.\-/+=]{6,}"), "[REDACTED_AUTH]"),
    (
        re.compile(
            r"(?i)\b(ticket|token|api[_-]?key|password|passwd|secret|local_nonce|authorization)"
            r"\s*([:=])\s*(['\"]?)[^\s,;'\")\]&}]+\3"
        ),
        r"\1\2[REDACTED]",
    ),
    (re.compile(r"(?i)https?://[^\s'\"<>]*/mcp/downloads/[^\s'\"<>]*"), "[REDACTED_DOWNLOAD_URL]"),
    (re.compile(r"(?i)https?://[^\s'\"<>]*(?:ticket|token|key|auth|secret)=[^\s'\"<>]*"), "[REDACTED_URL]"),
    (re.compile(r"(?i)file://[^\s'\"<>]+"), "[REDACTED_PATH]"),
    (re.compile(r"\\\\[A-Za-z0-9_.\-]+\\[^\s'\"<>`,;}\])]+"), "[REDACTED_PATH]"),
    (re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/][^\s'\"<>`,;}\])]+"), "[REDACTED_PATH]"),
    (re.compile(r"(?<![A-Za-z0-9_])/(?:Users|home|root|tmp|var|etc|mnt|Volumes)/[^\s'\"<>`,;}\])]*"), "[REDACTED_PATH]"),
)
_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def is_sensitive_key(key: object) -> bool:
    """Return True if a dict key may hold credentials, raw host paths, or private holdings/lists."""
    if not isinstance(key, str):
        return True
    lowered = key.strip().lower()
    if not lowered:
        return True
    if lowered in _SAFE_SCHEMA_KEYS:
        return False
    separated = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key)
    words = set(re.findall(r"[a-z0-9]+", separated.lower()))
    compact = "".join(ch for ch in separated.lower() if ch.isalnum())
    if compact in _SENSITIVE_COMPACT_KEYS:
        return True
    return any(
        word in _SENSITIVE_KEY_WORDS or word.removesuffix("s") in _SENSITIVE_KEY_WORDS
        for word in words
    )


def _sanitize_text_tracked(value: Any, *, max_length: int = 500) -> tuple[str, bool]:
    text = "" if value is None else str(value)
    redacted = False
    cleaned = _CTRL_CHARS_RE.sub(" ", text).strip()
    if cleaned != text.strip():
        redacted = True
    for pattern, replacement in _REDACT_PATTERNS:
        updated = pattern.sub(replacement, cleaned)
        if updated != cleaned:
            redacted = True
            cleaned = updated
    if len(cleaned) > max_length:
        cleaned = cleaned[: max_length - 3].rstrip() + "..."
        redacted = True
    return cleaned, redacted


def sanitize_text(text: Any, *, max_length: int = 500) -> str:
    """Redact credentials, download URLs, host paths, and control characters from text."""
    cleaned, _ = _sanitize_text_tracked(text, max_length=max_length)
    return cleaned


def safe_relative_name(path: Path | str, root: Path | str | None = None) -> str:
    """Return a POSIX relative name under root, or basename only if outside root."""
    raw = str(path).strip()
    if not raw:
        return ""
    p = Path(raw)
    if root is not None:
        try:
            rel = Path(os.path.abspath(p)).relative_to(Path(os.path.abspath(Path(root))))
            parts = [part for part in rel.parts if part not in ("", ".", "..")]
            if parts and not any(":" in part for part in parts):
                return "/".join(parts)
        except ValueError:
            pass
    # Fallback to basename only; strip any Windows/POSIX directory prefixes safely.
    name = p.name if p.name not in ("", ".", "..") else ""
    if ":" in name or "\\" in name or "/" in name:
        name = re.split(r"[\\/]", name)[-1]
        if ":" in name:
            name = ""
    return _CTRL_CHARS_RE.sub("", name)


def _sanitize_payload_tracked(
    value: Any,
    *,
    max_depth: int = 8,
    max_items: int = 200,
    _depth: int = 0,
) -> tuple[Any, bool]:
    if _depth > max_depth:
        return "[TRUNCATED]", True
    if value is None or type(value) is bool or type(value) is int:
        return value, False
    if type(value) is float:
        if math.isfinite(value):
            return value, False
        return None, True
    if isinstance(value, str):
        return _sanitize_text_tracked(value)
    if isinstance(value, Path):
        return safe_relative_name(value), True
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        redacted = False
        count = 0
        for raw_key, item in value.items():
            if not isinstance(raw_key, str) or is_sensitive_key(raw_key):
                redacted = True
                continue
            if count >= max_items:
                redacted = True
                break
            clean_item, item_redacted = _sanitize_payload_tracked(
                item, max_depth=max_depth, max_items=max_items, _depth=_depth + 1
            )
            out[raw_key] = clean_item
            redacted = redacted or item_redacted
            count += 1
        return out, redacted
    if isinstance(value, (list, tuple, set, frozenset)):
        out_list: list[Any] = []
        redacted = isinstance(value, (set, frozenset))
        seq = sorted(value, key=str) if isinstance(value, (set, frozenset)) else value
        for idx, item in enumerate(seq):
            if idx >= max_items:
                redacted = True
                break
            clean_item, item_redacted = _sanitize_payload_tracked(
                item, max_depth=max_depth, max_items=max_items, _depth=_depth + 1
            )
            out_list.append(clean_item)
            redacted = redacted or item_redacted
        return out_list, redacted
    # Coerce unknown objects safely to sanitized text
    cleaned, _ = _sanitize_text_tracked(str(value))
    return cleaned, True


def sanitize_payload(value: Any, *, max_depth: int = 8, max_items: int = 200) -> Any:
    """Recursively strip sensitive keys, redact sensitive text, and ensure finite JSON types."""
    cleaned, _ = _sanitize_payload_tracked(value, max_depth=max_depth, max_items=max_items)
    return cleaned


def new_run_id(prefix: str | None = None) -> str:
    """Generate a unique, URL/filename-safe run identifier."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    token = f"{stamp}_{uuid.uuid4().hex[:12]}"
    if prefix:
        safe_prefix = re.sub(r"[^A-Za-z0-9_.-]+", "_", prefix).strip("_")[:32]
        if safe_prefix:
            return f"{safe_prefix}_{token}"
    return token


# ---------------------------------------------------------------------------
# Legacy status & error classification
# ---------------------------------------------------------------------------

LEGACY_STATUS_MAP: dict[str, str] = {
    # success-like
    "success": STATUS_SUCCESS,
    "ok": STATUS_SUCCESS,
    "ready": STATUS_SUCCESS,
    "reported": STATUS_SUCCESS,
    "valid": STATUS_SUCCESS,
    "planned": STATUS_SUCCESS,
    "saved": STATUS_SUCCESS,
    "initialized": STATUS_SUCCESS,
    "available": STATUS_SUCCESS,
    "compared": STATUS_SUCCESS,
    "scored": STATUS_SUCCESS,
    "routed": STATUS_SUCCESS,
    "completed": STATUS_SUCCESS,
    "done": STATUS_SUCCESS,
    "pass": STATUS_SUCCESS,
    "passed": STATUS_SUCCESS,
    "selected": STATUS_SUCCESS,
    "matched": STATUS_SUCCESS,
    # partial_success
    "partial_success": STATUS_PARTIAL_SUCCESS,
    "partial": STATUS_PARTIAL_SUCCESS,
    # insufficient_data
    "insufficient_data": STATUS_INSUFFICIENT_DATA,
    "insufficient_dates": STATUS_INSUFFICIENT_DATA,
    "insufficient_stocks": STATUS_INSUFFICIENT_DATA,
    "insufficient_sample": STATUS_INSUFFICIENT_DATA,
    "insufficient_peers": STATUS_INSUFFICIENT_DATA,
    "missing_data": STATUS_INSUFFICIENT_DATA,
    "missing_export": STATUS_INSUFFICIENT_DATA,
    "missing_manifest": STATUS_INSUFFICIENT_DATA,
    "no_factor_data": STATUS_INSUFFICIENT_DATA,
    "no_valid_data": STATUS_INSUFFICIENT_DATA,
    "incomplete": STATUS_INSUFFICIENT_DATA,
    "incomplete_unpriceable": STATUS_INSUFFICIENT_DATA,
    "incomplete_unknown": STATUS_INSUFFICIENT_DATA,
    "data_gap": STATUS_INSUFFICIENT_DATA,
    "catalog_only": STATUS_INSUFFICIENT_DATA,
    "not_available": STATUS_INSUFFICIENT_DATA,
    "unavailable": STATUS_INSUFFICIENT_DATA,
    "missing_industry": STATUS_INSUFFICIENT_DATA,
    "missing_cap": STATUS_INSUFFICIENT_DATA,
    "missing_industry_and_cap": STATUS_INSUFFICIENT_DATA,
    "target_missing": STATUS_INSUFFICIENT_DATA,
    # no_result
    "no_result": STATUS_NO_RESULT,
    "no_results": STATUS_NO_RESULT,
    "no_selected_rows": STATUS_NO_RESULT,
    "no_valid_observation": STATUS_NO_RESULT,
    "no_comparable_previous": STATUS_NO_RESULT,
    "empty": STATUS_NO_RESULT,
    "unscored": STATUS_NO_RESULT,
    "not_scored": STATUS_NO_RESULT,
    "outside_window": STATUS_NO_RESULT,
    "outside_original_pool": STATUS_NO_RESULT,
    "no_available_control": STATUS_NO_RESULT,
    # authorization_required
    "authorization_required": STATUS_AUTHORIZATION_REQUIRED,
    "auth_required": STATUS_AUTHORIZATION_REQUIRED,
    "permission_denied": STATUS_AUTHORIZATION_REQUIRED,
    "grant_expired": STATUS_AUTHORIZATION_REQUIRED,
    "download_unavailable": STATUS_AUTHORIZATION_REQUIRED,
    "unauthorized": STATUS_AUTHORIZATION_REQUIRED,
    "forbidden": STATUS_AUTHORIZATION_REQUIRED,
    "mcp_authorization_required": STATUS_AUTHORIZATION_REQUIRED,
    "export_authorization_required": STATUS_AUTHORIZATION_REQUIRED,
    # retryable_error
    "retryable_error": STATUS_RETRYABLE_ERROR,
    "busy": STATUS_RETRYABLE_ERROR,
    "network_error": STATUS_RETRYABLE_ERROR,
    "download_timeout": STATUS_RETRYABLE_ERROR,
    "receive_timeout": STATUS_RETRYABLE_ERROR,
    "timeout": STATUS_RETRYABLE_ERROR,
    "interrupted": STATUS_RETRYABLE_ERROR,
    "rate_limited": STATUS_RETRYABLE_ERROR,
    "temporarily_unavailable": STATUS_RETRYABLE_ERROR,
    "service_unavailable": STATUS_RETRYABLE_ERROR,
    "lock_busy": STATUS_RETRYABLE_ERROR,
    # failed
    "failed": STATUS_FAILED,
    "error": STATUS_FAILED,
    "invalid_input": STATUS_FAILED,
    "invalid_job": STATUS_FAILED,
    "invalid_manifest": STATUS_FAILED,
    "invalid_grant": STATUS_FAILED,
    "invalid_filename": STATUS_FAILED,
    "invalid_path": STATUS_FAILED,
    "invalid_project": STATUS_FAILED,
    "invalid_response": STATUS_FAILED,
    "invalid_size": STATUS_FAILED,
    "invalid_request": STATUS_FAILED,
    "file_conflict": STATUS_FAILED,
    "file_changed": STATUS_FAILED,
    "checksum_mismatch": STATUS_FAILED,
    "disk_full": STATUS_FAILED,
    "local_io": STATUS_FAILED,
    "tls_error": STATUS_FAILED,
    "redirect_refused": STATUS_FAILED,
    "http_error": STATUS_FAILED,
    "not_found": STATUS_FAILED,
    "not_ready": STATUS_FAILED,
    "refused": STATUS_FAILED,
    "ambiguous": STATUS_FAILED,
    "clarification_needed": STATUS_FAILED,
    "baseline_failed": STATUS_FAILED,
    "download_error": STATUS_FAILED,
    "market_bundle_invalid": STATUS_FAILED,
    "handoff": STATUS_FAILED,
    "stale_artifact": STATUS_FAILED,
    "artifact_missing": STATUS_FAILED,
    "artifact_corrupt": STATUS_FAILED,
    "artifact_failed_marker": STATUS_FAILED,
    "artifact_unsafe_path": STATUS_FAILED,
}

_AUTH_CODES = frozenset({
    "authorization_required",
    "authorization_denied",
    "auth_required",
    "permission_denied",
    "grant_expired",
    "download_unavailable",
    "unauthorized",
    "forbidden",
    "mcp_authorization_required",
    "export_authorization_required",
})
_OFFLINE_AUTH_UNKNOWN_CODES = frozenset({
    "authorization_unverified_offline",
    "authorization_unknown",
    "offline_authorization_unknown",
})
_RETRYABLE_CODES = frozenset({
    "retryable_error",
    "busy",
    "network_error",
    "download_timeout",
    "receive_timeout",
    "timeout",
    "interrupted",
    "rate_limited",
    "temporarily_unavailable",
    "service_unavailable",
    "lock_busy",
})
_INSUFFICIENT_CODES = frozenset({
    "insufficient_data",
    "insufficient_dates",
    "insufficient_stocks",
    "insufficient_sample",
    "insufficient_peers",
    "missing_dataset",
    "missing_manifest",
    "missing_factor",
    "missing_export",
    "missing_scope",
    "missing_snapshot",
    "missing_industry",
    "missing_price",
    "date_coverage_gap",
    "return_gap",
    "return_gap_propagated",
    "delisted_while_held",
    "exposure_gap",
    "holdings_gap",
    "no_factor_data",
    "no_valid_data",
    "data_gap",
    "unknown_listing",
    "unknown_available_date",
    "unknown_data_premise",
})
_NO_RESULT_CODES = frozenset({
    "no_result",
    "no_results",
    "no_selected_rows",
    "no_valid_observation",
    "no_comparable_previous",
    "empty",
    "unscored",
    "not_scored",
})
_HARD_FAILED_CODES = frozenset({
    "failed",
    "invalid_input",
    "invalid_job",
    "invalid_manifest",
    "invalid_grant",
    "invalid_filename",
    "invalid_path",
    "invalid_project",
    "invalid_response",
    "invalid_size",
    "invalid_request",
    "file_conflict",
    "file_changed",
    "checksum_mismatch",
    "disk_full",
    "local_io",
    "tls_error",
    "redirect_refused",
    "http_error",
    "refused",
    "ambiguous",
    "clarification_needed",
    "baseline_failed",
    "market_bundle_invalid",
    "stage_isolation_violation",
    "missing_dependency",
    "output_exists",
    "future_disclosure",
    "corrupt_data",
    "stale_artifact",
    "artifact_missing",
    "artifact_corrupt",
    "artifact_failed_marker",
    "artifact_unsafe_path",
})

_HARD_FAIL_MSG_RE = re.compile(
    r"(?:sha-?256|checksum|校验失败|核对失败|写入失败|符号链接|重解析|越出项目|重复键|重复字段|"
    r"参数冲突|参数重复|参数格式|参数缩写|必填项|不支持字段|日期格式|日期顺序冲突|起始日期晚于结束日期|"
    r"格式无效|invalid_input|file_conflict|checksum_mismatch|failed\.txt|disk_full|tls_error|"
    r"redirect_refused|clarification_needed|ambiguous)",
    re.IGNORECASE,
)
_AUTH_MSG_RE = re.compile(
    r"(?:grant_expired|permission_denied|download_unavailable|authorization_required|auth_required|"
    r"unauthorized|forbidden|凭据.*到期|重新取得下载凭据|下载凭据|下载权限不足|权限不足|需要授权|未授权|授权导出)",
    re.IGNORECASE,
)
_RETRYABLE_MSG_RE = re.compile(
    r"(?:network_error|download_timeout|receive_timeout|rate_limit|temporarily_unavailable|"
    r"service_unavailable|interrupted|重试次数已用完|下载响应超时|已有下载在运行|请求超时|连接超时|网络异常|暂时不可用)",
    re.IGNORECASE,
)
_RETURN_GAP_RE = re.compile(r"(?:区间收益缺失|日收益缺失|收益缺失|return_gap|missing.*return)", re.IGNORECASE)
_MANIFEST_GAP_RE = re.compile(r"(?:barra-exposures|缺少.*清单|清单.*缺失|missing_manifest|暴露.*缺失|exposure_gap)", re.IGNORECASE)
_EXPORT_GAP_RE = re.compile(r"(?:同日.*导出|同日.*范围|缺少.*因子|因子导出.*不可用|missing_export|missing_factor|no_factor_data)", re.IGNORECASE)
_HOLDINGS_GAP_RE = re.compile(r"(?:归因清单或持仓缓存不可用|归因数据版本|策略权重或快照不可用|holdings_gap)", re.IGNORECASE)
_INSUFFICIENT_MSG_RE = re.compile(
    r"(?:insufficient_data|insufficient_dates|insufficient_stocks|insufficient_sample|insufficient_peers|"
    r"数据缺失|数据不足|样本不足|股票数不足|有效日期不足|覆盖不足|缺少.*数据|没有取得已校验|缓存不可用|快照不可用|date_coverage_gap)",
    re.IGNORECASE,
)
_NO_RESULT_MSG_RE = re.compile(
    r"(?:no_result|no_results|no_selected_rows|无有效信号|无入选|零候选|无符合条件|未命中任何)",
    re.IGNORECASE,
)


def map_legacy_status(raw_status: Any) -> str | None:
    """Map a legacy status string to one of the 7 canonical statuses, or None if unknown."""
    if not isinstance(raw_status, str):
        return None
    token = raw_status.strip().lower()
    if not token:
        return None
    return LEGACY_STATUS_MAP.get(token)


def classify_error(
    *,
    code: str | None = None,
    message: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> tuple[str, str]:
    """Classify an error code/message/details into ``(canonical_status, reason_code)``."""
    norm_code = code.strip().lower() if isinstance(code, str) and code.strip() else None
    if norm_code:
        if norm_code in _AUTH_CODES:
            return STATUS_AUTHORIZATION_REQUIRED, norm_code
        if norm_code in _RETRYABLE_CODES:
            return STATUS_RETRYABLE_ERROR, norm_code
        if norm_code in _INSUFFICIENT_CODES:
            return STATUS_INSUFFICIENT_DATA, norm_code
        if norm_code in _NO_RESULT_CODES:
            return STATUS_NO_RESULT, norm_code
        if norm_code in _HARD_FAILED_CODES:
            return STATUS_FAILED, norm_code

    if isinstance(details, Mapping):
        http_status = details.get("http_status") or details.get("status_code")
        if isinstance(http_status, int):
            if http_status in (401, 403, 410):
                return STATUS_AUTHORIZATION_REQUIRED, f"http_{http_status}"
            if http_status in (408, 429, 500, 502, 503, 504):
                return STATUS_RETRYABLE_ERROR, f"http_{http_status}"

    text = str(message) if message is not None else ""
    if text:
        if _AUTH_MSG_RE.search(text):
            return STATUS_AUTHORIZATION_REQUIRED, norm_code or "authorization_required"
        if _RETRYABLE_MSG_RE.search(text):
            return STATUS_RETRYABLE_ERROR, norm_code or "retryable_error"
        if _RETURN_GAP_RE.search(text):
            return STATUS_INSUFFICIENT_DATA, norm_code or "return_gap"
        if _MANIFEST_GAP_RE.search(text):
            return STATUS_INSUFFICIENT_DATA, norm_code or "missing_manifest"
        if _EXPORT_GAP_RE.search(text):
            return STATUS_INSUFFICIENT_DATA, norm_code or "missing_export"
        if _HOLDINGS_GAP_RE.search(text):
            return STATUS_INSUFFICIENT_DATA, norm_code or "holdings_gap"
        if _HARD_FAIL_MSG_RE.search(text):
            return STATUS_FAILED, norm_code or "validation_or_integrity_error"
        if _INSUFFICIENT_MSG_RE.search(text):
            return STATUS_INSUFFICIENT_DATA, norm_code or "insufficient_data"
        if _NO_RESULT_MSG_RE.search(text):
            return STATUS_NO_RESULT, norm_code or "no_result"

    return STATUS_FAILED, norm_code or "execution_failed"


# ---------------------------------------------------------------------------
# Gap, Preflight (Group B), and Cache Reuse (Group C) interop contracts
# ---------------------------------------------------------------------------


def make_gap(
    kind: str,
    resource: str,
    message: str,
    *,
    severity: str = "blocking",
    gap_id: str | None = None,
    requested_scope: Mapping[str, Any] | None = None,
    available_scope: Mapping[str, Any] | None = None,
    missing_count: int | None = None,
    authorization_required: bool = False,
    remediation: str | None = None,
) -> dict[str, Any]:
    """Construct a sanitized, JSON-serializable DataGap dict matching Group B's contract."""
    norm_kind = kind if kind in _GAP_KIND_SET else "other"
    norm_sev = severity if severity in _GAP_SEVERITY_SET else "blocking"
    if norm_kind == "authorization_required":
        authorization_required = True
    clean_count: int | None = None
    if isinstance(missing_count, int) and not isinstance(missing_count, bool) and missing_count >= 0:
        clean_count = missing_count
    return {
        "gap_id": sanitize_text(gap_id, max_length=120) if gap_id else None,
        "kind": norm_kind,
        "severity": norm_sev,
        "resource": sanitize_text(resource, max_length=160) or "unspecified",
        "requested_scope": sanitize_payload(dict(requested_scope)) if isinstance(requested_scope, Mapping) else {},
        "available_scope": sanitize_payload(dict(available_scope)) if isinstance(available_scope, Mapping) else {},
        "missing_count": clean_count,
        "authorization_required": bool(authorization_required),
        "remediation": sanitize_text(remediation, max_length=300) if remediation else None,
        "message": sanitize_text(message, max_length=500),
    }


def _normalize_gap_tracked(raw: Any) -> tuple[dict[str, Any], bool]:
    if hasattr(raw, "to_dict") and callable(raw.to_dict):
        raw = raw.to_dict()
    if not isinstance(raw, Mapping):
        msg, red = _sanitize_text_tracked(raw)
        return make_gap("other", "unspecified", msg), True or red

    redacted = False
    raw_kind = raw.get("kind") or raw.get("gap_type") or "other"
    if isinstance(raw_kind, str):
        lowered_kind = raw_kind.strip().lower()
        kind = lowered_kind if lowered_kind in _GAP_KIND_SET else _GAP_TYPE_ALIASES.get(lowered_kind, "other")
    else:
        kind = "other"

    is_trailing = bool(raw.get("is_trailing_immature", False)) or kind == "trailing_immature"
    raw_blocking = raw.get("blocking")
    raw_severity = raw.get("severity")
    if isinstance(raw_severity, str) and raw_severity.strip().lower() in _GAP_SEVERITY_SET:
        severity = raw_severity.strip().lower()
    elif isinstance(raw_severity, str) and raw_severity.strip().lower() in ("blocked", "error"):
        severity = "blocking"
    elif isinstance(raw_severity, str) and raw_severity.strip().lower() in ("warn", "unknown"):
        severity = "warning"
    elif raw_blocking is False or (is_trailing and raw_blocking is not True):
        severity = "warning"
    else:
        severity = "blocking"

    res_raw = raw.get("resource") or raw.get("dataset") or raw.get("dimension") or "unspecified"
    resource, r1 = _sanitize_text_tracked(res_raw, max_length=160)
    default_msg = (
        "尾部样本尚未成熟（非内部数据缺口）" if is_trailing else f"检测到数据缺口（{kind}）"
    )
    message, r2 = _sanitize_text_tracked(raw.get("message") or default_msg, max_length=500)
    gap_id_raw = raw.get("gap_id")
    gap_id, r3 = (_sanitize_text_tracked(gap_id_raw, max_length=120) if gap_id_raw is not None else (None, False))
    rem_raw = raw.get("remediation")
    remediation, r4 = (_sanitize_text_tracked(rem_raw, max_length=300) if rem_raw is not None else (None, False))
    req_scope, r5 = (
        _sanitize_payload_tracked(raw["requested_scope"])
        if isinstance(raw.get("requested_scope"), Mapping)
        else ({}, False)
    )
    avail_scope, r6 = (
        _sanitize_payload_tracked(raw["available_scope"])
        if isinstance(raw.get("available_scope"), Mapping)
        else ({}, False)
    )
    req_dict = req_scope if isinstance(req_scope, dict) else {}
    avail_dict = avail_scope if isinstance(avail_scope, dict) else {}
    raw_details = raw.get("details") if isinstance(raw.get("details"), Mapping) else {}
    if raw_details:
        for dk in raw_details:
            if isinstance(dk, str) and is_sensitive_key(dk):
                redacted = True
    for scope_key in ("period_start", "period_end", "first_gap_date", "last_gap_date", "observation_date", "exit_date"):
        val = raw.get(scope_key) if raw.get(scope_key) is not None else raw_details.get(scope_key)
        if isinstance(val, str) and scope_key not in req_dict:
            req_dict[scope_key] = sanitize_text(val, max_length=64)
    missing_days_val = raw.get("missing_days") if raw.get("missing_days") is not None else raw_details.get("missing_days")
    if isinstance(missing_days_val, int) and not isinstance(missing_days_val, bool):
        req_dict.setdefault("missing_days", missing_days_val)
    if is_trailing:
        req_dict.setdefault("is_trailing_immature", True)

    redacted = any((r1, r2, r3, r4, r5, r6)) or redacted
    for k in raw:
        if isinstance(k, str) and is_sensitive_key(k):
            redacted = True

    missing_count = raw.get("missing_count")
    if not (isinstance(missing_count, int) and not isinstance(missing_count, bool) and missing_count >= 0):
        raw_stocks = (
            raw.get("stocks")
            or raw.get("affected_stocks")
            or raw_details.get("stocks")
            or raw_details.get("affected_stocks")
        )
        raw_sc = raw.get("stock_code") or raw_details.get("stock_code")
        if isinstance(raw_stocks, Sequence) and not isinstance(raw_stocks, (str, bytes)):
            missing_count = len(raw_stocks)
            redacted = True
        elif isinstance(raw_sc, str) and raw_sc.strip():
            missing_count = 1
            redacted = True
        else:
            missing_count = None

    auth_req = bool(raw.get("authorization_required", False)) or kind == "authorization_required"
    if severity != "blocking" and kind != "authorization_required":
        auth_req = False

    return {
        "gap_id": gap_id,
        "kind": kind,
        "severity": severity,
        "resource": resource or "unspecified",
        "requested_scope": req_dict,
        "available_scope": avail_dict,
        "missing_count": missing_count,
        "authorization_required": auth_req,
        "remediation": remediation,
        "message": message,
    }, redacted


def normalize_gap(gap: Any) -> dict[str, Any]:
    """Normalize and sanitize a DataGap mapping or object."""
    cleaned, _ = _normalize_gap_tracked(gap)
    return cleaned


def _normalize_preflight_issue_tracked(raw: Any, default_severity: str) -> tuple[dict[str, Any], bool]:
    if hasattr(raw, "to_dict") and callable(raw.to_dict):
        raw = raw.to_dict()
    if isinstance(raw, str):
        msg, red = _sanitize_text_tracked(raw, max_length=300)
        return {
            "code": None,
            "dimension": None,
            "severity": default_severity,
            "message": msg,
            "details": {},
            "remediation": None,
        }, red
    if not isinstance(raw, Mapping):
        msg, red = _sanitize_text_tracked(raw, max_length=300)
        return {
            "code": None,
            "dimension": None,
            "severity": default_severity,
            "message": msg,
            "details": {},
            "remediation": None,
        }, True or red

    redacted = any(isinstance(k, str) and is_sensitive_key(k) for k in raw)
    code_raw = raw.get("code")
    code, r1 = (_sanitize_text_tracked(code_raw, max_length=80) if code_raw is not None else (None, False))
    dim_raw = raw.get("dimension")
    dim, r2 = (_sanitize_text_tracked(dim_raw, max_length=80) if dim_raw is not None else (None, False))
    msg, r3 = _sanitize_text_tracked(raw.get("message", ""), max_length=500)
    rem_raw = raw.get("remediation")
    rem, r4 = (_sanitize_text_tracked(rem_raw, max_length=300) if rem_raw is not None else (None, False))
    sev_raw = raw.get("severity")
    sev = str(sev_raw).strip().lower() if isinstance(sev_raw, str) and sev_raw.strip() else default_severity

    raw_details = raw.get("details")
    clean_details: dict[str, Any] = {}
    if isinstance(raw_details, Mapping):
        sanitized, r5 = _sanitize_payload_tracked(raw_details)
        if isinstance(sanitized, dict):
            clean_details = sanitized
        redacted = redacted or r5
        for list_key in ("stocks", "affected_stocks", "codes", "stock_codes"):
            val = raw_details.get(list_key)
            if isinstance(val, Sequence) and not isinstance(val, (str, bytes)):
                clean_details.setdefault("affected_count", len(val))
                redacted = True
        if isinstance(raw_details.get("stock_gaps"), Mapping):
            clean_details.setdefault("affected_count", len(raw_details["stock_gaps"]))
            redacted = True
    redacted = redacted or r1 or r2 or r3 or r4
    return {
        "code": code,
        "dimension": dim,
        "severity": sev,
        "message": msg,
        "details": clean_details,
        "remediation": rem,
    }, redacted


def _sanitize_available_range_tracked(raw: Any) -> tuple[dict[str, Any] | None, bool]:
    if not isinstance(raw, Mapping):
        return None, False
    sanitized, redacted = _sanitize_payload_tracked(raw)
    if not isinstance(sanitized, dict):
        return None, True
    # Preserve affected_count if blocked_subranges had affected_stocks stripped
    raw_blocked = raw.get("blocked_subranges")
    clean_blocked = sanitized.get("blocked_subranges")
    if (
        isinstance(raw_blocked, Sequence)
        and isinstance(clean_blocked, list)
        and not isinstance(raw_blocked, (str, bytes))
    ):
        for orig, clean in zip(raw_blocked, clean_blocked):
            if isinstance(orig, Mapping) and isinstance(clean, dict):
                stocks = orig.get("affected_stocks") or orig.get("stocks")
                if isinstance(stocks, Sequence) and not isinstance(stocks, (str, bytes)):
                    clean.setdefault("affected_count", len(stocks))
                    redacted = True
    return sanitized, redacted


def _extract_authorization_state(
    preflight: Mapping[str, Any],
    blocking_issues: Sequence[Mapping[str, Any]],
    unknown_issues: Sequence[Mapping[str, Any]],
    gaps: Sequence[Mapping[str, Any]],
) -> str | None:
    # 1. Explicit top-level authorization_state
    top_state = preflight.get("authorization_state")
    if isinstance(top_state, str) and top_state.strip().lower() in _AUTHORIZATION_STATE_SET:
        return top_state.strip().lower()

    # 2. Check checks.authorization (Group B convention)
    checks = preflight.get("checks")
    auth_check = checks.get("authorization") if isinstance(checks, Mapping) else None
    if isinstance(auth_check, Mapping):
        cs = auth_check.get("authorization_state") or auth_check.get("status")
        if isinstance(cs, str):
            tok = cs.strip().lower()
            if tok in _AUTHORIZATION_STATE_SET:
                return tok
            if tok in ("pass", "ok", "ready"):
                return "verified"
            if tok in ("blocked", "refused", "rejected"):
                return "denied"

    # 3. Blocking issues / blocking gaps with explicit authorization denial
    for issue in blocking_issues:
        code = (issue.get("code") or "").strip().lower() if isinstance(issue.get("code"), str) else ""
        if code in _OFFLINE_AUTH_UNKNOWN_CODES:
            continue
        if code in ("permission_denied", "authorization_denied", "forbidden"):
            return "denied"
        if code == "grant_expired":
            return "expired"
        if code in _AUTH_CODES or (
            issue.get("dimension") == "authorization" and issue.get("severity") in ("blocked", "blocking")
        ):
            return "required"
    for g in gaps:
        if g.get("severity") == "blocking" and g.get("authorization_required"):
            return "required"

    # 4. Offline unknown issues (explicitly non-blocking!)
    for issue in unknown_issues:
        code = (issue.get("code") or "").strip().lower() if isinstance(issue.get("code"), str) else ""
        if code in _OFFLINE_AUTH_UNKNOWN_CODES or issue.get("dimension") == "authorization":
            return "unknown"

    return None


def _normalize_preflight_tracked(preflight: Any) -> tuple[dict[str, Any] | None, bool]:
    if preflight is None:
        return None, False
    if hasattr(preflight, "to_dict") and callable(preflight.to_dict):
        preflight = preflight.to_dict()
    if not isinstance(preflight, Mapping):
        return None, True

    redacted = any(isinstance(k, str) and is_sensitive_key(k) for k in preflight)
    raw_gaps = preflight.get("gaps") or []
    gaps: list[dict[str, Any]] = []
    if isinstance(raw_gaps, Sequence) and not isinstance(raw_gaps, (str, bytes)):
        for g in raw_gaps:
            norm_g, g_red = _normalize_gap_tracked(g)
            gaps.append(norm_g)
            redacted = redacted or g_red

    # Normalize blocking_reasons, warnings, unknowns (supports Group B structured dicts and plain strings)
    blocking_issues: list[dict[str, Any]] = []
    raw_blocking = preflight.get("blocking_reasons") or []
    if isinstance(raw_blocking, Sequence) and not isinstance(raw_blocking, (str, bytes)):
        for br in raw_blocking:
            ni, r_i = _normalize_preflight_issue_tracked(br, "blocking")
            blocking_issues.append(ni)
            redacted = redacted or r_i

    warnings_struct: list[dict[str, Any]] = []
    warnings_text: list[str] = []
    raw_warnings = preflight.get("warnings") or []
    if isinstance(raw_warnings, Sequence) and not isinstance(raw_warnings, (str, bytes)):
        for w in raw_warnings:
            ni, r_w = _normalize_preflight_issue_tracked(w, "warning")
            warnings_struct.append(ni)
            if ni["message"]:
                warnings_text.append(ni["message"])
            redacted = redacted or r_w

    unknown_issues: list[dict[str, Any]] = []
    raw_unknowns = preflight.get("unknowns") or []
    if isinstance(raw_unknowns, Sequence) and not isinstance(raw_unknowns, (str, bytes)):
        for u in raw_unknowns:
            ni, r_u = _normalize_preflight_issue_tracked(u, "unknown")
            unknown_issues.append(ni)
            redacted = redacted or r_u

    # Also convert blocking_reasons into DataGaps if not already represented
    seen_gap_keys = {(g["kind"], g["resource"], g["message"]) for g in gaps}
    for br in blocking_issues:
        br_code = (br.get("code") or "").strip().lower() if isinstance(br.get("code"), str) else ""
        if br_code in _OFFLINE_AUTH_UNKNOWN_CODES:
            continue
        br_st, br_rc = classify_error(code=br_code or None, message=br.get("message"))
        if br_st in (STATUS_INSUFFICIENT_DATA, STATUS_AUTHORIZATION_REQUIRED):
            g_kind = _GAP_TYPE_ALIASES.get(br_rc, br_rc if br_rc in _GAP_KIND_SET else (
                "authorization_required" if br_st == STATUS_AUTHORIZATION_REQUIRED else "missing_dataset"
            ))
            details = br.get("details") if isinstance(br.get("details"), Mapping) else {}
            res = details.get("dataset") or details.get("method") or br.get("dimension") or "preflight"
            new_gap = make_gap(
                kind=g_kind,
                resource=str(res),
                message=br.get("message") or br_rc,
                severity="blocking",
                gap_id=f"{res}:{br_rc}",
                requested_scope={k: details[k] for k in ("period_start", "period_end") if k in details},
                missing_count=details.get("affected_count") if isinstance(details.get("affected_count"), int) else None,
                authorization_required=(br_st == STATUS_AUTHORIZATION_REQUIRED),
                remediation=br.get("remediation"),
            )
            gk = (new_gap["kind"], new_gap["resource"], new_gap["message"])
            if gk not in seen_gap_keys:
                gaps.append(new_gap)
                seen_gap_keys.add(gk)

    avail_range, ar_red = _sanitize_available_range_tracked(preflight.get("available_range"))
    redacted = redacted or ar_red

    policy_guards: dict[str, Any] | None = None
    if isinstance(preflight.get("policy_guards"), Mapping):
        pg, pg_red = _sanitize_payload_tracked(preflight["policy_guards"])
        if isinstance(pg, dict):
            policy_guards = pg
        redacted = redacted or pg_red

    # Items: explicit items OR derived from available_range.by_method (per-method executability vs blocking!)
    raw_items = preflight.get("items") or []
    items: list[dict[str, Any]] = []
    if isinstance(raw_items, Sequence) and not isinstance(raw_items, (str, bytes)):
        for it in raw_items:
            norm_it, it_red = _coerce_item_tracked(it)
            items.append(norm_it.to_dict())
            redacted = redacted or it_red

    if not items and isinstance(avail_range, Mapping) and isinstance(avail_range.get("by_method"), Mapping):
        for method_name, m_info in avail_range["by_method"].items():
            if not isinstance(method_name, str) or not isinstance(m_info, Mapping):
                continue
            m_raw_status = str(m_info.get("status", "")).strip().lower()
            m_rc = m_info.get("reason_code")
            if m_raw_status in ("ready", "ready_with_warnings", "pass", "ok", "success"):
                items.append(ExecutionItem(
                    name=method_name,
                    status=STATUS_SUCCESS,
                    legacy_status=m_raw_status,
                    produced_result=False,
                ).to_dict())
            else:
                # Blocked method: NEVER auto-shrink window even if usable_start/usable_end is populated!
                matched_br = next(
                    (
                        br for br in blocking_issues
                        if (isinstance(br.get("details"), Mapping) and br["details"].get("method") == method_name)
                        or (m_rc and br.get("code") == m_rc)
                    ),
                    None,
                )
                br_code = (m_rc or (matched_br.get("code") if matched_br else None))
                br_msg = matched_br.get("message") if matched_br else None
                m_st, inferred_rc = classify_error(code=br_code, message=br_msg)
                if m_st == STATUS_FAILED and m_raw_status == "blocked" and br_code is None and br_msg is None:
                    m_st, inferred_rc = STATUS_INSUFFICIENT_DATA, "method_blocked"
                items.append(ExecutionItem(
                    name=method_name,
                    status=m_st,
                    legacy_status=m_raw_status or "blocked",
                    reason_code=inferred_rc,
                    message=sanitize_text(br_msg) if br_msg else None,
                    produced_result=False,
                ).to_dict())

    checked_raw = preflight.get("checked_resources") or []
    checked_resources: list[str] = []
    if isinstance(checked_raw, Sequence) and not isinstance(checked_raw, (str, bytes)):
        for r in checked_raw:
            t, r_red = _sanitize_text_tracked(r, max_length=160)
            if t:
                checked_resources.append(t)
            redacted = redacted or r_red
    elif isinstance(preflight.get("checks"), Mapping):
        checked_resources = [str(k) for k in preflight["checks"].keys() if isinstance(k, str)]

    auth_state = _extract_authorization_state(preflight, blocking_issues, unknown_issues, gaps)
    blocking_gaps = [g for g in gaps if g["severity"] == "blocking"]
    has_explicit_auth_block = (auth_state in _BLOCKING_AUTH_STATES) or any(
        g["authorization_required"] for g in blocking_gaps
    )

    raw_overall = preflight.get("overall_status")
    raw_status = preflight.get("status")
    explicit_ready = (
        preflight.get("ready")
        if isinstance(preflight.get("ready"), bool)
        else (preflight.get("can_proceed") if isinstance(preflight.get("can_proceed"), bool) else None)
    )

    # Determine canonical preflight status
    mapped: str | None = None
    overall_tok = raw_overall.strip().lower() if isinstance(raw_overall, str) else None
    if overall_tok in ("ready", "ready_with_warnings"):
        mapped = STATUS_SUCCESS
    elif overall_tok == "partial_ready":
        mapped = STATUS_PARTIAL_SUCCESS
    elif overall_tok == "blocked":
        if has_explicit_auth_block:
            mapped = STATUS_AUTHORIZATION_REQUIRED
        elif any(classify_error(code=br.get("code"), message=br.get("message"))[0] == STATUS_FAILED for br in blocking_issues):
            mapped = STATUS_FAILED
        else:
            mapped = STATUS_INSUFFICIENT_DATA
    elif overall_tok == "unknown":
        # Unknown with explicit can_proceed=True (e.g. offline auth unknown only) is non-blocking;
        # Unknown with can_proceed=False means critical premise cannot be verified -> insufficient_data.
        mapped = STATUS_SUCCESS if explicit_ready is True else STATUS_INSUFFICIENT_DATA
    else:
        mapped = map_legacy_status(raw_status)

    if mapped is None:
        if has_explicit_auth_block:
            mapped = STATUS_AUTHORIZATION_REQUIRED
        elif blocking_issues:
            # Classify blocking_issues by precedence
            classified = [classify_error(code=br.get("code"), message=br.get("message"))[0] for br in blocking_issues]
            if STATUS_FAILED in classified:
                mapped = STATUS_FAILED
            elif STATUS_AUTHORIZATION_REQUIRED in classified:
                mapped = STATUS_AUTHORIZATION_REQUIRED
            else:
                mapped = STATUS_INSUFFICIENT_DATA
        elif blocking_gaps:
            mapped = STATUS_INSUFFICIENT_DATA
        elif explicit_ready is False:
            mapped = STATUS_INSUFFICIENT_DATA
        else:
            mapped = STATUS_SUCCESS

    # Per-method partial executability: if items has >=1 executable and >=1 blocked, mark partial_success
    if items:
        exec_n = sum(1 for it in items if it["status"] == STATUS_SUCCESS)
        if 0 < exec_n < len(items) and not (overall_tok == "blocked" and explicit_ready is False):
            mapped = STATUS_PARTIAL_SUCCESS

    # Enforce blocking invariants (never pretend ready=True if blocking gaps/reasons exist and no partial success)
    if (blocking_gaps or blocking_issues) and mapped == STATUS_SUCCESS:
        if has_explicit_auth_block:
            mapped = STATUS_AUTHORIZATION_REQUIRED
        elif any(classify_error(code=br.get("code"), message=br.get("message"))[0] == STATUS_FAILED for br in blocking_issues):
            mapped = STATUS_FAILED
        else:
            mapped = STATUS_INSUFFICIENT_DATA

    if explicit_ready is not None:
        ready = explicit_ready
    elif mapped == STATUS_PARTIAL_SUCCESS:
        ready = True
    else:
        ready = mapped == STATUS_SUCCESS and not (blocking_gaps or blocking_issues)
    if mapped not in (STATUS_SUCCESS, STATUS_PARTIAL_SUCCESS):
        ready = False

    if overall_tok in ("ready", "ready_with_warnings", "partial_ready", "blocked", "unknown"):
        resolved_overall = "partial_ready" if (overall_tok == "blocked" and ready and mapped == STATUS_PARTIAL_SUCCESS) else overall_tok
    elif mapped == STATUS_PARTIAL_SUCCESS and ready:
        resolved_overall = "partial_ready"
    elif ready:
        resolved_overall = "ready_with_warnings" if (warnings_text or unknown_issues) else "ready"
    else:
        resolved_overall = "blocked"

    return {
        "schema_version": PREFLIGHT_SCHEMA_VERSION,
        "phase": "preflight",
        "execution_completed": False,
        "status": mapped,
        "overall_status": resolved_overall,
        "ready": ready,
        "can_proceed": ready,
        "authorization_state": auth_state,
        "items": items,
        "gaps": gaps,
        "blocking_reasons": blocking_issues,
        "unknowns": unknown_issues,
        "available_range": avail_range,
        "policy_guards": policy_guards,
        "checked_resources": checked_resources,
        "warnings": warnings_text,
    }, redacted


def normalize_preflight(preflight: Any) -> dict[str, Any] | None:
    """Normalize and sanitize a Group B PreflightSummary mapping or object."""
    cleaned, _ = _normalize_preflight_tracked(preflight)
    return cleaned


def _normalize_cache_reuse_tracked(cache_reuse: Any) -> tuple[dict[str, Any] | None, bool]:
    if cache_reuse is None:
        return None, False
    if hasattr(cache_reuse, "to_execution_status_summary") and callable(cache_reuse.to_execution_status_summary):
        cache_reuse = cache_reuse.to_execution_status_summary()
    elif hasattr(cache_reuse, "to_dict") and callable(cache_reuse.to_dict):
        cache_reuse = cache_reuse.to_dict()
    if not isinstance(cache_reuse, Mapping):
        return None, True

    redacted = any(isinstance(k, str) and is_sensitive_key(k) for k in cache_reuse)
    raw_dec = cache_reuse.get("decision") or cache_reuse.get("status")
    if isinstance(raw_dec, str):
        decision = _CACHE_DECISION_ALIASES.get(raw_dec.strip().lower(), "miss")
    elif cache_reuse.get("hit") is True or cache_reuse.get("reused") is True:
        decision = "hit"
    else:
        decision = "miss"

    hits: list[dict[str, Any]] = []
    raw_hits = cache_reuse.get("hits") or []
    if isinstance(raw_hits, Sequence) and not isinstance(raw_hits, (str, bytes)):
        for h in raw_hits:
            if hasattr(h, "to_dict") and callable(h.to_dict):
                h = h.to_dict()
            if not isinstance(h, Mapping):
                redacted = True
                continue
            if any(isinstance(k, str) and is_sensitive_key(k) for k in h):
                redacted = True
            res, r1 = _sanitize_text_tracked(h.get("resource", "unspecified"), max_length=160)
            kind, r2 = _sanitize_text_tracked(h.get("cache_kind", "other"), max_length=64)
            fp_raw = h.get("fingerprint") or h.get("sha256")
            fp = fp_raw.lower() if isinstance(fp_raw, str) and _SHA256_RE.fullmatch(fp_raw.lower()) else None
            dv_raw = h.get("data_version")
            dv, r3 = (_sanitize_text_tracked(dv_raw, max_length=120) if dv_raw is not None else (None, False))
            redacted = redacted or r1 or r2 or r3
            hit_entry: dict[str, Any] = {
                "cache_kind": kind or "other",
                "resource": res or "unspecified",
                "fingerprint": fp,
                "data_version": dv,
                "scope_verified": bool(h.get("scope_verified", False)),
                "reused": bool(h.get("reused", True)),
            }
            if isinstance(h.get("planned_reusable"), bool):
                hit_entry["planned_reusable"] = h["planned_reusable"]
            if isinstance(h.get("match_mode"), str) and h["match_mode"].strip():
                hit_entry["match_mode"] = sanitize_text(h["match_mode"], max_length=64)
            if isinstance(h.get("trim_applied"), bool):
                hit_entry["trim_applied"] = h["trim_applied"]
            if isinstance(h.get("scope_kinds"), Sequence) and not isinstance(h.get("scope_kinds"), (str, bytes)):
                hit_entry["scope_kinds"] = [
                    sanitize_text(sk, max_length=64) for sk in h["scope_kinds"] if isinstance(sk, str) and sk.strip()
                ]
            hits.append(hit_entry)

    misses: list[dict[str, Any]] = []
    raw_misses = cache_reuse.get("misses") or []
    if isinstance(raw_misses, Sequence) and not isinstance(raw_misses, (str, bytes)):
        for m in raw_misses:
            if hasattr(m, "to_dict") and callable(m.to_dict):
                m = m.to_dict()
            if not isinstance(m, Mapping):
                redacted = True
                continue
            if any(isinstance(k, str) and is_sensitive_key(k) for k in m):
                redacted = True
            res, r1 = _sanitize_text_tracked(m.get("resource", "unspecified"), max_length=160)
            kind, r2 = _sanitize_text_tracked(m.get("cache_kind", "other"), max_length=64)
            reason, r3 = _sanitize_text_tracked(m.get("reason", "other"), max_length=80)
            redacted = redacted or r1 or r2 or r3
            miss_entry: dict[str, Any] = {
                "cache_kind": kind or "other",
                "resource": res or "unspecified",
                "reason": reason or "other",
                "authorization_required": bool(m.get("authorization_required", False)),
            }
            if isinstance(m.get("detail_code"), str) and m["detail_code"].strip():
                miss_entry["detail_code"] = sanitize_text(m["detail_code"], max_length=80)
            misses.append(miss_entry)

    warnings: list[str] = []
    raw_warnings = cache_reuse.get("warnings") or []
    if isinstance(raw_warnings, Sequence) and not isinstance(raw_warnings, (str, bytes)):
        for w in raw_warnings:
            t, r_w = _sanitize_text_tracked(w, max_length=300)
            if t:
                warnings.append(t)
            redacted = redacted or r_w

    # Reconciled minimal fields from Group B/C alignment (covered_factors, covered_start/end, data_version, missing_*)
    covered_factors = [
        sanitize_text(f, max_length=120)
        for f in (cache_reuse.get("covered_factors") or [])
        if isinstance(f, str) and f.strip()
    ]
    missing_factors = [
        sanitize_text(f, max_length=120)
        for f in (cache_reuse.get("missing_factors") or [])
        if isinstance(f, str) and f.strip()
    ]
    missing_ranges, mr_red = (
        _sanitize_payload_tracked(cache_reuse["missing_ranges"])
        if isinstance(cache_reuse.get("missing_ranges"), Sequence)
        and not isinstance(cache_reuse.get("missing_ranges"), (str, bytes))
        else ([], False)
    )
    redacted = redacted or mr_red

    codes_count: int | None = None
    if isinstance(cache_reuse.get("codes_count"), int) and not isinstance(cache_reuse.get("codes_count"), bool):
        codes_count = max(0, cache_reuse["codes_count"])
    elif isinstance(cache_reuse.get("codes"), Sequence) and not isinstance(cache_reuse.get("codes"), (str, bytes)):
        codes_count = len(cache_reuse["codes"])
        redacted = True

    top_dv_raw = cache_reuse.get("data_version")
    top_dv, r_dv = (_sanitize_text_tracked(top_dv_raw, max_length=120) if top_dv_raw is not None else (None, False))
    cov_start = sanitize_text(cache_reuse["covered_start"], max_length=32) if isinstance(cache_reuse.get("covered_start"), str) else None
    cov_end = sanitize_text(cache_reuse["covered_end"], max_length=32) if isinstance(cache_reuse.get("covered_end"), str) else None
    redacted = redacted or r_dv

    explicit_reused = (
        cache_reuse.get("reused")
        if isinstance(cache_reuse.get("reused"), bool)
        else (cache_reuse.get("actually_reused") if isinstance(cache_reuse.get("actually_reused"), bool) else None)
    )
    explicit_hit = cache_reuse.get("hit") if isinstance(cache_reuse.get("hit"), bool) else None
    reused = explicit_reused if explicit_reused is not None else (
        explicit_hit if explicit_hit is not None else (
            decision in ("hit", "partial_hit") and (any(h["reused"] for h in hits) or bool(covered_factors))
        )
    )
    hit_flag = explicit_hit if explicit_hit is not None else (
        reused or (decision in ("hit", "partial_hit") and bool(cache_reuse.get("planned_reusable")))
    )
    verified_sha256 = (
        bool(cache_reuse.get("verified_sha256"))
        if isinstance(cache_reuse.get("verified_sha256"), bool)
        else (bool(hits) and all(h["fingerprint"] is not None for h in hits))
    )

    cache_auth_raw = cache_reuse.get("authorization_state")
    cache_auth: str | None = None
    if isinstance(cache_auth_raw, str):
        tok = cache_auth_raw.strip().lower()
        if tok in _AUTHORIZATION_STATE_SET:
            cache_auth = tok
        elif tok in ("rejected", "refused", "blocked"):
            cache_auth = "denied"

    out_cache: dict[str, Any] = {
        "schema_version": CACHE_REUSE_SCHEMA_VERSION,
        "decision": decision,
        "status": decision,
        "reused": reused,
        "hit": hit_flag,
        "verified_sha256": verified_sha256,
        "data_version": top_dv,
        "covered_factors": covered_factors,
        "covered_start": cov_start,
        "covered_end": cov_end,
        "codes_count": codes_count,
        "missing_factors": missing_factors,
        "missing_ranges": missing_ranges if isinstance(missing_ranges, list) else [],
        "hits": hits,
        "misses": misses,
        "warnings": warnings,
    }
    if isinstance(cache_reuse.get("planned_reusable"), bool):
        out_cache["planned_reusable"] = cache_reuse["planned_reusable"]
    if isinstance(cache_reuse.get("actually_reused"), bool):
        out_cache["actually_reused"] = cache_reuse["actually_reused"]
    if isinstance(cache_reuse.get("reuse_stage"), str) and cache_reuse["reuse_stage"].strip():
        out_cache["reuse_stage"] = sanitize_text(cache_reuse["reuse_stage"], max_length=64)
    if cache_auth is not None:
        out_cache["authorization_state"] = cache_auth
    return out_cache, redacted


def normalize_cache_reuse(cache_reuse: Any) -> dict[str, Any] | None:
    """Normalize and sanitize a Group C CacheReuseSummary mapping or object."""
    cleaned, _ = _normalize_cache_reuse_tracked(cache_reuse)
    return cleaned


# ---------------------------------------------------------------------------
# Anti-stale current-run artifact verification
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OutputSnapshot:
    """Pre-run snapshot of an output directory used to reject stale/reused artifacts."""

    root: str
    dir_existed: bool
    captured_at_ns: int
    files: dict[str, tuple[int, int, str]] = field(default_factory=dict)
    unsafe_entries: tuple[str, ...] = ()


@dataclass(frozen=True)
class ArtifactVerification:
    """Serializable result of verifying current-run output artifacts."""

    verified: bool
    status: str = "not_checked"
    run_id: str | None = None
    checked_count: int = 0
    verified_files: tuple[dict[str, Any], ...] = ()
    issues: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "verified": bool(self.verified),
            "status": self.status if self.status in ARTIFACT_STATUSES else "corrupt",
            "run_id": self.run_id,
            "checked_count": int(self.checked_count),
            "verified_files": [dict(item) for item in self.verified_files],
            "issues": [dict(item) for item in self.issues],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, allow_nan=False)


def _is_reparse_or_link(st: os.stat_result) -> bool:
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)


def _sha256_regular_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(_HASH_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _check_chain_no_links(target: Path, *, stop_at: Path | None = None) -> tuple[bool, str | None]:
    """Verify target and its parents up to stop_at contain no symlinks/reparse points."""
    try:
        abs_target = Path(os.path.abspath(target))
    except OSError:
        return False, "invalid_path"
    if ".." in target.parts or str(target).startswith(("\\\\", "//")):
        return False, "path_traversal_or_unc"
    if stop_at is not None:
        abs_root = Path(os.path.abspath(stop_at))
        try:
            rel = abs_target.relative_to(abs_root)
        except ValueError:
            return False, "path_escapes_root"
        current = abs_root
        try:
            root_st = current.lstat()
            if _is_reparse_or_link(root_st):
                return False, "symlink_or_reparse_point"
        except FileNotFoundError:
            pass
        for part in rel.parts:
            current = current / part
            try:
                st = current.lstat()
            except FileNotFoundError:
                continue
            if _is_reparse_or_link(st):
                return False, "symlink_or_reparse_point"
        return True, None

    # No stop_at: verify the target node itself and its direct parents that exist.
    for node in (*reversed(abs_target.parents), abs_target):
        try:
            st = node.lstat()
        except FileNotFoundError:
            continue
        if _is_reparse_or_link(st):
            return False, "symlink_or_reparse_point"
    return True, None


def snapshot_output_dir(output_dir: Path | str | None, *, max_files: int = 500) -> OutputSnapshot:
    """Capture pre-run directory state so unchanged old files are detected as stale."""
    now_ns = time.time_ns()
    if output_dir is None:
        return OutputSnapshot(root="", dir_existed=False, captured_at_ns=now_ns)
    root = Path(os.path.abspath(Path(output_dir)))
    try:
        st = root.lstat()
    except FileNotFoundError:
        return OutputSnapshot(root=str(root), dir_existed=False, captured_at_ns=now_ns)
    if _is_reparse_or_link(st) or not stat.S_ISDIR(st.st_mode):
        return OutputSnapshot(
            root=str(root),
            dir_existed=True,
            captured_at_ns=now_ns,
            unsafe_entries=(safe_relative_name(root),),
        )

    recorded: dict[str, tuple[int, int, str]] = {}
    unsafe: list[str] = []
    stack: list[Path] = [root]
    while stack and len(recorded) < max_files:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    child = Path(entry.path)
                    rel = safe_relative_name(child, root)
                    try:
                        cst = entry.stat(follow_symlinks=False)
                    except OSError:
                        unsafe.append(rel or entry.name)
                        continue
                    if _is_reparse_or_link(cst):
                        unsafe.append(rel or entry.name)
                        continue
                    if stat.S_ISDIR(cst.st_mode):
                        stack.append(child)
                    elif stat.S_ISREG(cst.st_mode):
                        if len(recorded) >= max_files:
                            break
                        try:
                            digest = _sha256_regular_file(child)
                            recorded[rel] = (int(cst.st_size), int(cst.st_mtime_ns), digest)
                        except OSError:
                            unsafe.append(rel or entry.name)
                    else:
                        unsafe.append(rel or entry.name)
        except OSError:
            unsafe.append(safe_relative_name(current, root) or current.name)

    return OutputSnapshot(
        root=str(root),
        dir_existed=True,
        captured_at_ns=now_ns,
        files=recorded,
        unsafe_entries=tuple(sorted(set(unsafe))),
    )


def _strict_parse_json_file(path: Path) -> Any:
    with path.open("rb") as stream:
        raw = stream.read(_MAX_JSON_ARTIFACT_BYTES + 1)
    if len(raw) > _MAX_JSON_ARTIFACT_BYTES:
        raise _report_json.ArtifactSizeLimitExceeded("legacy_json_bytes")
    return json.loads(
        raw.decode("utf-8-sig"),
        object_pairs_hook=_report_json.reject_duplicate_keys,
        parse_constant=_report_json.reject_non_finite,
        parse_float=_report_json.finite_float,
    )


def _report_writer_digest(path: Path) -> str:
    with path.open("rb") as stream:
        record = stream.read(66)
    if not re.fullmatch(rb"[0-9a-f]{64}\n", record):
        raise ValueError("invalid_report_sha256")
    return record[:64].decode("ascii")


def _bump_artifact_status(current: str, candidate: str) -> str:
    if _ARTIFACT_SEVERITY.get(candidate, 0) > _ARTIFACT_SEVERITY.get(current, 0):
        return candidate
    return current


def verify_run_artifacts(
    output_dir: Path | str | None,
    *,
    required_files: Sequence[str] = (),
    declared_files: Mapping[str, Path | str] | Sequence[Path | str] | None = None,
    before_snapshot: OutputSnapshot | None = None,
    started_at_ns: int | None = None,
    mtime_tolerance_sec: float = 2.0,
    run_id: str | None = None,
    expected_sha256: Mapping[str, str] | None = None,
    expected_metadata: Mapping[str, Any] | None = None,
    require_fresh_dir: bool = False,
    allow_empty_files: bool = False,
    failure_markers: Sequence[str] = DEFAULT_FAILURE_MARKERS,
    check_json_valid: bool = True,
    project_root: Path | str | None = None,
) -> ArtifactVerification:
    """Verify that current-run artifacts exist, are safe, intact, and not stale."""
    if output_dir is None:
        return ArtifactVerification(
            verified=False,
            status="missing",
            run_id=run_id,
            checked_count=0,
            issues=({"code": "missing_output_dir", "target": "", "message": "未提供本次运行产物目录"},),
        )

    out_path = Path(output_dir)
    issues: list[dict[str, Any]] = []
    verified_files: list[dict[str, Any]] = []
    status = "verified"

    root_guard = Path(os.path.abspath(Path(project_root))) if project_root is not None else None
    ok_dir, dir_err = _check_chain_no_links(out_path, stop_at=root_guard)
    if not ok_dir:
        return ArtifactVerification(
            verified=False,
            status="unsafe_path",
            run_id=run_id,
            checked_count=0,
            issues=({
                "code": dir_err or "unsafe_output_dir",
                "target": safe_relative_name(out_path, root_guard),
                "message": "产物目录路径不安全（包含符号链接、重解析点或越界路径）",
            },),
        )

    abs_out = Path(os.path.abspath(out_path))
    if require_fresh_dir and before_snapshot is not None and before_snapshot.dir_existed:
        status = _bump_artifact_status(status, "stale")
        issues.append({
            "code": "stale_output_dir",
            "target": safe_relative_name(abs_out, root_guard),
            "message": "输出目录在本次运行前已存在，禁止复用旧输出目录",
        })

    try:
        dir_st = abs_out.lstat()
    except FileNotFoundError:
        return ArtifactVerification(
            verified=False,
            status="missing",
            run_id=run_id,
            checked_count=0,
            issues=({
                "code": "output_dir_missing",
                "target": safe_relative_name(abs_out, root_guard),
                "message": "本次运行输出目录不存在",
            },),
        )
    if _is_reparse_or_link(dir_st) or not stat.S_ISDIR(dir_st.st_mode):
        return ArtifactVerification(
            verified=False,
            status="unsafe_path",
            run_id=run_id,
            checked_count=0,
            issues=({
                "code": "output_dir_not_regular_dir",
                "target": safe_relative_name(abs_out, root_guard),
                "message": "输出路径不是常规本地目录",
            },),
        )

    # Check failure markers (e.g. FAILED.txt, .xyquant.partial)
    for marker in failure_markers:
        marker_path = abs_out / marker
        try:
            marker_path.lstat()
            status = _bump_artifact_status(status, "failed_marker")
            issues.append({
                "code": "artifact_failed_marker",
                "target": safe_relative_name(marker_path, abs_out),
                "message": f"输出目录存在失败标记文件：{marker}",
            })
        except FileNotFoundError:
            pass

    # Build deduplicated list of (target_path, safe_rel_label) to verify
    targets: list[tuple[Path, str]] = []
    seen_labels: set[str] = set()

    def _add_target(candidate: Path | str, label_hint: str | None = None) -> None:
        raw_p = Path(candidate)
        resolved_cand = raw_p if raw_p.is_absolute() else (abs_out / raw_p)
        label = label_hint or safe_relative_name(resolved_cand, abs_out) or safe_relative_name(raw_p)
        if label in seen_labels:
            return
        seen_labels.add(label)
        targets.append((resolved_cand, label))

    for req in required_files:
        _add_target(req, req.replace("\\", "/").lstrip("./"))

    if declared_files is not None:
        if isinstance(declared_files, Mapping):
            for name, path_val in declared_files.items():
                if isinstance(path_val, (str, Path)):
                    _add_target(path_val, str(name).replace("\\", "/"))
        elif isinstance(declared_files, Sequence) and not isinstance(declared_files, (str, bytes)):
            for item in declared_files:
                if isinstance(item, (str, Path)):
                    _add_target(item)

    discover = not targets
    report_digest = None
    digest_name = _report_json.REPORT_DIGEST_FILE
    if discover or any(Path(os.path.abspath(path)) == abs_out / "report.json" for path, _ in targets):
        digest_path = abs_out / digest_name
        try:
            digest_stat = digest_path.lstat()
        except FileNotFoundError:
            pass  # RC15 bundles do not carry a writer digest.
        except OSError:
            status = _bump_artifact_status(status, "corrupt")
            issues.append({"code": "artifact_unreadable", "target": digest_name, "message": "无法读取报告摘要文件"})
        else:
            if _is_reparse_or_link(digest_stat) or not stat.S_ISREG(digest_stat.st_mode):
                status = _bump_artifact_status(status, "unsafe_path")
                issues.append({
                    "code": "artifact_not_regular_file", "target": digest_name,
                    "message": "报告摘要须为常规本地文件",
                })
            else:
                try:
                    report_digest = _report_writer_digest(digest_path)
                except (OSError, ValueError):
                    status = _bump_artifact_status(status, "corrupt")
                    issues.append({
                        "code": "invalid_report_sha256", "target": digest_name,
                        "message": "报告写出摘要无效或无法读取",
                    })

    if discover:
        # Discover regular non-marker files directly in output_dir (shallow + recursive up to 100)
        marker_set = set(failure_markers)
        discovered = 0
        for root_walk, dirs, files in os.walk(abs_out, followlinks=False):
            # Refuse symlinked subdirectories
            for d in list(dirs):
                dp = Path(root_walk) / d
                try:
                    if _is_reparse_or_link(dp.lstat()):
                        dirs.remove(d)
                except OSError:
                    dirs.remove(d)
            for fname in sorted(files):
                if fname in marker_set or (Path(root_walk) == abs_out and fname == digest_name):
                    continue
                fp = Path(root_walk) / fname
                _add_target(fp, safe_relative_name(fp, abs_out))
                discovered += 1
                if discovered >= 100:
                    break
            if discovered >= 100:
                break
        if report_digest is not None:
            _add_target("report.json")

    if not targets:
        status = _bump_artifact_status(status, "missing")
        issues.append({
            "code": "no_artifacts_found",
            "target": safe_relative_name(abs_out, root_guard),
            "message": "输出目录中未发现任何本次产物文件",
        })
        return ArtifactVerification(
            verified=False,
            status=status,
            run_id=run_id,
            checked_count=0,
            verified_files=(),
            issues=tuple(issues),
        )

    expected_hashes = {
        k.replace("\\", "/"): v.lower()
        for k, v in (expected_sha256 or {}).items()
        if isinstance(k, str) and isinstance(v, str)
    }
    tolerance_ns = int(max(0.0, float(mtime_tolerance_sec)) * 1_000_000_000)
    checked_count = 0
    metadata_checked = False

    for target_path, rel_label in targets:
        checked_count += 1
        ok_path, path_err = _check_chain_no_links(target_path, stop_at=abs_out)
        if not ok_path:
            status = _bump_artifact_status(status, "unsafe_path")
            issues.append({
                "code": path_err or "unsafe_artifact_path",
                "target": safe_relative_name(rel_label),
                "message": "产物文件路径越出本次输出目录或包含链接",
            })
            continue

        try:
            fst = target_path.lstat()
        except FileNotFoundError:
            status = _bump_artifact_status(status, "missing")
            issues.append({
                "code": "artifact_missing",
                "target": safe_relative_name(target_path, abs_out) or safe_relative_name(rel_label),
                "message": f"缺少预期产物文件：{safe_relative_name(rel_label)}",
            })
            continue

        if _is_reparse_or_link(fst) or not stat.S_ISREG(fst.st_mode):
            status = _bump_artifact_status(status, "unsafe_path")
            issues.append({
                "code": "artifact_not_regular_file",
                "target": safe_relative_name(target_path, abs_out) or safe_relative_name(rel_label),
                "message": "产物条目不是常规文件",
            })
            continue

        canonical_rel = safe_relative_name(target_path, abs_out)
        size = int(fst.st_size)
        mtime_ns = int(fst.st_mtime_ns)
        json_target = check_json_valid and target_path.suffix.lower() == ".json"
        is_report = canonical_rel == "report.json"
        stream_report = json_target and is_report

        if not allow_empty_files and size == 0:
            status = _bump_artifact_status(status, "corrupt")
            issues.append({
                "code": "empty_artifact",
                "target": canonical_rel,
                "message": f"产物文件为空：{canonical_rel}",
            })
            continue

        streamed = None
        try:
            if stream_report:
                if size > _report_json.MAX_REPORT_BYTES:
                    raise _report_json.ArtifactSizeLimitExceeded("total_bytes")
                with target_path.open("rb") as stream:
                    streamed = _report_json.read_report_json(stream, expected_metadata or {})
                digest = streamed[0]
            else:
                digest = _sha256_regular_file(target_path)
        except _report_json.ArtifactSizeLimitExceeded as exc:
            status = _bump_artifact_status(status, "size_limit_exceeded")
            issues.append({
                "code": _report_json.LIMIT_CODE, "target": canonical_rel, "message": str(exc),
            })
            continue
        except OSError:
            status = _bump_artifact_status(status, "corrupt")
            issues.append({
                "code": "artifact_unreadable",
                "target": canonical_rel,
                "message": f"无法读取产物文件：{canonical_rel}",
            })
            continue
        except (ValueError, RecursionError) as exc:
            status = _bump_artifact_status(status, "corrupt")
            issues.append({
                "code": "invalid_json_artifact", "target": canonical_rel,
                "message": f"JSON 产物解析失败或含非法数值：{canonical_rel} ({sanitize_text(exc, max_length=80)})",
            })
            continue

        file_ok = True

        # Anti-stale check 1: unchanged from pre-run snapshot
        if before_snapshot is not None and canonical_rel in before_snapshot.files:
            prev_size, prev_mtime_ns, prev_sha = before_snapshot.files[canonical_rel]
            if (size, mtime_ns, digest) == (prev_size, prev_mtime_ns, prev_sha):
                status = _bump_artifact_status(status, "stale")
                issues.append({
                    "code": "stale_artifact",
                    "target": canonical_rel,
                    "message": f"检测到未更新的旧产物文件：{canonical_rel}",
                })
                file_ok = False

        # Anti-stale check 2: mtime predates current run start
        if started_at_ns is not None and mtime_ns < (started_at_ns - tolerance_ns):
            status = _bump_artifact_status(status, "stale")
            issues.append({
                "code": "mtime_predates_run",
                "target": canonical_rel,
                "message": f"产物修改时间早于本次运行开始时间：{canonical_rel}",
            })
            file_ok = False

        # Expected checksum check
        exp_hash = expected_hashes.get(canonical_rel) or expected_hashes.get(rel_label)
        writer_hash = report_digest if is_report else None
        if (exp_hash is not None and digest != exp_hash) or (writer_hash is not None and digest != writer_hash):
            status = _bump_artifact_status(status, "corrupt")
            issues.append({
                "code": "checksum_mismatch",
                "target": canonical_rel,
                "message": f"产物 SHA-256 校验不一致：{canonical_rel}",
            })
            file_ok = False

        # JSON validity, run_id binding, and expected_metadata check
        if json_target:
            is_object = False
            embedded_run_id = None
            mismatches = ()
            try:
                if streamed is not None:
                    _, is_object, embedded_run_id, mismatches = streamed
                else:
                    parsed = _strict_parse_json_file(target_path)
                    is_object = isinstance(parsed, dict)
                    if is_object:
                        embedded_run_id = parsed.get("run_id")
                        if embedded_run_id is None and isinstance(parsed.get(EXECUTION_STATUS_KEY), Mapping):
                            embedded_run_id = parsed[EXECUTION_STATUS_KEY].get("run_id")
                        mismatches = tuple(
                            key for key, value in (expected_metadata or {}).items()
                            if key in parsed and parsed[key] != value
                        )
            except _report_json.ArtifactSizeLimitExceeded as exc:
                status = _bump_artifact_status(status, "size_limit_exceeded")
                issues.append({
                    "code": _report_json.LIMIT_CODE, "target": canonical_rel, "message": str(exc),
                })
                file_ok = False
            except (OSError, ValueError, RecursionError) as exc:
                status = _bump_artifact_status(status, "corrupt")
                issues.append({
                    "code": "invalid_json_artifact",
                    "target": canonical_rel,
                    "message": f"JSON 产物解析失败或含非法数值：{canonical_rel} ({sanitize_text(exc, max_length=80)})",
                })
                file_ok = False

            if is_object:
                if run_id is not None and embedded_run_id is not None and embedded_run_id != run_id:
                    status = _bump_artifact_status(status, "stale")
                    issues.append({
                        "code": "run_id_mismatch",
                        "target": canonical_rel,
                        "message": f"产物 run_id 与本次运行不匹配：{canonical_rel}",
                    })
                    file_ok = False

                if expected_metadata and target_path.name in ("metadata.json", "report.json", "summary.json"):
                    metadata_checked = True
                    for mk in expected_metadata:
                        if mk in mismatches:
                            status = _bump_artifact_status(status, "stale")
                            issues.append({
                                "code": "artifact_metadata_mismatch",
                                "target": canonical_rel,
                                "message": f"产物元数据字段 {mk} 与本次请求不一致，疑似旧产物",
                            })
                            file_ok = False

        if file_ok:
            verified_files.append({
                "name": canonical_rel,
                "size": size,
                "sha256": digest,
            })

    if expected_metadata and not metadata_checked and status == "verified":
        # If caller explicitly asked to validate metadata fields but no metadata JSON was among targets
        status = _bump_artifact_status(status, "missing")
        issues.append({
            "code": "expected_metadata_not_found",
            "target": "metadata.json",
            "message": "未找到用于核对本次请求的元数据 JSON 文件",
        })

    return ArtifactVerification(
        verified=(status == "verified" and len(verified_files) > 0),
        status=status,
        run_id=run_id,
        checked_count=checked_count,
        verified_files=tuple(verified_files),
        issues=tuple(issues),
    )


# ---------------------------------------------------------------------------
# Core ExecutionItem & ExecutionStatus models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExecutionItem:
    """Status of a single requested sub-item (e.g. barra, brinson, factors, holdings)."""

    name: str
    status: str
    legacy_status: str | None = None
    reason_code: str | None = None
    message: str | None = None
    produced_result: bool = False
    artifact_verified: bool | None = None
    gaps: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "legacy_status": self.legacy_status,
            "reason_code": self.reason_code,
            "message": self.message,
            "produced_result": bool(self.produced_result),
            "artifact_verified": self.artifact_verified,
            "gaps": [dict(g) for g in self.gaps],
        }


def _coerce_item_tracked(raw: Any) -> tuple[ExecutionItem, bool]:
    redacted = False
    if isinstance(raw, ExecutionItem):
        name, r1 = _sanitize_text_tracked(raw.name, max_length=120)
        msg, r2 = (_sanitize_text_tracked(raw.message) if raw.message is not None else (None, False))
        rc, r3 = (_sanitize_text_tracked(raw.reason_code, max_length=80) if raw.reason_code is not None else (None, False))
        ls, r4 = (_sanitize_text_tracked(raw.legacy_status, max_length=80) if raw.legacy_status is not None else (None, False))
        norm_gaps: list[dict[str, Any]] = []
        for g in raw.gaps:
            ng, rg = _normalize_gap_tracked(g)
            norm_gaps.append(ng)
            redacted = redacted or rg
        status = raw.status if raw.status in _STATUS_SET else (map_legacy_status(raw.status) or STATUS_FAILED)
        redacted = redacted or r1 or r2 or r3 or r4
        return ExecutionItem(
            name=name or "item",
            status=status,
            legacy_status=ls,
            reason_code=rc,
            message=msg,
            produced_result=bool(raw.produced_result),
            artifact_verified=raw.artifact_verified,
            gaps=tuple(norm_gaps),
        ), redacted

    if hasattr(raw, "to_dict") and callable(raw.to_dict):
        raw = raw.to_dict()
    if not isinstance(raw, Mapping):
        msg, _ = _sanitize_text_tracked(raw)
        return ExecutionItem(name="item", status=STATUS_FAILED, reason_code="invalid_item", message=msg), True

    if any(isinstance(k, str) and is_sensitive_key(k) for k in raw):
        redacted = True
    name, r1 = _sanitize_text_tracked(raw.get("name", "item"), max_length=120)
    raw_st = raw.get("status")
    raw_legacy = raw.get("legacy_status")
    msg_raw = raw.get("message")
    rc_raw = raw.get("reason_code") or raw.get("code")
    msg, r2 = (_sanitize_text_tracked(msg_raw) if msg_raw is not None else (None, False))
    rc, r3 = (_sanitize_text_tracked(rc_raw, max_length=80) if rc_raw is not None else (None, False))
    ls, r4 = (_sanitize_text_tracked(raw_legacy, max_length=80) if raw_legacy is not None else (None, False))

    status = raw_st if isinstance(raw_st, str) and raw_st in _STATUS_SET else map_legacy_status(raw_st)
    if status is None:
        status, inferred_rc = classify_error(code=rc, message=msg)
        rc = rc or inferred_rc

    norm_gaps = []
    raw_gaps = raw.get("gaps") or []
    if isinstance(raw_gaps, Sequence) and not isinstance(raw_gaps, (str, bytes)):
        for g in raw_gaps:
            ng, rg = _normalize_gap_tracked(g)
            norm_gaps.append(ng)
            redacted = redacted or rg

    produced = raw.get("produced_result")
    if not isinstance(produced, bool):
        produced = status in USABLE_STATUSES

    av = raw.get("artifact_verified")
    if av is not None and not isinstance(av, bool):
        av = None

    redacted = redacted or r1 or r2 or r3 or r4
    return ExecutionItem(
        name=name or "item",
        status=status,
        legacy_status=ls or (raw_st if isinstance(raw_st, str) else None),
        reason_code=rc,
        message=msg,
        produced_result=produced,
        artifact_verified=av,
        gaps=tuple(norm_gaps),
    ), redacted


@dataclass(frozen=True)
class ExecutionStatus:
    """Unified, strictly JSON-serializable execution status envelope (v1)."""

    status: str | None
    ok: bool
    usable_result: bool
    exit_code: int | None = None
    legacy_status: str | None = None
    authorization_state: str | None = None
    entry: str | None = None
    operation: str | None = None
    run_id: str | None = None
    reason_code: str | None = None
    message: str | None = None
    counts: dict[str, int] = field(default_factory=dict)
    items: tuple[ExecutionItem, ...] = ()
    artifacts: ArtifactVerification = field(
        default_factory=lambda: ArtifactVerification(verified=False, status="not_checked")
    )
    gaps: tuple[dict[str, Any], ...] = ()
    preflight: dict[str, Any] | None = None
    cache_reuse: dict[str, Any] | None = None
    warnings: tuple[str, ...] = ()
    redactions_applied: bool = False
    phase: str = "execution"
    execution_completed: bool = True
    preflight_status: str | None = None
    can_proceed: bool | None = None
    schema_version: str = SCHEMA_VERSION

    @classmethod
    def from_preflight(
        cls,
        preflight: Mapping[str, Any] | Any,
        *,
        entry: str | None = None,
        operation: str | None = None,
        run_id: str | None = None,
        cache_reuse: Mapping[str, Any] | Any = None,
    ) -> "ExecutionStatus":
        """Construct an ExecutionStatus directly from a Group B PreflightResult/dict.

        Unexecuted ready / ready_with_warnings / partial_ready preflights NEVER emit
        ``status="success"`` / ``"partial_success"``, ``ok=True``, ``usable_result=True``,
        or ``execution_completed=True``.
        """
        return preflight_to_execution_status(
            preflight,
            entry=entry,
            operation=operation,
            run_id=run_id,
            cache_reuse=cache_reuse,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "phase": self.phase,
            "execution_completed": bool(self.execution_completed),
            "preflight_status": self.preflight_status,
            "can_proceed": self.can_proceed,
            "status": self.status,
            "ok": bool(self.ok),
            "usable_result": bool(self.usable_result),
            "exit_code": self.exit_code,
            "legacy_status": self.legacy_status,
            "authorization_state": self.authorization_state,
            "entry": self.entry,
            "operation": self.operation,
            "run_id": self.run_id,
            "reason_code": self.reason_code,
            "message": self.message,
            "counts": dict(self.counts),
            "items": [item.to_dict() for item in self.items],
            "artifacts": self.artifacts.to_dict(),
            "gaps": [dict(g) for g in self.gaps],
            "preflight": dict(self.preflight) if self.preflight is not None else None,
            "cache_reuse": dict(self.cache_reuse) if self.cache_reuse is not None else None,
            "warnings": list(self.warnings),
            "redactions_applied": bool(self.redactions_applied),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, allow_nan=False)


def _compute_counts(items: Sequence[ExecutionItem], final_status: str | None) -> dict[str, int]:
    counts = {
        "requested": len(items),
        "succeeded": 0,
        "partial_success": 0,
        "insufficient_data": 0,
        "no_result": 0,
        "authorization_required": 0,
        "retryable_error": 0,
        "failed": 0,
    }
    key_map = {
        STATUS_SUCCESS: "succeeded",
        STATUS_PARTIAL_SUCCESS: "partial_success",
        STATUS_INSUFFICIENT_DATA: "insufficient_data",
        STATUS_NO_RESULT: "no_result",
        STATUS_AUTHORIZATION_REQUIRED: "authorization_required",
        STATUS_RETRYABLE_ERROR: "retryable_error",
        STATUS_FAILED: "failed",
    }
    if items:
        for it in items:
            bucket = key_map.get(it.status)
            if bucket is not None:
                counts[bucket] += 1
    else:
        counts["requested"] = 1
        bucket = key_map.get(final_status) if final_status is not None else None
        if bucket is not None:
            counts[bucket] = 1
    return counts


def _aggregate_items_status(items: Sequence[ExecutionItem]) -> tuple[str, str | None, str | None]:
    statuses = [it.status for it in items]
    succeeded_n = sum(1 for st in statuses if st == STATUS_SUCCESS)
    partial_n = sum(1 for st in statuses if st == STATUS_PARTIAL_SUCCESS)
    total = len(items)

    if succeeded_n == total:
        return STATUS_SUCCESS, None, None
    if succeeded_n > 0 or partial_n > 0:
        first_issue = next((it for it in items if it.status != STATUS_SUCCESS), None)
        rc = "partial_items_failed"
        msg = (
            f"部分请求分项完成（{succeeded_n}/{total} 成功），"
            f"未完成项：{first_issue.name}" if first_issue else "部分请求分项完成"
        )
        return STATUS_PARTIAL_SUCCESS, rc, msg

    # Zero succeeded items: pick highest-precedence non-success status
    for candidate in NON_SUCCESS_PRECEDENCE:
        hit = next((it for it in items if it.status == candidate), None)
        if hit is not None:
            return candidate, hit.reason_code or candidate, hit.message
    return STATUS_FAILED, "execution_failed", None


def _coerce_artifacts(artifacts: ArtifactVerification | Mapping[str, Any] | None) -> ArtifactVerification:
    if artifacts is None:
        return ArtifactVerification(verified=False, status="not_checked")
    if isinstance(artifacts, ArtifactVerification):
        return artifacts
    if isinstance(artifacts, Mapping):
        st = artifacts.get("status", "not_checked")
        if st not in ARTIFACT_STATUSES:
            st = "corrupt"
        verified_files = tuple(
            sanitize_payload(f) for f in (artifacts.get("verified_files") or ()) if isinstance(f, Mapping)
        )
        issues = tuple(
            sanitize_payload(i) for i in (artifacts.get("issues") or ()) if isinstance(i, Mapping)
        )
        return ArtifactVerification(
            verified=bool(artifacts.get("verified", st == "verified")),
            status=st,
            run_id=sanitize_text(artifacts["run_id"], max_length=120) if artifacts.get("run_id") else None,
            checked_count=int(artifacts.get("checked_count", len(verified_files))),
            verified_files=verified_files,
            issues=issues,
        )
    return ArtifactVerification(
        verified=False,
        status="corrupt",
        issues=({"code": "invalid_artifact_object", "target": "", "message": "产物校验对象格式无效"},),
    )


def evaluate_execution_status(
    *,
    entry: str | None = None,
    operation: str | None = None,
    exit_code: int | None = None,
    status: str | None = None,
    legacy_status: str | None = None,
    items: Sequence[ExecutionItem | Mapping[str, Any]] = (),
    artifacts: ArtifactVerification | Mapping[str, Any] | None = None,
    require_artifacts: bool = False,
    preflight: Mapping[str, Any] | Any = None,
    cache_reuse: Mapping[str, Any] | Any = None,
    gaps: Sequence[Mapping[str, Any] | Any] = (),
    error_code: str | None = None,
    error_message: str | None = None,
    error_details: Mapping[str, Any] | None = None,
    reason_code: str | None = None,
    message: str | None = None,
    warnings: Sequence[str] = (),
    run_id: str | None = None,
    authorization_state: str | None = None,
    business_confirmed: bool | None = None,
) -> ExecutionStatus:
    """Deterministically evaluate the canonical RC15 execution status.

    Combines requested items, business result, preflight/gaps, cache reuse,
    current-run artifact verification, and exit code (never exit code alone).
    """
    redacted = False

    # Normalize inputs with privacy sanitization
    clean_entry, r_e = (_sanitize_text_tracked(entry, max_length=80) if entry is not None else (None, False))
    clean_op, r_o = (_sanitize_text_tracked(operation, max_length=80) if operation is not None else (None, False))
    clean_run_id, r_rid = (_sanitize_text_tracked(run_id, max_length=120) if run_id is not None else (None, False))
    clean_legacy, r_ls = (
        _sanitize_text_tracked(legacy_status, max_length=80) if legacy_status is not None else (None, False)
    )
    clean_msg, r_m = (_sanitize_text_tracked(message) if message is not None else (None, False))
    clean_err_msg, r_em = (_sanitize_text_tracked(error_message) if error_message is not None else (None, False))
    clean_rc, r_rc = (_sanitize_text_tracked(reason_code, max_length=80) if reason_code is not None else (None, False))
    redacted = any((r_e, r_o, r_rid, r_ls, r_m, r_em, r_rc))

    if isinstance(error_details, Mapping) and any(isinstance(k, str) and is_sensitive_key(k) for k in error_details):
        redacted = True

    coerced_items: list[ExecutionItem] = []
    for raw_item in items:
        it, it_red = _coerce_item_tracked(raw_item)
        coerced_items.append(it)
        redacted = redacted or it_red

    norm_preflight, pf_red = _normalize_preflight_tracked(preflight)
    norm_cache, cr_red = _normalize_cache_reuse_tracked(cache_reuse)
    redacted = redacted or pf_red or cr_red

    norm_gaps: list[dict[str, Any]] = []
    for g in gaps:
        ng, g_red = _normalize_gap_tracked(g)
        norm_gaps.append(ng)
        redacted = redacted or g_red

    # Include preflight gaps at top level (deduped by (kind, resource, message))
    if norm_preflight is not None:
        seen_gap_keys = {(g["kind"], g["resource"], g["message"]) for g in norm_gaps}
        for pg in norm_preflight["gaps"]:
            key = (pg["kind"], pg["resource"], pg["message"])
            if key not in seen_gap_keys:
                norm_gaps.append(pg)
                seen_gap_keys.add(key)

    clean_warnings: list[str] = []
    for w in warnings:
        tw, rw = _sanitize_text_tracked(w, max_length=300)
        if tw:
            clean_warnings.append(tw)
        redacted = redacted or rw

    art = _coerce_artifacts(artifacts)
    if clean_run_id is None and art.run_id is not None:
        clean_run_id = art.run_id

    norm_exit: int | None = exit_code if isinstance(exit_code, int) and not isinstance(exit_code, bool) else None

    # Step 1: Determine business/preflight/item candidate status
    cand_status: str | None = None
    cand_reason: str | None = clean_rc
    cand_message: str | None = clean_msg

    if coerced_items:
        cand_status, item_rc, item_msg = _aggregate_items_status(coerced_items)
        cand_reason = cand_reason or item_rc
        cand_message = cand_message or item_msg
    else:
        explicit_status = status if isinstance(status, str) and status in _STATUS_SET else map_legacy_status(status)
        mapped_legacy = map_legacy_status(clean_legacy)

        # Preflight blocking check (when no explicit usable result overrides)
        if norm_preflight is not None and not norm_preflight["ready"]:
            pf_st = norm_preflight["status"]
            if pf_st in _STATUS_SET and pf_st != STATUS_SUCCESS:
                cand_status = pf_st
                first_pf_gap = next((g for g in norm_preflight["gaps"] if g["severity"] == "blocking"), None)
                cand_reason = cand_reason or (first_pf_gap["kind"] if first_pf_gap else pf_st)
                cand_message = cand_message or (first_pf_gap["message"] if first_pf_gap else None)

        # Explicit error code/message classification
        if cand_status is None and (error_code is not None or clean_err_msg):
            err_st, err_rc = classify_error(code=error_code, message=error_message, details=error_details)
            cand_status = err_st
            cand_reason = cand_reason or err_rc
            cand_message = cand_message or clean_err_msg

        # Explicit canonical status or legacy status
        if cand_status is None:
            if explicit_status is not None:
                cand_status = explicit_status
            elif mapped_legacy is not None:
                cand_status = mapped_legacy
                if mapped_legacy != STATUS_SUCCESS and cand_reason is None and clean_legacy:
                    cand_reason = clean_legacy.strip().lower()

        # Blocking gaps check (even if legacy said success or was absent)
        blocking_gaps = [g for g in norm_gaps if g["severity"] == "blocking"]
        if blocking_gaps and cand_status in (None, STATUS_SUCCESS):
            has_auth = any(g["authorization_required"] for g in blocking_gaps)
            cand_status = STATUS_AUTHORIZATION_REQUIRED if has_auth else STATUS_INSUFFICIENT_DATA
            cand_reason = cand_reason or blocking_gaps[0]["kind"]
            cand_message = cand_message or blocking_gaps[0]["message"]

        # Unconfirmed business result guard (NEVER judge success from exit_code == 0 alone!)
        if cand_status is None:
            if business_confirmed is True and (norm_exit is None or norm_exit == 0):
                cand_status = STATUS_SUCCESS
            elif norm_exit is not None and norm_exit != 0:
                cand_status = STATUS_FAILED
                cand_reason = cand_reason or "nonzero_exit_code"
                cand_message = cand_message or f"命令以非零退出码结束（exit_code={norm_exit}）"
            else:
                cand_status = STATUS_FAILED
                cand_reason = cand_reason or "unconfirmed_business_result"
                cand_message = cand_message or "缺少可核验的业务结果状态，不能仅凭退出码判定成功"

    # A global preflight veto overrides successful items. Executable partial
    # preflights still allow successful methods to contribute usable results.
    if norm_preflight is not None and not norm_preflight["can_proceed"] and cand_status in USABLE_STATUSES:
        pf_status = norm_preflight["status"]
        cand_status = pf_status if pf_status in NON_SUCCESS_PRECEDENCE else STATUS_INSUFFICIENT_DATA
        pf_gap = next((g for g in norm_preflight["gaps"] if g["severity"] == "blocking"), None)
        pf_issue = next(iter(norm_preflight["blocking_reasons"]), None)
        cand_reason = (pf_issue or {}).get("code") or (pf_gap or {}).get("kind") or "preflight_blocked"
        cand_message = (pf_issue or {}).get("message") or (pf_gap or {}).get("message") or "前置数据预检未通过"

    # Cross-check blocking gaps when items all reported success.
    if coerced_items and cand_status == STATUS_SUCCESS:
        blocking_gaps = [g for g in norm_gaps if g["severity"] == "blocking"]
        if blocking_gaps:
            has_auth = any(g["authorization_required"] for g in blocking_gaps)
            cand_status = STATUS_AUTHORIZATION_REQUIRED if has_auth else STATUS_INSUFFICIENT_DATA
            cand_reason = cand_reason or (blocking_gaps[0]["kind"] if blocking_gaps else "preflight_blocked")
            cand_message = cand_message or (blocking_gaps[0]["message"] if blocking_gaps else "前置数据预检未通过")

    # Step 3: Cross-check exit code (nonzero exit code can NEVER be complete success)
    if norm_exit is not None and norm_exit != 0 and cand_status == STATUS_SUCCESS:
        if error_code is not None or clean_err_msg:
            cand_status, err_rc = classify_error(code=error_code, message=error_message, details=error_details)
            cand_reason = cand_reason or err_rc
            cand_message = cand_message or clean_err_msg
        else:
            cand_status = STATUS_FAILED
            cand_reason = cand_reason or "nonzero_exit_code"
            cand_message = cand_message or f"命令退出码为 {norm_exit}，不能判定为成功"

    # Step 4: Current-run artifact integrity gate (anti-stale, anti-corrupt, anti-FAILED.txt)
    if art.status in _ARTIFACT_BLOCKING_STATUSES:
        first_art_issue = art.issues[0] if art.issues else {}
        cand_status = STATUS_FAILED
        cand_reason = first_art_issue.get("code") or f"artifact_{art.status}"
        cand_message = first_art_issue.get("message") or f"本次运行产物校验未通过（{art.status}）"
    elif art.status == "missing" and (require_artifacts or cand_status in USABLE_STATUSES):
        if cand_status in USABLE_STATUSES:
            first_art_issue = art.issues[0] if art.issues else {}
            cand_status = STATUS_FAILED
            cand_reason = first_art_issue.get("code") or "artifact_missing"
            cand_message = first_art_issue.get("message") or "声明或预期的本次产物缺失"
    elif require_artifacts and art.status == "not_checked" and cand_status in USABLE_STATUSES:
        cand_status = STATUS_FAILED
        cand_reason = "artifact_not_verified"
        cand_message = "要求核验本次产物但未执行产物校验"

    final_status = cand_status if cand_status in _STATUS_SET else STATUS_FAILED
    counts = _compute_counts(coerced_items, final_status)

    resolved_auth_state: str | None = None
    if isinstance(authorization_state, str) and authorization_state.strip().lower() in _AUTHORIZATION_STATE_SET:
        resolved_auth_state = authorization_state.strip().lower()
    elif norm_preflight is not None and norm_preflight.get("authorization_state") in _AUTHORIZATION_STATE_SET:
        resolved_auth_state = norm_preflight["authorization_state"]
    elif norm_cache is not None and norm_cache.get("authorization_state") in _AUTHORIZATION_STATE_SET:
        resolved_auth_state = norm_cache["authorization_state"]
    elif final_status == STATUS_AUTHORIZATION_REQUIRED:
        rc_low = (cand_reason or "").lower()
        if rc_low in ("permission_denied", "authorization_denied", "forbidden", "http_403"):
            resolved_auth_state = "denied"
        elif rc_low in ("grant_expired", "http_401", "http_410"):
            resolved_auth_state = "expired"
        else:
            resolved_auth_state = "required"

    return ExecutionStatus(
        status=final_status,
        ok=(final_status == STATUS_SUCCESS),
        usable_result=(final_status in USABLE_STATUSES),
        exit_code=norm_exit,
        legacy_status=clean_legacy,
        authorization_state=resolved_auth_state,
        entry=clean_entry,
        operation=clean_op,
        run_id=clean_run_id,
        reason_code=cand_reason,
        message=cand_message,
        counts=counts,
        items=tuple(coerced_items),
        artifacts=art,
        gaps=tuple(norm_gaps),
        preflight=norm_preflight,
        cache_reuse=norm_cache,
        warnings=tuple(clean_warnings),
        redactions_applied=redacted,
        phase="execution",
        execution_completed=True,
        preflight_status=norm_preflight.get("overall_status") if norm_preflight is not None else None,
        can_proceed=norm_preflight.get("can_proceed") if norm_preflight is not None else None,
    )


def preflight_to_execution_status(
    preflight: Mapping[str, Any] | Any,
    *,
    entry: str | None = None,
    operation: str | None = None,
    run_id: str | None = None,
    cache_reuse: Mapping[str, Any] | Any = None,
) -> ExecutionStatus:
    """Convert a Group B PreflightResult or dict into an ExecutionStatus envelope.

    Aligned with Group B ``data_preflight.to_execution_status``:
    - When preflight is blocked / cannot proceed (``can_proceed=False``): returns the
      canonical blocking ``ExecutionStatus`` (``insufficient_data`` /
      ``authorization_required`` / ``failed``) with ``ok=False``, ``usable_result=False``,
      ``phase="preflight"``, ``execution_completed=False``, preserving all rejection reasons.
    - When preflight can proceed (unexecuted ``ready`` / ``ready_with_warnings`` /
      ``partial_ready`` / non-blocking ``unknown``): NEVER emits ``status="success"`` or
      ``"partial_success"``, ``ok=True``, ``usable_result=True``, or
      ``execution_completed=True``. Instead returns a preflight-stage envelope with
      ``status=None``, ``phase="preflight"``, ``execution_completed=False``,
      ``preflight_status=<overall_status>``, ``can_proceed=True``, ``ok=False``,
      ``usable_result=False``, and ``counts["succeeded"] == 0``.
    """
    pf_raw_op: str | None = None
    pf_raw_cache: Any = None
    if isinstance(preflight, Mapping):
        if isinstance(preflight.get("operation"), str):
            pf_raw_op = preflight["operation"]
        pf_raw_cache = preflight.get("cache_reuse_applied")
    elif preflight is not None:
        raw_attr_op = getattr(preflight, "operation", None)
        if isinstance(raw_attr_op, str):
            pf_raw_op = raw_attr_op
        pf_raw_cache = getattr(preflight, "cache_reuse_applied", None)

    effective_cache = cache_reuse if cache_reuse is not None else pf_raw_cache
    norm, pf_red = _normalize_preflight_tracked(preflight)
    if norm is None:
        base = evaluate_execution_status(
            entry=entry,
            operation=operation,
            status=STATUS_FAILED,
            reason_code="invalid_preflight",
            message="数据预检结果为空或格式无效",
            run_id=run_id,
            cache_reuse=effective_cache,
        )
        return ExecutionStatus(**{
            **base.__dict__,
            "phase": "preflight",
            "execution_completed": False,
            "preflight_status": "invalid",
            "can_proceed": False,
            "redactions_applied": True,
        })

    pf_op = operation or pf_raw_op
    pf_entry = entry or (pf_op if pf_op else None)
    pf_overall = norm.get("overall_status") or ("ready" if norm["can_proceed"] else "blocked")

    # Guard: unexecuted ready / ready_with_warnings / partial_ready / non-blocking unknown
    # MUST NEVER claim success, partial_success, ok=True, usable_result=True, or execution_completed=True.
    if norm["can_proceed"]:
        clean_entry, r_e = (_sanitize_text_tracked(pf_entry, max_length=80) if pf_entry is not None else (None, False))
        clean_op, r_o = (_sanitize_text_tracked(pf_op, max_length=80) if pf_op is not None else (None, False))
        clean_run_id, r_rid = (_sanitize_text_tracked(run_id, max_length=120) if run_id is not None else (None, False))
        norm_cache, cr_red = _normalize_cache_reuse_tracked(effective_cache)
        redacted = any((pf_red, r_e, r_o, r_rid, cr_red))

        stage_items: list[ExecutionItem] = []
        for raw_item in norm["items"]:
            it, it_red = _coerce_item_tracked(raw_item)
            redacted = redacted or it_red
            if it.status in USABLE_STATUSES:
                stage_items.append(
                    ExecutionItem(
                        name=it.name,
                        status="ready",
                        legacy_status=it.legacy_status or "ready",
                        reason_code="preflight_ready",
                        message=it.message,
                        produced_result=False,
                        artifact_verified=False,
                        gaps=it.gaps,
                    )
                )
            else:
                stage_items.append(
                    ExecutionItem(
                        name=it.name,
                        status=it.status,
                        legacy_status=it.legacy_status,
                        reason_code=it.reason_code,
                        message=it.message,
                        produced_result=False,
                        artifact_verified=False,
                        gaps=it.gaps,
                    )
                )

        is_partial_ready = pf_overall == "partial_ready" or norm["status"] == STATUS_PARTIAL_SUCCESS
        stage_reason = "preflight_partial_ready" if is_partial_ready else "preflight_ready"
        stage_message = (
            "数据预检部分就绪（仅表示部分分项满足前置条件，不代表业务执行部分成功；须完成实际业务计算并核验当次产物后再判定 execution_status）"
            if is_partial_ready
            else "数据预检通过（仅表示前置检查就绪，不代表业务执行成功；须完成实际业务计算并核验当次产物后再判定 execution_status）"
        )
        resolved_auth = norm.get("authorization_state")
        if resolved_auth not in _AUTHORIZATION_STATE_SET and norm_cache is not None:
            cand_auth = norm_cache.get("authorization_state")
            if cand_auth in _AUTHORIZATION_STATE_SET:
                resolved_auth = cand_auth

        return ExecutionStatus(
            status=None,
            ok=False,
            usable_result=False,
            exit_code=None,
            legacy_status=pf_overall,
            authorization_state=resolved_auth if resolved_auth in _AUTHORIZATION_STATE_SET else None,
            entry=clean_entry,
            operation=clean_op,
            run_id=clean_run_id,
            reason_code=stage_reason,
            message=stage_message,
            counts=_compute_counts(stage_items, None),
            items=tuple(stage_items),
            artifacts=ArtifactVerification(verified=False, status="not_checked", run_id=clean_run_id),
            gaps=tuple(norm["gaps"]),
            preflight=norm,
            cache_reuse=norm_cache,
            warnings=tuple(norm["warnings"]),
            redactions_applied=redacted,
            phase="preflight",
            execution_completed=False,
            preflight_status=pf_overall,
            can_proceed=True,
        )

    # Blocked preflight: preserve canonical blocking status and rejection details.
    # Preflight has NOT executed any business items, so executable methods stay "ready"
    # (never counted as succeeded) while blocked methods retain their blocking status.
    blocked_items: list[ExecutionItem] = []
    for raw_item in norm["items"]:
        it, it_red = _coerce_item_tracked(raw_item)
        pf_red = pf_red or it_red
        if it.status in USABLE_STATUSES:
            blocked_items.append(
                ExecutionItem(
                    name=it.name,
                    status="ready",
                    legacy_status=it.legacy_status or "ready",
                    reason_code="preflight_ready",
                    message=it.message,
                    produced_result=False,
                    artifact_verified=False,
                    gaps=it.gaps,
                )
            )
        else:
            blocked_items.append(
                ExecutionItem(
                    name=it.name,
                    status=it.status,
                    legacy_status=it.legacy_status,
                    reason_code=it.reason_code,
                    message=it.message,
                    produced_result=False,
                    artifact_verified=False,
                    gaps=it.gaps,
                )
            )

    eval_items = [it for it in blocked_items if it.status in _STATUS_SET]
    result = evaluate_execution_status(
        entry=pf_entry,
        operation=pf_op,
        status=norm["status"],
        legacy_status=pf_overall,
        items=eval_items,
        preflight=norm,
        cache_reuse=effective_cache,
        warnings=norm["warnings"],
        run_id=run_id,
        authorization_state=norm.get("authorization_state"),
    )
    safe_status = result.status if result.status not in USABLE_STATUSES else STATUS_INSUFFICIENT_DATA
    final_items = tuple(blocked_items) if blocked_items else result.items
    return ExecutionStatus(**{
        **result.__dict__,
        "status": safe_status,
        "ok": False,
        "usable_result": False,
        "items": final_items,
        "counts": _compute_counts(final_items, safe_status),
        "phase": "preflight",
        "execution_completed": False,
        "preflight_status": pf_overall,
        "can_proceed": False,
        "redactions_applied": bool(result.redactions_applied or pf_red),
    })


# Module-level alias consumed directly by shared/data_preflight.py thin adapter
from_preflight = preflight_to_execution_status


def attach_execution_status(
    payload: Mapping[str, Any],
    execution_status: ExecutionStatus | Mapping[str, Any],
    *,
    key: str = EXECUTION_STATUS_KEY,
    inplace: bool = False,
) -> dict[str, Any]:
    """Attach the unified execution_status block without mutating legacy keys or numeric values."""
    if not isinstance(payload, Mapping):
        raise TypeError("payload must be a mapping")
    status_dict = (
        execution_status.to_dict()
        if isinstance(execution_status, ExecutionStatus)
        else dict(execution_status)
    )
    if inplace and isinstance(payload, dict):
        payload[key] = status_dict
        return payload
    out = dict(payload)
    out[key] = status_dict
    return out


def extract_execution_status(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return the validated RC15 execution_status block if already attached to payload."""
    if not isinstance(payload, Mapping):
        return None
    block = payload.get(EXECUTION_STATUS_KEY)
    if (
        isinstance(block, Mapping)
        and block.get("schema_version") == SCHEMA_VERSION
        and block.get("status") in _STATUS_SET
    ):
        return dict(block)
    return None


# ---------------------------------------------------------------------------
# Skill-specific & generic legacy adapters
# ---------------------------------------------------------------------------


def _attribution_gap_from_error(method: str, err: Mapping[str, Any]) -> tuple[str, str, dict[str, Any]]:
    raw_msg = str(err.get("message", ""))
    details = err.get("details") if isinstance(err.get("details"), Mapping) else {}
    st, rc = classify_error(code=err.get("code"), message=raw_msg, details=details)

    missing_count: int | None = None
    raw_stocks = details.get("stocks")
    if isinstance(raw_stocks, Sequence) and not isinstance(raw_stocks, (str, bytes)):
        missing_count = len(raw_stocks)

    req_scope: dict[str, Any] = {}
    for field_name in ("period_start", "period_end"):
        val = err.get(field_name) or details.get(field_name)
        if isinstance(val, str):
            req_scope[field_name] = val

    kind = "other"
    resource = method
    if rc == "missing_manifest" or "barra-exposures" in raw_msg.lower():
        kind = "missing_manifest"
        resource = "barra-exposures" if "barra" in method.lower() or "barra-exposures" in raw_msg.lower() else method
    elif rc == "return_gap":
        kind = "return_gap"
        resource = f"{method}:returns"
    elif st == STATUS_INSUFFICIENT_DATA:
        kind = "exposure_gap" if method == "barra" else "missing_dataset"
    elif st == STATUS_AUTHORIZATION_REQUIRED:
        kind = "authorization_required"

    gap = make_gap(
        kind=kind,
        resource=resource,
        message=raw_msg or f"{method} 归因未完成",
        severity="blocking",
        gap_id=f"{method}:{rc}",
        requested_scope=req_scope,
        missing_count=missing_count,
        authorization_required=(st == STATUS_AUTHORIZATION_REQUIRED),
    )
    return st, rc, gap


def adapt_attribution_result(
    payload: Mapping[str, Any],
    *,
    requested_method: str | None = None,
    exit_code: int | None = None,
    output_dir: Path | str | None = None,
    before_snapshot: OutputSnapshot | None = None,
    started_at_ns: int | None = None,
    run_id: str | None = None,
    preflight: Any = None,
    cache_reuse: Any = None,
    project_root: Path | str | None = None,
) -> ExecutionStatus:
    """Adapt legacy ``portfolio-attribution`` output (including partial_success & errors)."""
    raw_status = payload.get("status")
    req_method = requested_method or payload.get("requested_method")
    successful = [m for m in (payload.get("successful_methods") or []) if isinstance(m, str)]
    method_errors = payload.get("method_errors") if isinstance(payload.get("method_errors"), Mapping) else {}
    details = payload.get("details") if isinstance(payload.get("details"), Mapping) else {}
    if not method_errors and isinstance(details.get("method_errors"), Mapping):
        method_errors = details["method_errors"]

    # Determine requested methods list
    if req_method == "both":
        methods = ["barra", "brinson"]
    elif isinstance(req_method, str) and req_method in ("barra", "brinson"):
        methods = [req_method]
    else:
        methods = list(dict.fromkeys([*successful, *method_errors.keys()]))

    # Artifact verification if output_dir is available or provided
    resolved_out = output_dir or payload.get("output_dir")
    art: ArtifactVerification | None = None
    require_artifacts = False
    if resolved_out is not None and (raw_status in ("success", "partial_success") or bool(successful)):
        declared = payload.get("files") if isinstance(payload.get("files"), Mapping) else None
        expected_meta: dict[str, Any] = {}
        if isinstance(req_method, str) and req_method in ("barra", "brinson", "both"):
            expected_meta["requested_method"] = req_method
        if successful:
            expected_meta["successful_methods"] = successful
        art = verify_run_artifacts(
            resolved_out,
            required_files=("metadata.json", "summary.md", "report.md"),
            declared_files=declared,
            before_snapshot=before_snapshot,
            started_at_ns=started_at_ns,
            run_id=run_id,
            expected_metadata=expected_meta or None,
            project_root=project_root,
        )
        require_artifacts = True

    items: list[ExecutionItem] = []
    top_gaps: list[dict[str, Any]] = []
    redacted_hint = False
    if isinstance(details.get("stocks"), Sequence) and not isinstance(details.get("stocks"), (str, bytes)):
        redacted_hint = True

    if methods:
        for method in methods:
            if method in successful and method not in method_errors:
                items.append(
                    ExecutionItem(
                        name=method,
                        status=STATUS_SUCCESS,
                        legacy_status="success",
                        produced_result=True,
                        artifact_verified=(art.verified if art is not None else None),
                    )
                )
            elif method in method_errors:
                raw_err = method_errors[method]
                err_map = raw_err if isinstance(raw_err, Mapping) else {"message": str(raw_err)}
                err_details_m = err_map.get("details") if isinstance(err_map.get("details"), Mapping) else {}
                if isinstance(err_details_m.get("stocks"), Sequence) and not isinstance(
                    err_details_m.get("stocks"), (str, bytes)
                ):
                    redacted_hint = True
                err_st, err_rc, gap = _attribution_gap_from_error(method, err_map)
                items.append(
                    ExecutionItem(
                        name=method,
                        status=err_st,
                        legacy_status="error",
                        reason_code=err_rc,
                        message=sanitize_text(err_map.get("message", "")),
                        produced_result=False,
                        artifact_verified=False,
                        gaps=(gap,),
                    )
                )
                top_gaps.append(gap)
            else:
                # Requested method neither in successful nor in method_errors
                if raw_status in ("error", "failed"):
                    err_map = {"message": payload.get("message", ""), "details": details}
                    err_st, err_rc, gap = _attribution_gap_from_error(method, err_map)
                    items.append(
                        ExecutionItem(
                            name=method,
                            status=err_st,
                            legacy_status=str(raw_status),
                            reason_code=err_rc,
                            message=sanitize_text(payload.get("message", "")),
                            produced_result=False,
                            artifact_verified=False,
                            gaps=(gap,),
                        )
                    )
                    top_gaps.append(gap)
                else:
                    items.append(
                        ExecutionItem(
                            name=method,
                            status=STATUS_FAILED,
                            legacy_status=str(raw_status) if raw_status is not None else None,
                            reason_code="missing_method_outcome",
                            message=f"请求项 {method} 缺少明确执行结果",
                            produced_result=False,
                            artifact_verified=False,
                        )
                    )
    elif raw_status in ("error", "failed"):
        err_map = {"message": payload.get("message", ""), "details": details}
        _, _, gap = _attribution_gap_from_error(req_method or "attribution", err_map)
        if gap["kind"] != "other":
            top_gaps.append(gap)

    result = evaluate_execution_status(
        entry="portfolio-attribution",
        operation="run" if (methods or resolved_out or raw_status in ("error", "failed")) else "inventory",
        exit_code=exit_code,
        legacy_status=raw_status if isinstance(raw_status, str) else None,
        items=items,
        artifacts=art,
        require_artifacts=require_artifacts,
        preflight=preflight,
        cache_reuse=cache_reuse,
        gaps=top_gaps,
        error_code=payload.get("code") if isinstance(payload.get("code"), str) else None,
        error_message=payload.get("message") if raw_status in ("error", "failed") else None,
        error_details=details if raw_status in ("error", "failed") else None,
        run_id=run_id,
        business_confirmed=("catalog" in payload and "calendar_start" in payload),
    )
    if redacted_hint and not result.redactions_applied:
        return ExecutionStatus(**{**result.__dict__, "redactions_applied": True})
    return result


def adapt_diagnosis_result(
    payload: Mapping[str, Any],
    *,
    exit_code: int | None = None,
    run_id: str | None = None,
    preflight: Any = None,
    cache_reuse: Any = None,
) -> ExecutionStatus:
    """Adapt legacy ``stock-research/diagnosis.py`` JSON payload."""
    raw_status = payload.get("status")
    if raw_status in ("error", "failed"):
        return evaluate_execution_status(
            entry="stock-research",
            operation="diagnosis",
            exit_code=exit_code,
            legacy_status=str(raw_status),
            error_code=payload.get("code") if isinstance(payload.get("code"), str) else None,
            error_message=str(payload.get("message", "")),
            preflight=preflight,
            cache_reuse=cache_reuse,
            run_id=run_id,
        )

    errors = payload.get("errors") if isinstance(payload.get("errors"), Mapping) else {}
    ranks = payload.get("ranks") if isinstance(payload.get("ranks"), Mapping) else {}
    holdings = payload.get("holdings") if isinstance(payload.get("holdings"), Mapping) else {}
    verdict = payload.get("holding_decision") if isinstance(payload.get("holding_decision"), Mapping) else {}

    items: list[ExecutionItem] = []
    gaps: list[dict[str, Any]] = []

    # Item 1: factors
    has_factor_ranks = any(isinstance(v, Mapping) and v.get("rank") is not None for v in ranks.values())
    if "factors" in errors:
        f_msg = str(errors["factors"])
        f_st, f_rc = classify_error(message=f_msg)
        f_gap = make_gap(
            kind="missing_export" if f_st == STATUS_INSUFFICIENT_DATA else "other",
            resource="diagnosis:factors",
            message=f_msg,
            gap_id=f"factors:{f_rc}",
            authorization_required=(f_st == STATUS_AUTHORIZATION_REQUIRED),
        )
        items.append(ExecutionItem(
            name="factors",
            status=f_st,
            legacy_status=str(verdict.get("status") or "error"),
            reason_code=f_rc,
            message=sanitize_text(f_msg),
            produced_result=False,
            gaps=(f_gap,),
        ))
        gaps.append(f_gap)
    elif has_factor_ranks:
        v_status = verdict.get("status")
        if v_status == "insufficient_data":
            f_gap = make_gap(
                kind="insufficient_sample",
                resource="diagnosis:factors",
                message=str(verdict.get("reason") or "因子截面数据不足以形成完整判断"),
                gap_id="factors:insufficient_data",
            )
            items.append(ExecutionItem(
                name="factors",
                status=STATUS_INSUFFICIENT_DATA,
                legacy_status="insufficient_data",
                reason_code="insufficient_data",
                message=f_gap["message"],
                produced_result=True,
                gaps=(f_gap,),
            ))
            gaps.append(f_gap)
        else:
            items.append(ExecutionItem(
                name="factors",
                status=STATUS_SUCCESS,
                legacy_status=str(v_status or "valid"),
                produced_result=True,
            ))
    elif "ranks" in payload:
        items.append(ExecutionItem(
            name="factors",
            status=STATUS_NO_RESULT,
            legacy_status="no_result",
            reason_code="no_factor_ranks",
            produced_result=False,
        ))

    # Item 2: holdings
    has_holdings = any(
        isinstance(row, Mapping) and (row.get("current") or row.get("reported_observations"))
        for row in holdings.values()
    )
    holding_errors = {k: v for k, v in errors.items() if k != "factors"}
    if "holdings" in holding_errors:
        h_msg = str(holding_errors["holdings"])
        h_st, h_rc = classify_error(message=h_msg)
        h_gap = make_gap(
            kind="holdings_gap" if h_st == STATUS_INSUFFICIENT_DATA else "other",
            resource="diagnosis:holdings",
            message=h_msg,
            gap_id=f"holdings:{h_rc}",
            authorization_required=(h_st == STATUS_AUTHORIZATION_REQUIRED),
        )
        items.append(ExecutionItem(
            name="holdings",
            status=h_st,
            legacy_status="error",
            reason_code=h_rc,
            message=sanitize_text(h_msg),
            produced_result=False,
            gaps=(h_gap,),
        ))
        gaps.append(h_gap)
    elif has_holdings:
        if holding_errors:
            items.append(ExecutionItem(
                name="holdings",
                status=STATUS_PARTIAL_SUCCESS,
                legacy_status="partial_success",
                reason_code="partial_strategy_holdings",
                message="部分预置策略持仓快照不可用",
                produced_result=True,
            ))
        else:
            items.append(ExecutionItem(
                name="holdings",
                status=STATUS_SUCCESS,
                legacy_status="compared",
                produced_result=True,
            ))
    elif "holdings" in payload:
        items.append(ExecutionItem(
            name="holdings",
            status=STATUS_NO_RESULT,
            legacy_status="not_available",
            reason_code="no_holdings_observations",
            produced_result=False,
        ))

    return evaluate_execution_status(
        entry="stock-research",
        operation="diagnosis",
        exit_code=exit_code,
        legacy_status=raw_status if isinstance(raw_status, str) else None,
        items=items,
        gaps=gaps,
        preflight=preflight,
        cache_reuse=cache_reuse,
        run_id=run_id,
    )


def adapt_download_result(
    payload: Mapping[str, Any],
    *,
    exit_code: int | None = None,
    run_id: str | None = None,
    cache_reuse: Any = None,
) -> ExecutionStatus:
    """Adapt legacy ``factor-download/download.py`` & ``mcp_receive.py`` output."""
    raw_status = payload.get("status")
    raw_code = payload.get("code") if isinstance(payload.get("code"), str) else None
    raw_msg = payload.get("message") if isinstance(payload.get("message"), str) else None
    has_sensitive = any(isinstance(k, str) and is_sensitive_key(k) for k in payload)

    if raw_status == "ready":
        res = evaluate_execution_status(
            entry="factor-download",
            operation="save",
            exit_code=exit_code,
            status=STATUS_SUCCESS,
            legacy_status="ready",
            cache_reuse=cache_reuse,
            run_id=run_id,
        )
    elif raw_status == "interrupted":
        res = evaluate_execution_status(
            entry="factor-download",
            operation="status",
            exit_code=exit_code,
            status=STATUS_RETRYABLE_ERROR,
            legacy_status="interrupted",
            reason_code="interrupted",
            message="下载任务已中断，可使用同一任务编号重试",
            cache_reuse=cache_reuse,
            run_id=run_id,
        )
    else:
        st, rc = classify_error(code=raw_code, message=raw_msg)
        if raw_status in ("queued", "downloading", "verifying"):
            st, rc = STATUS_RETRYABLE_ERROR, str(raw_status)
        res = evaluate_execution_status(
            entry="factor-download",
            operation="save",
            exit_code=exit_code,
            status=st,
            legacy_status=str(raw_status) if raw_status is not None else None,
            reason_code=rc,
            message=raw_msg,
            cache_reuse=cache_reuse,
            run_id=run_id,
        )
    if has_sensitive and not res.redactions_applied:
        return ExecutionStatus(**{**res.__dict__, "redactions_applied": True})
    return res


def adapt_quant_lab_result(
    payload: Mapping[str, Any],
    *,
    exit_code: int | None = None,
    output_dir: Path | str | None = None,
    summary: Mapping[str, Any] | None = None,
    before_snapshot: OutputSnapshot | None = None,
    started_at_ns: int | None = None,
    run_id: str | None = None,
    preflight: Any = None,
    cache_reuse: Any = None,
    project_root: Path | str | None = None,
) -> ExecutionStatus:
    """Adapt legacy ``quant-lab`` / ``idea`` CLI output (including ``insufficient_dates``)."""
    raw_status = payload.get("status")
    command = payload.get("command") if isinstance(payload.get("command"), str) else "idea"
    err_text = payload.get("error") or payload.get("message")

    art: ArtifactVerification | None = None
    require_artifacts = False
    if output_dir is not None and raw_status in ("reported", "ok", "success", "partial_success"):
        art = verify_run_artifacts(
            output_dir,
            before_snapshot=before_snapshot,
            started_at_ns=started_at_ns,
            run_id=run_id,
            project_root=project_root,
        )
        require_artifacts = True

    items: list[ExecutionItem] = []
    gaps: list[dict[str, Any]] = []
    if isinstance(summary, Mapping) and raw_status in ("reported", "ok", "success"):
        stat_status = summary.get("stat_status")
        if stat_status == "insufficient_dates":
            gap = make_gap(
                kind="insufficient_sample",
                resource="quant-lab:statistical_inference",
                message="共同有效交易日不足（insufficient_dates），仅输出描述性统计，不支持统计推断",
                gap_id="idea:insufficient_dates",
            )
            items = [
                ExecutionItem(
                    name="descriptive_observation",
                    status=STATUS_SUCCESS,
                    legacy_status=str(summary.get("status") or raw_status),
                    produced_result=True,
                    artifact_verified=(art.verified if art is not None else None),
                ),
                ExecutionItem(
                    name="statistical_inference",
                    status=STATUS_INSUFFICIENT_DATA,
                    legacy_status="insufficient_dates",
                    reason_code="insufficient_dates",
                    message=gap["message"],
                    produced_result=False,
                    gaps=(gap,),
                ),
            ]
            gaps.append(gap)

    return evaluate_execution_status(
        entry="quant-lab",
        operation=command,
        exit_code=exit_code,
        legacy_status=raw_status if isinstance(raw_status, str) else None,
        items=items,
        artifacts=art,
        require_artifacts=require_artifacts,
        preflight=preflight,
        cache_reuse=cache_reuse,
        gaps=gaps,
        error_code=(
            raw_status if raw_status in ("clarification_needed", "baseline_failed") else None
        ),
        error_message=str(err_text) if err_text and raw_status in ("error", "failed", "clarification_needed") else None,
        run_id=run_id,
    )


def adapt_timing_result(
    payload: Mapping[str, Any],
    *,
    exit_code: int | None = None,
    output_dir: Path | str | None = None,
    before_snapshot: OutputSnapshot | None = None,
    started_at_ns: int | None = None,
    run_id: str | None = None,
    preflight: Any = None,
    cache_reuse: Any = None,
    project_root: Path | str | None = None,
) -> ExecutionStatus:
    """Adapt legacy ``stock-timing`` / ``conditional-return`` output."""
    raw_status = payload.get("status")
    operation = payload.get("operation") or payload.get("mode") or "run"
    err_text = payload.get("error") or payload.get("message")

    art: ArtifactVerification | None = None
    require_artifacts = False
    if output_dir is not None and map_legacy_status(raw_status) == STATUS_SUCCESS:
        req_files = tuple(
            v for v in (payload.get("report"), payload.get("html")) if isinstance(v, str) and v
        )
        art = verify_run_artifacts(
            output_dir,
            required_files=req_files,
            before_snapshot=before_snapshot,
            started_at_ns=started_at_ns,
            run_id=run_id,
            project_root=project_root,
        )
        require_artifacts = True

    return evaluate_execution_status(
        entry="stock-timing",
        operation=str(operation),
        exit_code=exit_code,
        legacy_status=raw_status if isinstance(raw_status, str) else None,
        artifacts=art,
        require_artifacts=require_artifacts,
        preflight=preflight,
        cache_reuse=cache_reuse,
        error_code="invalid_input" if raw_status == "invalid_input" else None,
        error_message=str(err_text) if err_text and raw_status in ("invalid_input", "error", "failed") else None,
        run_id=run_id,
    )


def adapt_selection_result(
    payload: Mapping[str, Any],
    *,
    operation: str | None = None,
    exit_code: int | None = None,
    output_dir: Path | str | None = None,
    before_snapshot: OutputSnapshot | None = None,
    started_at_ns: int | None = None,
    run_id: str | None = None,
    preflight: Any = None,
    cache_reuse: Any = None,
    project_root: Path | str | None = None,
) -> ExecutionStatus:
    """Adapt legacy ``stock-selection`` / ``synthesis`` / ``screen`` / ``combine`` / ``factor-change`` output."""
    raw_status = payload.get("status")
    err_text = payload.get("message") or payload.get("error")
    err_code = payload.get("code") if isinstance(payload.get("code"), str) else None

    resolved_out = output_dir or payload.get("output") or payload.get("output_dir")
    art: ArtifactVerification | None = None
    require_artifacts = False
    if resolved_out is not None and map_legacy_status(raw_status) in USABLE_STATUSES:
        art = verify_run_artifacts(
            resolved_out,
            before_snapshot=before_snapshot,
            started_at_ns=started_at_ns,
            run_id=run_id,
            project_root=project_root,
        )
        require_artifacts = True

    return evaluate_execution_status(
        entry="stock-selection",
        operation=operation or "run",
        exit_code=exit_code,
        legacy_status=raw_status if isinstance(raw_status, str) else None,
        artifacts=art,
        require_artifacts=require_artifacts,
        preflight=preflight,
        cache_reuse=cache_reuse,
        error_code=err_code,
        error_message=str(err_text) if err_text and raw_status in ("error", "failed") else None,
        run_id=run_id,
    )


def adapt_factor_research_result(
    payload: Mapping[str, Any],
    *,
    operation: str | None = None,
    exit_code: int | None = None,
    output_dir: Path | str | None = None,
    before_snapshot: OutputSnapshot | None = None,
    started_at_ns: int | None = None,
    run_id: str | None = None,
    preflight: Any = None,
    cache_reuse: Any = None,
    project_root: Path | str | None = None,
) -> ExecutionStatus:
    """Adapt legacy ``factor-research`` / ``rankic`` / ``factor-lab`` / ``factor-selection`` output."""
    raw_status = payload.get("status")
    err_text = payload.get("message") or payload.get("error")
    err_code = payload.get("code") if isinstance(payload.get("code"), str) else None

    resolved_out = output_dir or payload.get("output_dir")
    art: ArtifactVerification | None = None
    require_artifacts = False
    if resolved_out is not None and map_legacy_status(raw_status) in USABLE_STATUSES:
        art = verify_run_artifacts(
            resolved_out,
            before_snapshot=before_snapshot,
            started_at_ns=started_at_ns,
            run_id=run_id,
            project_root=project_root,
        )
        require_artifacts = True

    return evaluate_execution_status(
        entry="factor-research",
        operation=operation or (payload.get("operation") if isinstance(payload.get("operation"), str) else "run"),
        exit_code=exit_code,
        legacy_status=raw_status if isinstance(raw_status, str) else None,
        artifacts=art,
        require_artifacts=require_artifacts,
        preflight=preflight,
        cache_reuse=cache_reuse,
        error_code=err_code,
        error_message=str(err_text) if err_text and raw_status in ("error", "failed", "clarification_needed") else None,
        run_id=run_id,
    )


def adapt_legacy_result(
    payload: Mapping[str, Any],
    *,
    entry: str | None = None,
    operation: str | None = None,
    exit_code: int | None = None,
    output_dir: Path | str | None = None,
    required_files: Sequence[str] = (),
    before_snapshot: OutputSnapshot | None = None,
    started_at_ns: int | None = None,
    run_id: str | None = None,
    preflight: Any = None,
    cache_reuse: Any = None,
    requested_items: Sequence[str] | None = None,
    require_artifacts: bool = False,
    project_root: Path | str | None = None,
) -> ExecutionStatus:
    """Adapt any legacy XYQuant skill payload into the unified ExecutionStatus envelope."""
    if not isinstance(payload, Mapping):
        return evaluate_execution_status(
            entry=entry,
            operation=operation,
            exit_code=exit_code,
            status=STATUS_FAILED,
            reason_code="invalid_legacy_payload",
            message="旧格式结果必须是 JSON 对象",
            run_id=run_id,
        )

    # Dispatch to specialized adapters when entry or payload signature matches
    norm_entry = entry.strip().lower() if isinstance(entry, str) else None
    if norm_entry in ("portfolio-attribution", "attribution") or (
        norm_entry is None and ("successful_methods" in payload or "method_errors" in payload)
    ):
        req_m = None
        if requested_items:
            if set(requested_items) >= {"barra", "brinson"}:
                req_m = "both"
            elif len(requested_items) == 1:
                req_m = requested_items[0]
        return adapt_attribution_result(
            payload,
            requested_method=req_m,
            exit_code=exit_code,
            output_dir=output_dir,
            before_snapshot=before_snapshot,
            started_at_ns=started_at_ns,
            run_id=run_id,
            preflight=preflight,
            cache_reuse=cache_reuse,
            project_root=project_root,
        )

    if norm_entry in ("diagnosis", "stock-holding-diagnosis") or (
        norm_entry in ("stock-research", None) and "holding_decision" in payload and "ranks" in payload
    ):
        return adapt_diagnosis_result(
            payload,
            exit_code=exit_code,
            run_id=run_id,
            preflight=preflight,
            cache_reuse=cache_reuse,
        )

    if norm_entry in ("factor-download", "download") or (
        norm_entry is None and "job_id" in payload and "sha256" in payload
    ):
        return adapt_download_result(
            payload,
            exit_code=exit_code,
            run_id=run_id,
            cache_reuse=cache_reuse,
        )

    if norm_entry in ("quant-lab", "idea"):
        return adapt_quant_lab_result(
            payload,
            exit_code=exit_code,
            output_dir=output_dir,
            before_snapshot=before_snapshot,
            started_at_ns=started_at_ns,
            run_id=run_id,
            preflight=preflight,
            cache_reuse=cache_reuse,
            project_root=project_root,
        )

    if norm_entry in ("stock-timing", "conditional-return"):
        return adapt_timing_result(
            payload,
            exit_code=exit_code,
            output_dir=output_dir,
            before_snapshot=before_snapshot,
            started_at_ns=started_at_ns,
            run_id=run_id,
            preflight=preflight,
            cache_reuse=cache_reuse,
            project_root=project_root,
        )

    if norm_entry in ("stock-selection", "factor-synthesis", "factor-screening", "factor-change"):
        return adapt_selection_result(
            payload,
            operation=operation,
            exit_code=exit_code,
            output_dir=output_dir,
            before_snapshot=before_snapshot,
            started_at_ns=started_at_ns,
            run_id=run_id,
            preflight=preflight,
            cache_reuse=cache_reuse,
            project_root=project_root,
        )

    if norm_entry in ("factor-research", "factor-rankic", "factor-lab", "factor-selection"):
        return adapt_factor_research_result(
            payload,
            operation=operation,
            exit_code=exit_code,
            output_dir=output_dir,
            before_snapshot=before_snapshot,
            started_at_ns=started_at_ns,
            run_id=run_id,
            preflight=preflight,
            cache_reuse=cache_reuse,
            project_root=project_root,
        )

    # Generic legacy fallback
    raw_status = payload.get("status")
    err_code = payload.get("code") if isinstance(payload.get("code"), str) else None
    err_msg = payload.get("message") or payload.get("error")
    art: ArtifactVerification | None = None
    if output_dir is not None and (require_artifacts or map_legacy_status(raw_status) in USABLE_STATUSES):
        art = verify_run_artifacts(
            output_dir,
            required_files=required_files,
            before_snapshot=before_snapshot,
            started_at_ns=started_at_ns,
            run_id=run_id,
            project_root=project_root,
        )
    return evaluate_execution_status(
        entry=entry,
        operation=operation,
        exit_code=exit_code,
        legacy_status=raw_status if isinstance(raw_status, str) else None,
        artifacts=art,
        require_artifacts=require_artifacts,
        preflight=preflight,
        cache_reuse=cache_reuse,
        error_code=err_code,
        error_message=str(err_msg) if err_msg and raw_status in ("error", "failed", "invalid_input") else None,
        run_id=run_id,
    )


__all__ = [
    "ARTIFACT_STATUSES",
    "AUTHORIZATION_STATES",
    "ArtifactVerification",
    "CACHE_DECISIONS",
    "CACHE_REUSE_SCHEMA_VERSION",
    "DEFAULT_FAILURE_MARKERS",
    "EXECUTION_STATUSES",
    "EXECUTION_STATUS_KEY",
    "ExecutionItem",
    "ExecutionStatus",
    "GAP_KINDS",
    "GAP_SEVERITIES",
    "LEGACY_STATUS_MAP",
    "NON_SUCCESS_PRECEDENCE",
    "OutputSnapshot",
    "PREFLIGHT_SCHEMA_ALIASES",
    "PREFLIGHT_SCHEMA_VERSION",
    "SCHEMA_VERSION",
    "STATUS_AUTHORIZATION_REQUIRED",
    "STATUS_FAILED",
    "STATUS_INSUFFICIENT_DATA",
    "STATUS_NO_RESULT",
    "STATUS_PARTIAL_SUCCESS",
    "STATUS_RETRYABLE_ERROR",
    "STATUS_SUCCESS",
    "USABLE_STATUSES",
    "adapt_attribution_result",
    "adapt_diagnosis_result",
    "adapt_download_result",
    "adapt_factor_research_result",
    "adapt_legacy_result",
    "adapt_quant_lab_result",
    "adapt_selection_result",
    "adapt_timing_result",
    "attach_execution_status",
    "classify_error",
    "evaluate_execution_status",
    "extract_execution_status",
    "from_preflight",
    "is_sensitive_key",
    "make_gap",
    "map_legacy_status",
    "new_run_id",
    "normalize_cache_reuse",
    "normalize_gap",
    "normalize_preflight",
    "preflight_to_execution_status",
    "safe_relative_name",
    "sanitize_payload",
    "sanitize_text",
    "snapshot_output_dir",
    "verify_run_artifacts",
]
