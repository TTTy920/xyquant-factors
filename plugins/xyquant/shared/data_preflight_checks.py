"""Group B unique helper module for read-only, offline XYQuant data preflight checks.

Invariants:
- Purely offline and read-only: no network access, no credential reads, no downloads,
  no directory creation, and no mutation of caller inputs or source files.
- Never zero-fills missing returns/prices/factors, never silently shrinks windows or
  drops stocks from pools, and never silently degrades requested methods.
- Never opens, stats, hashes, or touches test-partition files prior to strict OOS
  registration and explicit ``stage="test"`` permission.
- Offline authorization cannot be verified without live proof and is explicitly marked
  ``unknown`` (unless an offline catalog explicitly denies a requested factor/window).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
from typing import Any, Mapping, Sequence
import zipfile

import numpy as np
import pandas as pd


PREFLIGHT_SCHEMA_VERSION = "xyquant-rc15-preflight-v1"
PREFLIGHT_SCHEMA_ALIASES = frozenset({PREFLIGHT_SCHEMA_VERSION, "rc15-data-preflight-v1"})

CHECK_STATUSES = ("pass", "warn", "blocked", "unknown", "skipped")
OVERALL_STATUSES = ("ready", "ready_with_warnings", "partial_ready", "blocked", "unknown")
AUTHORIZATION_STATES = ("verified", "unknown", "required", "denied", "expired")

DIMENSIONS = (
    "stage_isolation",
    "dependencies_environment",
    "authorization",
    "required_factors",
    "time_coverage",
    "available_date",
    "historical_pool_weights",
    "listing_return_gaps",
)

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CODE_RE = re.compile(r"^\d{6}\.(?:SH|SZ|BJ)$")
_WINDOWS_DEVICE_RE = re.compile(
    r"^(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?: *\.|$)",
    re.IGNORECASE,
)
_MAX_JSON_BYTES = 8 * 1024 * 1024
_ATTRIBUTION_FREQUENCIES = {
    "daily": "daily",
    "日频": "daily",
    "日": "daily",
    "weekly": "weekly",
    "周频": "weekly",
    "周": "weekly",
    "monthly": "monthly",
    "月频": "monthly",
    "月": "monthly",
}
_RANKIC_FREQUENCIES = {
    "daily": None,
    "weekly": "W-SUN",
    "monthly": "M",
    "quarterly": "Q-DEC",
}
_BARRA_FACTORS = (
    "Size",
    "Beta",
    "Momentum",
    "ResidualVolatility",
    "NonlinearSize",
    "BookToPrice",
    "Liquidity",
    "EarningsYield",
    "Growth",
    "Leverage",
)
_DIAGNOSIS_FACTORS = (
    "ROE_TTM",
    "EP_TTM",
    "CloseTrend_240D_Reg",
    "Amount_20D_Avg",
)
_FLAT_DATASET_SPECS = {
    "adjusted-prices": ("adjusted-close-v1", "prices.parquet"),
    "trading-calendar": ("trading-calendar-v1", "calendar.parquet"),
    "listed-history": ("listed-history-v1", "listed.parquet"),
    "attribution-market": ("attribution-market-no-eligible-v1", None),
    "barra-exposures": ("barra-exposures-v1", None),
    "industry-classification": ("industry-monthly-v1", "monthly.parquet"),
}

OPERATION_PROFILES: dict[str, dict[str, Any]] = {
    "factor-download": {
        "canonical": "factor-download",
        "required_packages": ("pyarrow",),
        "requires_pit_available_date": False,
        "output_must_not_exist": False,
        "default_datasets": (),
        "default_factors": (),
    },
    "factor-rankic": {
        "canonical": "factor-rankic",
        "required_packages": ("pandas", "numpy", "pyarrow"),
        "requires_pit_available_date": False,
        "output_must_not_exist": True,
        "default_datasets": ("adjusted-prices", "trading-calendar"),
        "default_factors": (),
    },
    "factor-research": {
        "canonical": "factor-research",
        "required_packages": ("pandas", "numpy", "pyarrow"),
        "requires_pit_available_date": False,
        "output_must_not_exist": False,
        "default_datasets": ("adjusted-prices", "trading-calendar"),
        "default_factors": (),
    },
    "factor-lab": {
        "canonical": "factor-lab",
        "required_packages": ("pandas", "numpy", "pyarrow"),
        "requires_pit_available_date": False,
        "output_must_not_exist": False,
        "default_datasets": ("adjusted-prices", "trading-calendar"),
        "default_factors": (),
    },
    "factor-selection": {
        "canonical": "factor-selection",
        "required_packages": ("pandas", "numpy", "pyarrow"),
        "requires_pit_available_date": False,
        "output_must_not_exist": False,
        "default_datasets": ("adjusted-prices", "trading-calendar"),
        "default_factors": (),
    },
    "stock-selection": {
        "canonical": "stock-selection",
        "required_packages": ("pandas", "numpy", "pyarrow"),
        "requires_pit_available_date": False,
        "output_must_not_exist": False,
        "default_datasets": (),
        "default_factors": (),
    },
    "factor-synthesis": {
        "canonical": "factor-synthesis",
        "required_packages": ("pandas", "numpy", "pyarrow"),
        "requires_pit_available_date": False,
        "output_must_not_exist": False,
        "default_datasets": (),
        "default_factors": (),
    },
    "factor-screening": {
        "canonical": "factor-screening",
        "required_packages": ("pandas", "numpy", "pyarrow"),
        "requires_pit_available_date": False,
        "output_must_not_exist": False,
        "default_datasets": (),
        "default_factors": (),
    },
    "factor-change": {
        "canonical": "factor-change",
        "required_packages": ("pandas", "numpy", "pyarrow"),
        "requires_pit_available_date": False,
        "output_must_not_exist": True,
        "default_datasets": (),
        "default_factors": (),
    },
    "backtest": {
        "canonical": "backtest",
        "required_packages": ("pandas", "numpy", "pyarrow"),
        "requires_pit_available_date": True,
        "output_must_not_exist": True,
        "default_datasets": (),
        "default_factors": (),
    },
    "stock-research": {
        "canonical": "stock-research",
        "required_packages": ("pandas", "numpy", "pyarrow"),
        "requires_pit_available_date": False,
        "output_must_not_exist": False,
        "default_datasets": (),
        "default_factors": (),
    },
    "diagnosis": {
        "canonical": "diagnosis",
        "required_packages": ("pandas", "numpy", "pyarrow"),
        "requires_pit_available_date": False,
        "output_must_not_exist": False,
        "default_datasets": (),
        "default_factors": _DIAGNOSIS_FACTORS,
        "max_factor_age_days": 7,
    },
    "stock-similarity": {
        "canonical": "stock-similarity",
        "required_packages": ("pandas", "numpy", "pyarrow"),
        "requires_pit_available_date": False,
        "output_must_not_exist": True,
        "default_datasets": (),
        "default_factors": (),
    },
    "stock-timing": {
        "canonical": "stock-timing",
        "required_packages": ("pandas", "numpy", "pyarrow"),
        "requires_pit_available_date": False,
        "output_must_not_exist": True,
        "default_datasets": (),
        "default_factors": (),
        "min_python": (3, 10),
    },
    "conditional-return": {
        "canonical": "conditional-return",
        "required_packages": ("pandas", "numpy", "pyarrow"),
        "requires_pit_available_date": False,
        "output_must_not_exist": True,
        "default_datasets": (),
        "default_factors": (),
    },
    "quant-lab": {
        "canonical": "quant-lab",
        "required_packages": ("pandas", "numpy", "pyarrow"),
        "requires_pit_available_date": True,
        "output_must_not_exist": True,
        "default_datasets": (),
        "default_factors": (),
    },
    "idea": {
        "canonical": "idea",
        "required_packages": ("pandas", "numpy", "pyarrow", "xlsxwriter"),
        "requires_pit_available_date": True,
        "output_must_not_exist": True,
        "default_datasets": (),
        "default_factors": (),
    },
    "portfolio-attribution": {
        "canonical": "portfolio-attribution",
        "required_packages": ("pandas", "numpy", "pyarrow", "openpyxl"),
        "requires_pit_available_date": False,
        "output_must_not_exist": False,
        "default_datasets": ("trading-calendar", "attribution-market"),
        "default_factors": (),
    },
}

OPERATION_ALIASES: dict[str, str] = {
    "factor_download": "factor-download",
    "rankic": "factor-rankic",
    "factor_rankic": "factor-rankic",
    "factor_research": "factor-research",
    "lab": "factor-lab",
    "factor_lab": "factor-lab",
    "selection": "factor-selection",
    "factor_selection": "factor-selection",
    "stock_selection": "stock-selection",
    "score": "factor-synthesis",
    "synthesis": "factor-synthesis",
    "factor_synthesis": "factor-synthesis",
    "screen": "factor-screening",
    "factor_screening": "factor-screening",
    "combine": "stock-selection",
    "change": "factor-change",
    "factor_change": "factor-change",
    "stock_research": "stock-research",
    "stock-holding-diagnosis": "diagnosis",
    "similarity": "stock-similarity",
    "stock_similarity": "stock-similarity",
    "timing": "stock-timing",
    "stock_timing": "stock-timing",
    "conditional_return": "conditional-return",
    "quant_lab": "quant-lab",
    "hypothesis": "quant-lab",
    "learn": "quant-lab",
    "diagnose": "quant-lab",
    "optimize": "quant-lab",
    "freeze": "quant-lab",
    "evaluate": "quant-lab",
    "evaluate_frozen": "quant-lab",
    "screen_frozen": "quant-lab",
    "attribution": "portfolio-attribution",
    "portfolio_attribution": "portfolio-attribution",
    "brinson": "portfolio-attribution",
    "barra": "portfolio-attribution",
    "both": "portfolio-attribution",
}


def resolve_operation(operation: str) -> tuple[str, dict[str, Any]]:
    raw = str(operation or "").strip().lower()
    canonical = OPERATION_ALIASES.get(raw, raw)
    profile = OPERATION_PROFILES.get(canonical)
    if profile is not None:
        return canonical, dict(profile)
    return canonical or "unknown", {
        "canonical": canonical or "unknown",
        "required_packages": ("pandas", "numpy", "pyarrow"),
        "requires_pit_available_date": False,
        "output_must_not_exist": False,
        "default_datasets": (),
        "default_factors": (),
    }


@dataclass(frozen=True)
class PreflightIssue:
    code: str
    dimension: str
    severity: str  # "blocked" | "warn" | "unknown"
    message: str
    details: dict[str, Any] = field(default_factory=dict)
    remediation: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.code,
            "dimension": self.dimension,
            "severity": self.severity,
            "message": self.message,
            "details": _json_safe(self.details),
        }
        if self.remediation:
            payload["remediation"] = self.remediation
        return payload


@dataclass(frozen=True)
class GapRecord:
    gap_type: str
    dimension: str
    blocking: bool
    is_trailing_immature: bool
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "gap_type": self.gap_type,
            "dimension": self.dimension,
            "blocking": bool(self.blocking),
            "is_trailing_immature": bool(self.is_trailing_immature),
            "message": self.message,
            "details": _json_safe(self.details),
        }


@dataclass
class DimensionResult:
    dimension: str
    status: str = "pass"  # "pass" | "warn" | "blocked" | "unknown" | "skipped"
    issues: list[PreflightIssue] = field(default_factory=list)
    gaps: list[GapRecord] = field(default_factory=list)
    available_range: dict[str, Any] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)

    def add_issue(
        self,
        code: str,
        severity: str,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
        remediation: str | None = None,
    ) -> None:
        self.issues.append(
            PreflightIssue(
                code=code,
                dimension=self.dimension,
                severity=severity,
                message=message,
                details=dict(details or {}),
                remediation=remediation,
            )
        )
        self._elevate_status(severity)

    def add_gap(
        self,
        gap_type: str,
        *,
        blocking: bool,
        is_trailing_immature: bool,
        message: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.gaps.append(
            GapRecord(
                gap_type=gap_type,
                dimension=self.dimension,
                blocking=blocking,
                is_trailing_immature=is_trailing_immature,
                message=message,
                details=dict(details or {}),
            )
        )

    def _elevate_status(self, severity: str) -> None:
        order = {"skipped": 0, "pass": 1, "unknown": 2, "warn": 3, "blocked": 4}
        if order.get(severity, 0) > order.get(self.status, 0):
            self.status = severity

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "summary": _json_safe(self.summary),
            "available_range": _json_safe(self.available_range),
            "issue_count": len(self.issues),
            "gap_count": len(self.gaps),
        }


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        v = float(value)
        return v if math.isfinite(v) else None
    if isinstance(value, (pd.Timestamp, datetime)):
        if pd.isna(value):
            return None
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    return str(value)


def parse_iso_date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, pd.Timestamp):
        if pd.isna(value):
            return None
        if value.tz is not None or value != value.normalize():
            return None
        return value.date().isoformat()
    if isinstance(value, datetime):
        if value.tzinfo is not None or value.time() != time.min:
            return None
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        text = value.strip()
        if not _ISO_DATE_RE.fullmatch(text):
            return None
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError:
            return None
    return None


def normalize_stock_code(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip().upper()
    if re.fullmatch(r"(?:SH|SZ|BJ)\d{6}", text):
        text = f"{text[2:]}.{text[:2]}"
    elif re.fullmatch(r"\d{6}", text):
        if text.startswith(("4", "8", "92")):
            venue = "BJ"
        elif text.startswith(("6", "9")):
            venue = "SH"
        else:
            venue = "SZ"
        text = f"{text}.{venue}"
    return text if _CODE_RE.fullmatch(text) else None


def is_a_share_code(code: str | None) -> bool:
    if not code or not _CODE_RE.fullmatch(code):
        return False
    return (
        (code.endswith(".SH") and code.startswith("6"))
        or (code.endswith(".SZ") and code.startswith(("00", "30")))
        or (code.endswith(".BJ") and code.startswith(("43", "83", "87", "88", "92")))
    )


def _is_reparse_or_symlink(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def check_safe_local_path(
    raw_path: str | Path,
    *,
    root: Path | None = None,
    allow_missing: bool = False,
) -> tuple[Path | None, str | None]:
    """Validate path safety without mutating the filesystem."""
    if not isinstance(raw_path, (str, os.PathLike)):
        return None, "路径类型无效"
    text = os.fspath(raw_path)
    if not text or not str(text).strip():
        return None, "路径不能为空"
    if str(text).startswith(("\\\\", "//")):
        return None, "拒绝 UNC 网络路径"
    p = Path(text)
    if ".." in p.parts:
        return None, "路径不得包含上级目录分量 .."
    if not p.is_absolute():
        if root is None:
            p = Path(os.path.abspath(p))
        else:
            p = Path(os.path.abspath(root / p))
    else:
        p = Path(os.path.abspath(p))

    if root is not None:
        resolved_root = Path(os.path.abspath(root))
        try:
            if not p.is_relative_to(resolved_root):
                return None, "路径越出指定项目目录"
        except ValueError:
            return None, "路径越出指定项目目录"

    # Check reserved Windows device names & forbidden characters on non-anchor parts
    anchor_len = len(Path(p.anchor).parts) if p.anchor else 0
    for part in p.parts[anchor_len:]:
        if (
            _WINDOWS_DEVICE_RE.match(part)
            or part.endswith((" ", "."))
            or any(c in ':*?"<>|' or ord(c) < 32 for c in part)
        ):
            return None, f"路径含不安全分量：{part}"

    # Walk existing nodes to reject symlinks / Windows junctions
    for node in (*reversed(p.parents), p):
        if root is not None:
            resolved_root = Path(os.path.abspath(root))
            if node != resolved_root and not node.is_relative_to(resolved_root):
                continue
        try:
            info = node.lstat()
        except FileNotFoundError:
            if node == p and allow_missing:
                continue
            if allow_missing:
                continue
            return None, f"路径不存在：{p.name}"
        except OSError as exc:
            return None, f"无法检查路径：{exc}"
        if _is_reparse_or_symlink(info):
            return None, "路径包含符号链接或重解析点"
    return p, None


def read_json_strict(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    def _no_dups(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(f"JSON 存在重复键：{k}")
            out[k] = v
        return out

    try:
        info = path.lstat()
        if _is_reparse_or_symlink(info) or not stat.S_ISREG(info.st_mode):
            return None, f"JSON 文件不是普通文件：{path.name}"
        with path.open("rb") as stream:
            raw = stream.read(_MAX_JSON_BYTES + 1)
        if len(raw) > _MAX_JSON_BYTES:
            return None, f"JSON 超过大小上限：{path.name}"
        obj = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_no_dups)
        if not isinstance(obj, dict):
            return None, f"JSON 顶层须为对象：{path.name}"
        return obj, None
    except (OSError, UnicodeError, ValueError, TypeError, RecursionError) as exc:
        return None, str(exc)


def _load_table_from_path(
    path: Path,
    *,
    columns: Sequence[str] | None = None,
    start: str | None = None,
    end: str | None = None,
) -> tuple[pd.DataFrame | None, str | None]:
    suffix = path.suffix.lower()
    try:
        if suffix in (".parquet", ".pqt"):
            filters: list[tuple[str, str, Any]] = []
            if start is not None:
                filters.append(("date", ">=", pd.Timestamp(start)))
            if end is not None:
                filters.append(("date", "<=", pd.Timestamp(end)))
            try:
                frame = pd.read_parquet(path, columns=list(columns) if columns else None, filters=filters or None)
            except Exception:
                # Fallback if date column is string-typed in Parquet
                frame = pd.read_parquet(path, columns=list(columns) if columns else None)
            return frame, None
        if suffix == ".csv":
            usecols = list(columns) if columns else None
            frame = pd.read_csv(path, usecols=usecols, encoding="utf-8-sig", low_memory=False)
            return frame, None
        return None, f"不支持的表文件格式：{suffix}"
    except Exception as exc:
        return None, f"读取数据表失败（{path.name}）：{exc}"


def _read_parquet_schema_names(path: Path) -> tuple[list[str] | None, str | None]:
    try:
        import pyarrow.parquet as pq

        pf = pq.ParquetFile(path)
        try:
            return list(pf.schema_arrow.names), None
        finally:
            pf.close()
    except Exception as exc:
        return None, str(exc)


def _normalize_date_series(series: pd.Series, *, nullable: bool = False) -> tuple[pd.Series | None, str | None]:
    try:
        parsed = pd.to_datetime(series, errors="raise")
    except Exception as exc:
        return None, f"日期解析失败：{exc}"
    if isinstance(parsed.dtype, pd.DatetimeTZDtype):
        return None, "日期列不得含时区"
    present = parsed.dropna()
    if not nullable and len(present) != len(parsed):
        return None, "日期列包含缺失值"
    if len(present) and not present.eq(present.dt.normalize()).all():
        return None, "日期列包含非午夜时间"
    return parsed, None


def _lexical_path_key(raw: Any, project: Path | None) -> str | None:
    if isinstance(raw, Mapping):
        raw = raw.get("path")
    if not isinstance(raw, (str, os.PathLike)):
        return None
    text = os.fspath(raw)
    if not text:
        return None
    p = Path(text)
    if not p.is_absolute() and project is not None:
        combined = os.path.normpath(os.path.join(os.path.abspath(project), text))
    else:
        combined = os.path.normpath(os.path.abspath(text))
    return os.path.normcase(combined)


# =============================================================================
# 1. Stage Isolation & Strict OOS Protection
# =============================================================================

def check_stage_isolation(ctx: dict[str, Any]) -> DimensionResult:
    """Enforce stage data boundaries. Never stat/open/read test files pre-registration."""
    dim = DimensionResult("stage_isolation")
    stage = ctx.get("stage")
    strict_oos = bool(ctx.get("strict_oos", False))
    split = ctx.get("split")
    partitions = ctx.get("partitions")
    test_registered = bool(ctx.get("test_registered", False))
    freeze_id = ctx.get("freeze_id")
    tables = ctx.get("tables")
    project = ctx.get("project_path")

    has_split_mode = strict_oos or split is not None or partitions is not None
    dim.summary = {
        "strict_oos": strict_oos,
        "stage": stage,
        "test_registered": test_registered,
        "touched_test_files": False,
        "allowed_periods": [],
        "skipped_periods": [],
    }
    ctx["touched_test_files"] = False
    ctx["halt_data_reads"] = False

    if not has_split_mode:
        # Even outside explicit split mode, refuse leaked test.* in-memory tables if stage is learning
        if stage in ("train", "validation", "learning") and isinstance(tables, Mapping):
            leaked = sorted(k for k in tables if str(k).startswith("test."))
            if leaked:
                dim.add_issue(
                    "oos_test_table_leaked_in_learning",
                    "blocked",
                    "学习阶段禁止出现 test.* 测试表",
                    details={"stage": stage, "leaked_tables": leaked},
                    remediation="仅提供当前阶段允许的数据表，不要在学习阶段传入测试集",
                )
                ctx["halt_data_reads"] = True
        dim.summary["allowed_periods"] = [stage] if stage else ["all"]
        return dim

    # Validate split chronology purely from metadata (no filesystem access)
    period_order = ("train", "validation", "test")
    split_bounds: dict[str, tuple[str, str]] = {}
    if split is not None:
        if not isinstance(split, Mapping):
            dim.add_issue("invalid_split_spec", "blocked", "split 须为包含 train/validation/test 的字典")
            ctx["halt_data_reads"] = True
            return dim
        prev_end: str | None = None
        for p_name in period_order:
            bounds = split.get(p_name)
            if not isinstance(bounds, Mapping):
                dim.add_issue(
                    "invalid_split_spec",
                    "blocked",
                    f"split 缺少 {p_name} 起止区间",
                    details={"missing_period": p_name},
                )
                ctx["halt_data_reads"] = True
                return dim
            s_day = parse_iso_date(bounds.get("start"))
            e_day = parse_iso_date(bounds.get("end"))
            if not s_day or not e_day or s_day > e_day or (prev_end is not None and s_day <= prev_end):
                dim.add_issue(
                    "invalid_split_chronology",
                    "blocked",
                    "split 区间必须非空、互斥且严格按时间先后顺序排列",
                    details={"period": p_name, "start": bounds.get("start"), "end": bounds.get("end")},
                )
                ctx["halt_data_reads"] = True
                return dim
            split_bounds[p_name] = (s_day, e_day)
            prev_end = e_day

    # Purely lexical path reuse check across partitions (ZERO filesystem stat/open on test!)
    if isinstance(partitions, Mapping):
        seen_paths: dict[str, str] = {}
        for p_name in period_order:
            part_map = partitions.get(p_name)
            if not isinstance(part_map, Mapping):
                continue
            for tbl_name, desc in part_map.items():
                key = _lexical_path_key(desc, project)
                if key is None:
                    continue
                if key in seen_paths and seen_paths[key] != p_name:
                    dim.add_issue(
                        "partition_file_reused",
                        "blocked",
                        f"分期文件被跨阶段复用（{seen_paths[key]} 与 {p_name} 共用同一路径）",
                        details={"table": tbl_name, "periods": [seen_paths[key], p_name]},
                        remediation="为 train、validation、test 分别提供独立物理文件",
                    )
                    ctx["halt_data_reads"] = True
                else:
                    seen_paths[key] = p_name

    # Determine allowed periods for the requested stage
    effective_stage = stage or "learning"
    if effective_stage == "train":
        allowed = ("train",)
    elif effective_stage == "validation":
        allowed = ("validation",)
    elif effective_stage in ("learning", "train_validation", "fit", "freeze"):
        allowed = ("train", "validation")
    elif effective_stage in ("test", "evaluate", "evaluate_frozen", "oos"):
        allowed = ("test",)
    else:
        dim.add_issue(
            "invalid_stage",
            "blocked",
            f"不支持的阶段标识：{effective_stage}",
            details={"stage": effective_stage},
        )
        ctx["halt_data_reads"] = True
        return dim

    dim.summary["effective_stage"] = effective_stage
    dim.summary["allowed_periods"] = list(allowed)
    dim.summary["skipped_periods"] = [p for p in period_order if p not in allowed]

    # Guard 1: learning stages must NEVER inspect test files or leaked test tables
    if "test" not in allowed:
        if isinstance(tables, Mapping):
            leaked = sorted(k for k in tables if str(k).startswith("test."))
            if leaked:
                dim.add_issue(
                    "oos_test_table_leaked_in_learning",
                    "blocked",
                    "严格样本外保护：学习阶段传入了 test.* 表，拒绝读取",
                    details={"stage": effective_stage, "leaked_tables": leaked},
                )
                ctx["halt_data_reads"] = True
        dim.summary["test_partition_state"] = "untouched_pre_registration"
        dim.available_range = {
            "allowed_periods": list(allowed),
            "test_partition_state": "untouched_pre_registration",
        }
        ctx["allowed_periods"] = allowed
        return dim

    # Guard 2: test stage requires strict OOS registration BEFORE touching any test file!
    valid_freeze_id = isinstance(freeze_id, str) and bool(_SHA256_RE.fullmatch(freeze_id))
    if not test_registered or not valid_freeze_id:
        dim.add_issue(
            "oos_test_unregistered",
            "blocked",
            "严格样本外测试集尚未完成冻结登记，登记前禁止接触或读取测试文件",
            details={
                "stage": effective_stage,
                "test_registered": test_registered,
                "freeze_id_valid": valid_freeze_id,
                "touched_test_files": False,
            },
            remediation="先在学习阶段完成策略冻结登记并取得受信任 freeze_id 后，再执行样本外测试预检",
        )
        dim.summary["test_partition_state"] = "blocked_unregistered_untouched"
        ctx["allowed_periods"] = ()
        ctx["halt_data_reads"] = True
        return dim

    # Optional read-only Quant Lab SQLite verification of freeze_id & test_uses overlap
    if project is not None:
        db_path = project / ".quant-lab" / "experiments.sqlite3"
        try:
            db_exists = db_path.is_file() and not _is_reparse_or_symlink(db_path.lstat())
        except OSError:
            db_exists = False
        if db_exists:
            try:
                conn = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True, timeout=5)
                try:
                    cur = conn.cursor()
                    row = cur.execute(
                        "SELECT 1 FROM freezes WHERE freeze_id = ? LIMIT 1", (freeze_id,)
                    ).fetchone()
                    if row is None:
                        dim.add_issue(
                            "oos_freeze_not_found_in_project",
                            "blocked",
                            "项目冻结账本中未找到该 freeze_id，拒绝接触测试文件",
                            details={"freeze_id": freeze_id, "touched_test_files": False},
                        )
                        ctx["allowed_periods"] = ()
                        ctx["halt_data_reads"] = True
                        return dim
                    if "test" in split_bounds:
                        t_start, t_end = split_bounds["test"]
                        overlap = cur.execute(
                            "SELECT start, end, freeze_id FROM test_uses WHERE start <= ? AND end >= ? LIMIT 1",
                            (t_end, t_start),
                        ).fetchone()
                        if overlap is not None:
                            dim.add_issue(
                                "oos_test_already_consumed",
                                "blocked",
                                "请求的样本外测试区间与项目已消费的测试区间重叠，拒绝再次接触测试文件",
                                details={
                                    "requested_test": {"start": t_start, "end": t_end},
                                    "consumed_test": {"start": overlap[0], "end": overlap[1], "freeze_id": overlap[2]},
                                    "touched_test_files": False,
                                },
                            )
                            ctx["allowed_periods"] = ()
                            ctx["halt_data_reads"] = True
                            return dim
                finally:
                    conn.close()
            except sqlite3.Error as exc:
                dim.add_issue(
                    "oos_registry_unreadable",
                    "blocked",
                    f"无法只读校验项目冻结账本，拒绝接触测试文件：{exc}",
                    details={"touched_test_files": False},
                )
                ctx["allowed_periods"] = ()
                ctx["halt_data_reads"] = True
                return dim

    dim.summary["test_partition_state"] = "registered_allowed"
    dim.available_range = {
        "allowed_periods": list(allowed),
        "test_partition_state": "registered_allowed",
    }
    ctx["allowed_periods"] = allowed
    return dim


# =============================================================================
# 2. Dependencies & Output Environment
# =============================================================================

def check_dependencies_environment(ctx: dict[str, Any]) -> DimensionResult:
    dim = DimensionResult("dependencies_environment")
    profile = ctx["profile"]
    min_py = profile.get("min_python", (3, 10))
    py_ver = (sys.version_info.major, sys.version_info.minor, sys.version_info.micro)
    if (sys.version_info.major, sys.version_info.minor) < tuple(min_py):
        dim.add_issue(
            "python_version_unsupported",
            "blocked",
            f"Python 版本过低：当前 {py_ver[0]}.{py_ver[1]}，要求 >= {min_py[0]}.{min_py[1]}",
            details={"current": list(py_ver), "required_min": list(min_py)},
        )

    packages: list[str] = list(profile.get("required_packages", ()))
    if ctx.get("required_packages"):
        for pkg in ctx["required_packages"]:
            if pkg not in packages:
                packages.append(str(pkg))
    # Auto-detect HDF5 dependency if any source explicitly declares hdf5
    sources = ctx.get("sources")
    if isinstance(sources, Mapping):
        for val in sources.values():
            if isinstance(val, Mapping) and str(val.get("format", "")).lower() in ("hdf5", "h5"):
                if "h5py" not in packages:
                    packages.append("h5py")

    package_status: dict[str, str] = {}
    missing_packages: list[str] = []
    for pkg in packages:
        spec = importlib.util.find_spec(pkg)
        if spec is None:
            package_status[pkg] = "missing"
            missing_packages.append(pkg)
        else:
            package_status[pkg] = "ok"

    if missing_packages:
        dim.add_issue(
            "missing_dependency",
            "blocked",
            f"运行环境缺少必需依赖包：{', '.join(missing_packages)}",
            details={"missing_packages": missing_packages, "packages": package_status},
            remediation="在受控项目虚拟环境中补齐所需离线依赖后重试（不自动联网下载）",
        )

    output_info: dict[str, Any] = {"checked": False}
    raw_output = ctx.get("output_dir")
    must_not_exist = bool(ctx.get("output_must_not_exist", profile.get("output_must_not_exist", False)))
    project_path = ctx.get("project_path")
    output_confined = bool(ctx.get("output_confined", project_path is not None))

    if raw_output is not None:
        output_info["checked"] = True
        safe_out, err = check_safe_local_path(
            raw_output,
            root=project_path if output_confined else None,
            allow_missing=True,
        )
        if err or safe_out is None:
            dim.add_issue(
                "invalid_output_path",
                "blocked",
                f"输出路径不安全或越界：{err}",
                details={"output_dir": str(raw_output), "reason": err},
            )
            output_info["valid"] = False
        else:
            output_info["path"] = str(safe_out)
            exists = safe_out.exists()
            output_info["exists"] = exists
            if exists:
                if must_not_exist:
                    dim.add_issue(
                        "output_dir_already_exists",
                        "blocked",
                        "输出目录已存在，该操作要求使用新的空输出目录",
                        details={"output_dir": str(safe_out)},
                    )
                elif not safe_out.is_dir():
                    dim.add_issue(
                        "output_path_not_directory",
                        "blocked",
                        "输出路径已存在且不是目录",
                        details={"output_dir": str(safe_out)},
                    )
            # Check nearest existing ancestor is a writable directory (read-only check)
            ancestor = safe_out
            while not ancestor.exists() and ancestor != ancestor.parent:
                ancestor = ancestor.parent
            if not ancestor.exists() or not ancestor.is_dir():
                dim.add_issue(
                    "output_parent_missing",
                    "blocked",
                    "输出目录的已有上级路径不存在或不是目录",
                    details={"ancestor": str(ancestor)},
                )
                output_info["writable"] = False
            else:
                writable = os.access(ancestor, os.W_OK)
                output_info["ancestor"] = str(ancestor)
                output_info["writable"] = bool(writable)
                if not writable:
                    dim.add_issue(
                        "output_dir_not_writable",
                        "blocked",
                        "输出目录（或其父目录）不可写",
                        details={"ancestor": str(ancestor)},
                    )

    dim.summary = {
        "python_version": f"{py_ver[0]}.{py_ver[1]}.{py_ver[2]}",
        "packages": package_status,
        "missing_packages": missing_packages,
        "output": output_info,
    }
    return dim


# =============================================================================
# 3. Authorization (Offline -> Unknown unless explicitly denied by offline catalog)
# =============================================================================

def _parse_offline_catalog(raw_catalog: Any) -> tuple[dict[str, dict[str, Any]] | None, str | None]:
    if raw_catalog is None:
        return None, None
    # Support shared.factor_lab_data.catalog.FactorCatalog instance directly
    if hasattr(raw_catalog, "entries") and isinstance(getattr(raw_catalog, "entries"), Mapping):
        parsed: dict[str, dict[str, Any]] = {}
        for fid, entry in raw_catalog.entries.items():
            parsed[str(fid)] = {
                "authorized_start": getattr(entry, "authorized_start", None),
                "authorized_end": getattr(entry, "authorized_end", None),
            }
        return parsed, None
    if isinstance(raw_catalog, Mapping):
        if isinstance(raw_catalog.get("entries"), Mapping):
            return {str(k): dict(v) if isinstance(v, Mapping) else {} for k, v in raw_catalog["entries"].items()}, None
        items = raw_catalog.get("factors") or raw_catalog.get("authorized_factors") or raw_catalog.get("items")
        if isinstance(items, (list, tuple)):
            default_start = parse_iso_date(raw_catalog.get("authorized_start") or raw_catalog.get("start"))
            default_end = parse_iso_date(raw_catalog.get("authorized_end") or raw_catalog.get("end"))
            out: dict[str, dict[str, Any]] = {}
            for item in items:
                if isinstance(item, str):
                    out[item] = {"authorized_start": default_start, "authorized_end": default_end}
                elif isinstance(item, Mapping):
                    fid = item.get("factor_id") or item.get("factor") or item.get("id")
                    if fid:
                        cov = item.get("coverage") if isinstance(item.get("coverage"), Mapping) else {}
                        out[str(fid)] = {
                            "authorized_start": parse_iso_date(
                                item.get("authorized_start") or item.get("start") or cov.get("start") or default_start
                            ),
                            "authorized_end": parse_iso_date(
                                item.get("authorized_end") or item.get("end") or cov.get("end") or default_end
                            ),
                        }
            return out, None
        return None, "无法识别的离线授权目录结构"
    return None, "离线授权目录格式不受支持"


def check_authorization(ctx: dict[str, Any]) -> DimensionResult:
    dim = DimensionResult("authorization")
    raw_catalog = ctx.get("authorization_catalog")
    req_factors: list[str] = list(ctx.get("effective_required_factors", ()))
    req_start = parse_iso_date(ctx.get("start"))
    req_end = parse_iso_date(ctx.get("end"))
    cache_reuse = ctx.get("cache_reuse")

    # First check if Group C cache_reuse explicitly rejected authorization/account scope
    if isinstance(cache_reuse, Mapping):
        c_auth = str(cache_reuse.get("authorization_state", "")).strip().lower()
        c_rej = [str(r).strip().lower() for r in (cache_reuse.get("rejection_codes") or ())]
        auth_rej_codes = {
            "account_scope_mismatch",
            "account_scope_unknown",
            "account_scope_conflict",
            "unauthorized_factor",
            "unauthorized_window",
        }
        matched_rej = [r for r in c_rej if r in auth_rej_codes]
        if c_auth in ("rejected", "denied") or matched_rej:
            dim.summary = {
                "authorization_state": "denied",
                "offline_only": True,
                "credentials_read": False,
                "network_checked": False,
                "cache_auth_rejection": matched_rej or [c_auth],
            }
            dim.add_issue(
                "authorization_denied",
                "blocked",
                f"缓存账户或授权范围校验被明确拒绝（{', '.join(matched_rej) if matched_rej else c_auth}），严禁以授权未知为由跨账号复用",
                details={
                    "authorization_required": True,
                    "rejection_codes": matched_rej,
                    "cache_authorization_state": c_auth,
                },
                remediation="请使用同账户同授权范围的已校验导出，或确认明确授权后重试",
            )
            dim.add_gap(
                "authorization_required",
                blocking=True,
                is_trailing_immature=False,
                message="缓存账户或授权范围校验未通过",
                details={"authorization_required": True, "rejection_codes": matched_rej},
            )
            return dim

    if raw_catalog is None:
        dim.summary = {
            "authorization_state": "unknown",
            "offline_only": True,
            "credentials_read": False,
            "network_checked": False,
        }
        dim.add_issue(
            "authorization_unverified_offline",
            "unknown",
            "离线预检不联网且不读取凭据，无法确认在线授权状态（标记为未知，不误判为拒绝，亦不可据此跨账号复用）",
            details={"offline_only": True, "required_factors": req_factors},
            remediation="如需确认实时授权，请通过受控在线通道查询因子目录",
        )
        return dim

    catalog_map, err = _parse_offline_catalog(raw_catalog)
    if err or catalog_map is None:
        dim.summary = {"authorization_state": "unknown", "offline_only": True, "catalog_error": err}
        dim.add_issue(
            "authorization_unverified_offline",
            "unknown",
            f"离线授权快照无法解析，授权状态标为未知：{err}",
            details={"error": err, "offline_only": True},
        )
        return dim

    denied_factors: list[str] = []
    window_mismatches: list[dict[str, Any]] = []
    auth_ranges: dict[str, dict[str, Any]] = {}
    for fid in req_factors:
        if fid not in catalog_map:
            denied_factors.append(fid)
            continue
        meta = catalog_map[fid]
        a_start = meta.get("authorized_start")
        a_end = meta.get("authorized_end")
        auth_ranges[fid] = {"authorized_start": a_start, "authorized_end": a_end}
        if req_start and a_start and req_start < a_start:
            window_mismatches.append(
                {"factor": fid, "requested_start": req_start, "authorized_start": a_start, "authorized_end": a_end}
            )
        elif req_end and a_end and req_end > a_end:
            window_mismatches.append(
                {"factor": fid, "requested_end": req_end, "authorized_start": a_start, "authorized_end": a_end}
            )

    if denied_factors:
        dim.add_issue(
            "authorization_denied",
            "blocked",
            f"请求因子不在已提供离线授权目录中：{', '.join(denied_factors)}",
            details={"denied_factors": denied_factors, "authorization_required": True, "reason": "factor_not_in_offline_catalog"},
        )
        dim.add_gap(
            "authorization_required",
            blocking=True,
            is_trailing_immature=False,
            message=f"因子未在授权目录中：{', '.join(denied_factors)}",
            details={"denied_factors": denied_factors, "authorization_required": True},
        )
    if window_mismatches:
        dim.add_issue(
            "authorization_denied",
            "blocked",
            "请求时间区间超出离线授权目录覆盖范围，拒绝静默截断区间",
            details={"mismatches": window_mismatches, "authorization_required": True, "reason": "window_outside_authorized_range"},
        )
        dim.add_gap(
            "authorization_required",
            blocking=True,
            is_trailing_immature=False,
            message="请求时间区间超出授权范围",
            details={"mismatches": window_mismatches, "authorization_required": True},
        )

    dim.available_range = {"by_factor": auth_ranges} if auth_ranges else {}

    # Even when offline snapshot matches, live server status remains unknown offline
    if not denied_factors and not window_mismatches:
        dim.summary = {
            "authorization_state": "unknown",
            "offline_snapshot_matched": True,
            "offline_only": True,
            "credentials_read": False,
            "network_checked": False,
        }
        dim.add_issue(
            "authorization_unverified_offline",
            "unknown",
            "已核对离线授权快照，但离线模式不联网且不读凭据，实时授权状态仍标为未知",
            details={"offline_snapshot_matched": True, "checked_factors": req_factors, "offline_only": True},
        )
    else:
        dim.summary = {
            "authorization_state": "denied",
            "offline_snapshot_matched": False,
            "offline_only": True,
            "credentials_read": False,
            "network_checked": False,
        }
    return dim


# =============================================================================
# Flat Dataset Inspection (Read-Only, Mirrors xyquant_flat.py Contracts)
# =============================================================================

def inspect_flat_dataset(project: Path, name: str) -> dict[str, Any]:
    """Read-only inspection of xyquant-data/inputs/datasets/<name>/manifest.json."""
    if name not in _FLAT_DATASET_SPECS:
        return {"dataset": name, "present": False, "error": f"未知基础数据集：{name}"}
    contract, single = _FLAT_DATASET_SPECS[name]
    ds_dir = project / "xyquant-data" / "inputs" / "datasets" / name
    manifest_path = ds_dir / "manifest.json"
    safe_manifest, path_err = check_safe_local_path(manifest_path, root=project, allow_missing=False)
    if path_err or safe_manifest is None:
        return {
            "dataset": name,
            "present": False,
            "error": f"缺少 inputs/datasets/{name}/manifest.json",
        }
    manifest, json_err = read_json_strict(safe_manifest)
    if json_err or manifest is None:
        return {"dataset": name, "present": False, "error": f"{name} 清单读取失败：{json_err}"}
    if manifest.get("dataset_id") != name or manifest.get("contract") != contract:
        return {
            "dataset": name,
            "present": False,
            "error": f"inputs/datasets/{name} 清单身份或数据契约不符",
        }
    coverage = manifest.get("coverage")
    files = manifest.get("files")
    if not isinstance(coverage, Mapping) or not isinstance(files, Mapping) or not files:
        return {"dataset": name, "present": False, "error": f"inputs/datasets/{name} 清单缺少覆盖范围或文件列表"}
    c_start = parse_iso_date(coverage.get("start"))
    c_end = parse_iso_date(coverage.get("end"))
    if not c_start or not c_end or c_start > c_end:
        return {"dataset": name, "present": False, "error": f"inputs/datasets/{name} 覆盖范围无效"}

    missing_files: list[str] = []
    size_mismatches: list[str] = []
    for fname, sig in files.items():
        fpath, ferr = check_safe_local_path(ds_dir / fname, root=project, allow_missing=False)
        if ferr or fpath is None:
            missing_files.append(fname)
            continue
        expected_bytes = sig.get("bytes") if isinstance(sig, Mapping) else None
        try:
            actual_bytes = fpath.stat().st_size
        except OSError:
            missing_files.append(fname)
            continue
        if isinstance(expected_bytes, int) and actual_bytes != expected_bytes:
            size_mismatches.append(fname)

    if missing_files or size_mismatches:
        return {
            "dataset": name,
            "present": False,
            "version": manifest.get("version"),
            "start": c_start,
            "end": c_end,
            "missing_files": missing_files,
            "size_mismatches": size_mismatches,
            "error": f"inputs/datasets/{name} 数据文件缺失或大小不符",
        }
    return {
        "dataset": name,
        "present": True,
        "dir": ds_dir,
        "version": manifest.get("version"),
        "contract": contract,
        "single": single,
        "start": c_start,
        "end": c_end,
        "files": dict(files),
        "known_gaps": list(manifest.get("known_gaps", [])),
    }


def _inspect_zip_factors(path: Path) -> tuple[list[str] | None, str | None]:
    try:
        with zipfile.ZipFile(path) as zf:
            found: list[str] = []
            for info in zf.infolist():
                if info.is_dir():
                    continue
                if stat.S_ISLNK(info.external_attr >> 16):
                    return None, f"ZIP 含符号链接成员：{info.filename}"
                if "/" in info.filename or "\\" in info.filename or ".." in info.filename:
                    return None, f"ZIP 含不安全路径成员：{info.filename}"
                if info.filename.endswith(".parquet"):
                    found.append(info.filename[: -len(".parquet")])
            return sorted(set(found)), None
    except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
        return None, f"ZIP 文件损坏或不可读：{exc}"


# =============================================================================
# 4. Required Factors & Datasets
# =============================================================================

def check_required_factors(ctx: dict[str, Any]) -> DimensionResult:
    dim = DimensionResult("required_factors")
    if ctx.get("halt_data_reads"):
        dim.status = "skipped"
        dim.summary = {"skipped_reason": "halted_by_stage_isolation"}
        return dim

    op = ctx["canonical_operation"]
    project = ctx.get("project_path")
    methods = list(ctx.get("effective_methods", ()))
    req_datasets = list(ctx.get("effective_required_datasets", ()))
    req_factors = list(ctx.get("effective_required_factors", ()))
    cache_reuse = ctx.get("cache_reuse")
    tables = ctx.get("active_tables") or {}
    sources = ctx.get("active_sources") or {}

    dataset_reports: dict[str, dict[str, Any]] = {}
    missing_datasets: list[str] = []
    by_method_datasets: dict[str, dict[str, Any]] = {}

    # Inspect managed flat datasets when project is provided and datasets are required
    if project is not None and req_datasets:
        for ds in req_datasets:
            report = inspect_flat_dataset(project, ds)
            dataset_reports[ds] = report
            if not report.get("present"):
                missing_datasets.append(ds)
                method_tag = None
                if op == "portfolio-attribution":
                    if ds == "barra-exposures":
                        method_tag = "barra"
                    elif ds == "industry-classification":
                        method_tag = "brinson"
                dim.add_issue(
                    "missing_dataset",
                    "blocked",
                    f"缺少必需基础数据集 {ds}：{report.get('error', '未找到')}（拒绝静默降级或回退旧源）",
                    details={"dataset": ds, "method": method_tag, "error": report.get("error")},
                    remediation=f"补齐 xyquant-data/inputs/datasets/{ds}/ 及有效 manifest.json 后重试",
                )
                dim.add_gap(
                    "missing_dataset",
                    blocking=True,
                    is_trailing_immature=False,
                    message=f"缺少数据集 {ds}",
                    details={"dataset": ds, "method": method_tag},
                )
        ctx["flat_datasets"] = dataset_reports

        if op == "portfolio-attribution":
            for m in methods:
                needed = ["trading-calendar", "attribution-market"]
                if m == "brinson":
                    needed.append("industry-classification")
                elif m == "barra":
                    needed.append("barra-exposures")
                m_missing = [d for d in needed if not dataset_reports.get(d, {}).get("present")]
                by_method_datasets[m] = {
                    "datasets_ready": len(m_missing) == 0,
                    "missing_datasets": m_missing,
                }

    # Check required factors across active tables, cache_reuse summary, and local factor sources
    available_factors: set[str] = set()
    factor_sources_checked: list[str] = []
    factors_df = tables.get("factors")
    if isinstance(factors_df, pd.DataFrame):
        factor_sources_checked.append("in_memory_table")
        if "factor" in factors_df.columns:
            available_factors.update(str(v) for v in factors_df["factor"].dropna().unique())
        else:
            # Wide-format factor table (date, stock_code, <factor_cols...>)
            non_factor = {"date", "stock_code", "stock_cd", "available_date", "available_at"}
            available_factors.update(str(c) for c in factors_df.columns if c not in non_factor)

    # Integrate Group C cache_reuse summary if provided
    if isinstance(cache_reuse, Mapping):
        factor_sources_checked.append("cache_reuse_summary")
        covered = cache_reuse.get("covered_factors") or cache_reuse.get("factors") or ()
        if isinstance(covered, (list, tuple, set)):
            available_factors.update(str(f) for f in covered)
        cache_status = str(cache_reuse.get("status", "")).lower()
        cache_decision = str(cache_reuse.get("decision", "")).lower()
        rej_codes = list(cache_reuse.get("rejection_codes") or ())
        non_auth_rej = [
            r for r in rej_codes
            if r not in {
                "account_scope_mismatch",
                "account_scope_unknown",
                "account_scope_conflict",
                "unauthorized_factor",
                "unauthorized_window",
            }
        ]
        if cache_status in ("invalid", "rejected") or cache_decision == "rejected":
            if non_auth_rej or not rej_codes:
                dim.add_issue(
                    "invalid_factor_cache",
                    "blocked",
                    f"缓存复用检查拒绝本地因子缓存（原因：{', '.join(non_auth_rej) if non_auth_rej else cache_decision or cache_status}）",
                    details={"decision": cache_decision or cache_status, "rejection_codes": rej_codes},
                )
        if cache_reuse.get("fast_scan_only") is True and not cache_reuse.get("content_verified") and cache_reuse.get("reusable_without_fetch"):
            dim.add_issue(
                "cache_fast_scan_unverified",
                "warn",
                "缓存复用目前仅完成 Phase-1 计划快扫（计划可用），执行前仍须完成 Phase-2 SHA-256 与实际内容校验",
                details={"fast_scan_only": True, "content_verified": False},
            )
        c_missing = cache_reuse.get("missing_factors") or ()
        for mf in c_missing:
            if str(mf) not in req_factors:
                req_factors.append(str(mf))
        if isinstance(cache_reuse.get("by_method"), Mapping):
            for m_name, m_val in cache_reuse["by_method"].items():
                if not isinstance(m_val, Mapping):
                    continue
                m_exec = bool(m_val.get("executable", m_val.get("reusable_without_fetch", False)))
                by_method_datasets[str(m_name)] = {
                    "executable": m_exec,
                    "outcome": m_val.get("outcome"),
                    "missing_factors": list(m_val.get("missing_factors") or ()),
                }
                if not m_exec:
                    m_reasons = list(m_val.get("rejection_codes") or ())
                    m_code = m_reasons[0] if m_reasons else str(m_val.get("outcome") or "cache_miss")
                    dim.add_issue(
                        m_code,
                        "blocked",
                        f"方法 {m_name} 的本地缓存未通过复用校验（{m_code}）",
                        details={"method": str(m_name), "rejection_codes": m_reasons, "missing_factors": list(m_val.get("missing_factors") or ())},
                    )

    # Check explicit local factor file sources (read-only metadata)
    factor_src = sources.get("factors")
    if factor_src is not None:
        factor_sources_checked.append("sources.factors")
        descs = factor_src if isinstance(factor_src, (list, tuple)) else [factor_src]
        for desc in descs:
            raw_p = desc.get("path") if isinstance(desc, Mapping) else desc
            if not raw_p:
                continue
            safe_p, err = check_safe_local_path(raw_p, root=project, allow_missing=False)
            if err or safe_p is None:
                dim.add_issue(
                    "missing_factor_source",
                    "blocked",
                    f"因子源文件缺失或不安全：{err}",
                    details={"source": str(raw_p)},
                )
                continue
            if safe_p.suffix.lower() == ".zip":
                z_factors, z_err = _inspect_zip_factors(safe_p)
                if z_err or z_factors is None:
                    dim.add_issue("invalid_factor_zip", "blocked", f"因子 ZIP 校验失败：{z_err}")
                else:
                    available_factors.update(z_factors)
            elif isinstance(desc, Mapping) and desc.get("factors"):
                available_factors.update(str(f) for f in desc["factors"])
            elif isinstance(desc, Mapping) and desc.get("factor"):
                available_factors.add(str(desc["factor"]))
            elif safe_p.suffix.lower() in (".parquet", ".pqt", ".csv"):
                df_tmp, load_err = _load_table_from_path(safe_p)
                if load_err or df_tmp is None:
                    dim.add_issue("unreadable_factor_source", "blocked", f"无法读取因子文件：{load_err}")
                else:
                    if "factor" in df_tmp.columns:
                        available_factors.update(str(v) for v in df_tmp["factor"].dropna().unique())
                    elif "alpha" in df_tmp.columns:
                        available_factors.add(safe_p.stem)
                    else:
                        non_factor = {"date", "stock_code", "stock_cd", "available_date", "available_at"}
                        available_factors.update(str(c) for c in df_tmp.columns if c not in non_factor)
                    if "factors" not in tables:
                        tables["factors"] = df_tmp

    missing_factors = [f for f in req_factors if f not in available_factors]
    if req_factors and missing_factors:
        dim.add_issue(
            "missing_required_factor",
            "blocked",
            f"缺少操作必需因子：{', '.join(missing_factors)}（拒绝填零或静默忽略缺失因子）",
            details={
                "required_factors": req_factors,
                "available_factors": sorted(available_factors),
                "missing_factors": missing_factors,
                "checked_sources": factor_sources_checked,
            },
            remediation="提供包含全部必需因子的本地已校验导出或缓存后重试",
        )
        for mf in missing_factors:
            dim.add_gap(
                "missing_factor",
                blocking=True,
                is_trailing_immature=False,
                message=f"缺少必需因子 {mf}",
                details={"factor": mf},
            )

    # Check if all values for a required factor are missing/non-finite in in-memory table
    if isinstance(tables.get("factors"), pd.DataFrame) and req_factors:
        fdf = tables["factors"]
        if "factor" in fdf.columns and "value" in fdf.columns:
            for fid in req_factors:
                if fid in missing_factors:
                    continue
                sub = fdf.loc[fdf["factor"] == fid, "value"]
                vals = pd.to_numeric(sub, errors="coerce")
                finite_count = int(np.isfinite(vals.to_numpy(dtype=float, na_value=np.nan)).sum())
                if len(sub) > 0 and finite_count == 0:
                    dim.add_issue(
                        "factor_all_missing_values",
                        "blocked",
                        f"必需因子 {fid} 在请求数据中全部缺失/非有限值（拒绝填零）",
                        details={"factor": fid, "rows": int(len(sub)), "finite_rows": 0},
                    )
                    dim.add_gap(
                        "missing_factor",
                        blocking=True,
                        is_trailing_immature=False,
                        message=f"因子 {fid} 有效值为 0",
                        details={"factor": fid, "rows": int(len(sub))},
                    )

    dim.summary = {
        "required_datasets": req_datasets,
        "missing_datasets": missing_datasets,
        "required_factors": req_factors,
        "available_factors": sorted(available_factors),
        "missing_factors": missing_factors,
        "by_method": by_method_datasets,
    }
    if dataset_reports:
        dim.available_range["datasets"] = {
            k: {"present": bool(v.get("present")), "start": v.get("start"), "end": v.get("end")}
            for k, v in dataset_reports.items()
        }
    return dim


# =============================================================================
# 5. Time Coverage & Schedule Validation
# =============================================================================

def _attribution_schedule(
    calendar: pd.DatetimeIndex,
    start: pd.Timestamp,
    end: pd.Timestamp,
    frequency: str,
) -> tuple[list[tuple[pd.Timestamp, pd.Timestamp]] | None, str | None]:
    if len(calendar) <= 2 or not calendar.is_monotonic_increasing or calendar.has_duplicates:
        return None, "交易日历需完整、升序、无重复"
    if start > end:
        return None, "起始日期不能晚于结束日期"
    if calendar.min() >= start or calendar.max() <= end:
        return None, "交易日历需要覆盖请求起点之前和终点之后"
    if frequency == "daily":
        pairs = [(calendar[i - 1], calendar[i]) for i in range(1, len(calendar)) if start <= calendar[i] <= end]
        return (pairs, None) if pairs else (None, "区间内没有交易日")
    code = "W-SUN" if frequency == "weekly" else "M"
    labels = calendar.to_period(code)
    if labels[0] >= start.to_period(code) or labels[-1] <= end.to_period(code):
        return None, "周/月日历需覆盖请求前后各一周期，以确认完整周期"
    groups = [(key, calendar[labels == key]) for key in labels.unique()]
    result = [
        (groups[i - 1][1][-1], groups[i][1][-1])
        for i in range(1, len(groups) - 1)
        if start <= groups[i][1][0] and groups[i][1][-1] <= end
    ]
    if not result:
        return None, "区间内没有完整周期"
    return result, None


def _load_calendar_index(ctx: dict[str, Any]) -> tuple[pd.DatetimeIndex | None, str | None]:
    tables = ctx.get("active_tables") or {}
    if isinstance(tables.get("calendar"), pd.DataFrame):
        cal_df = tables["calendar"]
        if "date" not in cal_df.columns:
            return None, "calendar 表缺少 date 列"
        dates, err = _normalize_date_series(cal_df["date"])
        if err or dates is None:
            return None, err
        idx = pd.DatetimeIndex(dates)
        if idx.has_duplicates or not idx.is_monotonic_increasing:
            return None, "交易日历存在重复或未升序排列"
        return idx, None

    sources = ctx.get("active_sources") or {}
    project = ctx.get("project_path")
    if "calendar" in sources:
        desc = sources["calendar"]
        raw_p = desc.get("path") if isinstance(desc, Mapping) else desc
        safe_p, err = check_safe_local_path(raw_p, root=project, allow_missing=False)
        if err or safe_p is None:
            return None, f"日历文件缺失或不安全：{err}"
        df, lerr = _load_table_from_path(safe_p, columns=["date"])
        if lerr or df is None:
            return None, lerr
        dates, derr = _normalize_date_series(df["date"])
        if derr or dates is None:
            return None, derr
        idx = pd.DatetimeIndex(dates)
        if idx.has_duplicates or not idx.is_monotonic_increasing:
            return None, "交易日历存在重复或未升序排列"
        tables["calendar"] = pd.DataFrame({"date": dates})
        return idx, None

    flat_ds = ctx.get("flat_datasets") or {}
    cal_info = flat_ds.get("trading-calendar")
    if cal_info and cal_info.get("present"):
        cal_path = Path(cal_info["dir"]) / "calendar.parquet"
        df, lerr = _load_table_from_path(cal_path, columns=["date"])
        if lerr or df is None:
            return None, lerr
        dates, derr = _normalize_date_series(df["date"])
        if derr or dates is None:
            return None, derr
        idx = pd.DatetimeIndex(dates)
        if idx.has_duplicates or not idx.is_monotonic_increasing:
            return None, "基础交易日历存在重复或未升序排列"
        return idx, None

    # Legacy attribution data_root catalog calendar
    data_root = ctx.get("data_root_path")
    if data_root is not None:
        cat_path = data_root / "catalog.json"
        cat, cerr = read_json_strict(cat_path)
        if not cerr and cat and isinstance(cat.get("calendar"), str):
            safe_c, perr = check_safe_local_path(data_root / cat["calendar"], root=data_root, allow_missing=False)
            if not perr and safe_c is not None:
                df, lerr = _load_table_from_path(safe_c, columns=["date"])
                if not lerr and df is not None:
                    dates, derr = _normalize_date_series(df["date"])
                    if not derr and dates is not None:
                        idx = pd.DatetimeIndex(dates)
                        if idx.has_duplicates or not idx.is_monotonic_increasing:
                            return None, "交易日历存在重复或未升序排列"
                        return idx, None
    return None, None


def _idea_signal_sessions(ctx, calendar, start, end, as_of):
    if __package__:
        from .factor_lab_engine.calendar import select_rebalance_dates
    else:
        from factor_lab_engine.calendar import select_rebalance_dates

    # Match the idea engine's closed-month rule, including a weekend month end.
    cutoff = pd.Timestamp(as_of)
    visible = calendar[calendar <= cutoff]
    if visible.empty:
        raise ValueError("calendar has no sessions at or before as_of")
    through = visible[-1]
    explicit = (ctx.get("extra") or {}).get("calendar_through")
    if explicit is not None:
        through = pd.Timestamp(explicit)
        if not visible[-1] <= through <= cutoff:
            raise ValueError("calendar_through must cover the last visible session and be at or before as_of")
    else:
        month_end = through + pd.offsets.MonthEnd(0)
        if month_end <= cutoff and through >= pd.offsets.BDay().rollback(month_end):
            through = month_end
    scheduled = select_rebalance_dates(
        visible.strftime("%Y-%m-%d").tolist(), start, end, ctx["frequency"],
        calendar_through=through.date().isoformat(),
    )
    return pd.DatetimeIndex(scheduled), through.date().isoformat()


def check_time_coverage(ctx: dict[str, Any]) -> DimensionResult:
    dim = DimensionResult("time_coverage")
    if ctx.get("halt_data_reads"):
        dim.status = "skipped"
        dim.summary = {"skipped_reason": "halted_by_stage_isolation"}
        return dim

    raw_start = ctx.get("start")
    raw_end = ctx.get("end")
    raw_as_of = ctx.get("as_of")
    start = parse_iso_date(raw_start) if raw_start is not None else None
    end = parse_iso_date(raw_end) if raw_end is not None else None
    as_of = parse_iso_date(raw_as_of) if raw_as_of is not None else None

    if raw_start is not None and start is None:
        dim.add_issue("invalid_date_format", "blocked", f"start 日期格式无效（须为 YYYY-MM-DD）：{raw_start}")
    if raw_end is not None and end is None:
        dim.add_issue("invalid_date_format", "blocked", f"end 日期格式无效（须为 YYYY-MM-DD）：{raw_end}")
    if raw_as_of is not None and as_of is None:
        dim.add_issue("invalid_date_format", "blocked", f"as_of 日期格式无效（须为 YYYY-MM-DD）：{raw_as_of}")
    if start and end and start > end:
        dim.add_issue(
            "invalid_date_range",
            "blocked",
            f"起始日期 {start} 晚于结束日期 {end}",
            details={"start": start, "end": end},
        )
    if end and as_of and end > as_of:
        dim.add_issue(
            "end_after_as_of",
            "blocked",
            f"结束日期 {end} 晚于观察截止日 as_of={as_of}",
            details={"end": end, "as_of": as_of},
        )

    cal_idx, cal_err = _load_calendar_index(ctx)
    if cal_err:
        dim.add_issue("invalid_calendar", "blocked", f"交易日历校验失败：{cal_err}")
    elif ctx["canonical_operation"] == "idea" and (cal_idx is None or cal_idx.empty):
        dim.add_issue("missing_calendar", "blocked", "缺少非空的日频交易日历")
    elif cal_idx is not None and len(cal_idx) > 0:
        ctx["calendar_index"] = cal_idx
        cal_start = cal_idx.min().date().isoformat()
        cal_end = cal_idx.max().date().isoformat()
        dim.available_range["calendar_start"] = cal_start
        dim.available_range["calendar_end"] = cal_end
        dim.available_range["calendar_sessions"] = int(len(cal_idx))

        coverage_end = cal_end
        if ctx["canonical_operation"] == "idea" and ctx.get("frequency") and start and end and as_of:
            try:
                sessions, coverage_end = _idea_signal_sessions(ctx, cal_idx, start, end, as_of)
            except ValueError as exc:
                dim.add_issue("invalid_idea_schedule", "blocked", f"计划信号日校验失败：{exc}")
            else:
                ctx["idea_signal_sessions"] = sessions
                dim.summary["scheduled_signal_days"] = len(sessions)

        if start and start < cal_start:
            dim.add_issue(
                "time_coverage_insufficient",
                "blocked",
                f"交易日历起始日 {cal_start} 晚于请求开始日 {start}（拒绝静默缩窗）",
                details={"calendar_start": cal_start, "requested_start": start},
            )
        if end and end > coverage_end:
            dim.add_issue(
                "time_coverage_insufficient",
                "blocked",
                f"交易日历结束日 {cal_end} 早于请求结束日 {end}（拒绝静默缩窗）",
                details={"calendar_end": cal_end, "requested_end": end},
            )

        # Portfolio-attribution schedule & industry boundary verification
        if ctx["canonical_operation"] == "portfolio-attribution" and start and end:
            raw_freq = ctx.get("frequency") or "monthly"
            freq = _ATTRIBUTION_FREQUENCIES.get(str(raw_freq).strip())
            if freq is None:
                dim.add_issue(
                    "invalid_frequency",
                    "blocked",
                    f"归因频率仅支持 daily/weekly/monthly，收到：{raw_freq}",
                )
            else:
                ctx["resolved_frequency"] = freq
                periods, sched_err = _attribution_schedule(
                    cal_idx, pd.Timestamp(start), pd.Timestamp(end), freq
                )
                if sched_err or not periods:
                    dim.add_issue(
                        "attribution_schedule_invalid",
                        "blocked",
                        f"归因周期边界不满足要求：{sched_err}",
                        details={"start": start, "end": end, "frequency": freq},
                    )
                else:
                    ctx["attribution_periods"] = periods
                    dim.summary["scheduled_periods"] = [
                        {"period_start": str(t0.date()), "period_end": str(t1.date())} for t0, t1 in periods
                    ]
                    low_s = str(periods[0][0].date())
                    high_s = str(periods[-1][1].date())
                    flat_ds = ctx.get("flat_datasets") or {}
                    mkt = flat_ds.get("attribution-market")
                    if mkt and mkt.get("present"):
                        if not (mkt["start"] <= low_s and high_s <= mkt["end"]):
                            dim.add_issue(
                                "time_coverage_insufficient",
                                "blocked",
                                f"attribution-market 覆盖 [{mkt['start']}, {mkt['end']}] 未完整覆盖归因所需 [{low_s}, {high_s}]",
                                details={"dataset": "attribution-market", "dataset_start": mkt["start"], "dataset_end": mkt["end"], "needed_start": low_s, "needed_end": high_s},
                            )
                    ind = flat_ds.get("industry-classification")
                    if ind and ind.get("present") and "brinson" in ctx.get("effective_methods", ()):
                        if ind["start"] > low_s:
                            dim.add_issue(
                                "industry_coverage_insufficient",
                                "blocked",
                                f"历史行业分类起始日 {ind['start']} 晚于首个期初 {low_s}，不能向后填充",
                                details={"industry_start": ind["start"], "first_period_start": low_s},
                            )
                        last_ind_m = pd.Timestamp(ind["end"]).to_period("M") + 1
                        if periods[-1][0].to_period("M") > last_ind_m:
                            dim.add_issue(
                                "industry_coverage_insufficient",
                                "blocked",
                                f"历史行业分类截至 {ind['end']} 过早，不能用旧分类填补期末 {periods[-1][0].date()}",
                                details={"industry_end": ind["end"], "last_period_start": str(periods[-1][0].date())},
                            )

    # Check cache_reuse date coverage & missing_ranges (Group C) if provided
    cache_reuse = ctx.get("cache_reuse")
    if isinstance(cache_reuse, Mapping) and start and end:
        c_start = parse_iso_date(cache_reuse.get("covered_start") or cache_reuse.get("start"))
        c_end = parse_iso_date(cache_reuse.get("covered_end") or cache_reuse.get("end"))
        c_missing_ranges = cache_reuse.get("missing_ranges") or ()
        if c_start and c_end:
            dim.available_range["cache_start"] = c_start
            dim.available_range["cache_end"] = c_end
        if c_missing_ranges:
            dim.add_issue(
                "cache_time_coverage_partial",
                "blocked",
                f"本地缓存存在 {len(c_missing_ranges)} 段未覆盖日期缺口（拒绝静默缩窗）",
                details={
                    "cache_start": c_start,
                    "cache_end": c_end,
                    "requested_start": start,
                    "requested_end": end,
                    "missing_ranges": list(c_missing_ranges),
                },
            )
            dim.add_gap(
                "date_coverage_gap",
                blocking=True,
                is_trailing_immature=False,
                message=f"缓存缺少 {len(c_missing_ranges)} 段日期覆盖",
                details={"missing_ranges": list(c_missing_ranges)},
            )
        elif c_start and c_end and (c_start > start or c_end < end):
            dim.add_issue(
                "cache_time_coverage_partial",
                "blocked",
                f"本地缓存时间覆盖 [{c_start}, {c_end}] 未完整覆盖请求 [{start}, {end}]（拒绝静默缩窗）",
                details={"cache_start": c_start, "cache_end": c_end, "requested_start": start, "requested_end": end},
            )
            dim.add_gap(
                "date_coverage_gap",
                blocking=True,
                is_trailing_immature=False,
                message=f"缓存仅覆盖 [{c_start}, {c_end}]，未覆盖 [{start}, {end}]",
                details={"cache_start": c_start, "cache_end": c_end, "requested_start": start, "requested_end": end},
            )

    # Check in-memory prices & factors date span
    tables = ctx.get("active_tables") or {}
    signal_sessions = ctx.get("idea_signal_sessions")
    requested_sessions = None
    if signal_sessions is not None:
        requested_sessions = cal_idx[(cal_idx >= pd.Timestamp(start)) & (cal_idx <= pd.Timestamp(end))]
        prices = tables.get("prices")
        if not isinstance(prices, pd.DataFrame) or prices.empty:
            dim.add_issue("missing_prices", "blocked", "缺少非空的日频价格表")
    for tbl_name in ("prices", "factors"):
        frame = tables.get(tbl_name)
        if isinstance(frame, pd.DataFrame) and "date" in frame.columns and len(frame) > 0:
            dates, derr = _normalize_date_series(frame["date"])
            if derr or dates is None:
                dim.add_issue("invalid_table_dates", "blocked", f"{tbl_name}.date 格式无效：{derr}")
                continue
            t_min = dates.min().date().isoformat()
            t_max = dates.max().date().isoformat()
            dim.available_range[f"{tbl_name}_start"] = t_min
            dim.available_range[f"{tbl_name}_end"] = t_max
            span_start, span_end = start, end
            if tbl_name == "factors" and signal_sessions is not None:
                span_start = signal_sessions[0].date().isoformat() if len(signal_sessions) else None
                span_end = signal_sessions[-1].date().isoformat() if len(signal_sessions) else None
            elif requested_sessions is not None and len(requested_sessions):
                span_start = requested_sessions[0].date().isoformat()
                span_end = requested_sessions[-1].date().isoformat()
            if span_start and t_min > span_start:
                dim.add_issue(
                    "time_coverage_insufficient",
                    "blocked",
                    f"{tbl_name} 数据起始日 {t_min} 晚于所需日期 {span_start}（拒绝静默缩窗）",
                    details={"table": tbl_name, "table_start": t_min, "requested_start": span_start},
                )
            if span_end and t_max < span_end:
                # Note: for prices, trailing immature is handled separately when price_through < exit_date;
                # but if prices doesn't even cover observation end date, flag clearly.
                dim.add_issue(
                    "time_coverage_insufficient",
                    "blocked",
                    f"{tbl_name} 数据结束日 {t_max} 早于所需日期 {span_end}（拒绝静默缩窗）",
                    details={"table": tbl_name, "table_end": t_max, "requested_end": span_end},
                )

    # Check lookback_start if supplied in extra
    extra = ctx.get("extra") or {}
    lookback_start = parse_iso_date(extra.get("lookback_start"))
    if lookback_start and start and lookback_start > start:
        dim.add_issue(
            "invalid_lookback_start",
            "blocked",
            f"lookback_start ({lookback_start}) 晚于 start ({start})",
        )

    dim.summary.update(
        {
            "requested_start": start,
            "requested_end": end,
            "as_of": as_of,
            "calendar_loaded": ctx.get("calendar_index") is not None,
        }
    )
    return dim


# =============================================================================
# 6. Available Date / Point-in-Time Disclosure
# =============================================================================

def check_available_date(ctx: dict[str, Any]) -> DimensionResult:
    dim = DimensionResult("available_date")
    if ctx.get("halt_data_reads"):
        dim.status = "skipped"
        dim.summary = {"skipped_reason": "halted_by_stage_isolation"}
        return dim

    profile = ctx["profile"]
    extra = ctx.get("extra") or {}
    requires_pit = bool(extra.get("strict_pit", profile.get("requires_pit_available_date", False)))
    as_of = parse_iso_date(ctx.get("as_of")) or parse_iso_date(ctx.get("end"))
    tables = ctx.get("active_tables") or {}
    factors = tables.get("factors")

    # Check diagnosis factor freshness against as_of if factor_date supplied
    if ctx["canonical_operation"] == "diagnosis":
        factor_day = parse_iso_date(extra.get("factor_date") or ctx.get("end"))
        max_age = int(profile.get("max_factor_age_days", 7))
        if factor_day and as_of:
            age_days = (date.fromisoformat(as_of) - date.fromisoformat(factor_day)).days
            dim.summary["factor_age_days"] = age_days
            if age_days < 0:
                dim.add_issue(
                    "future_factor_date",
                    "blocked",
                    f"因子日期 {factor_day} 晚于诊断基准日 {as_of}",
                    details={"factor_date": factor_day, "as_of": as_of},
                )
            elif age_days > max_age:
                dim.add_issue(
                    "stale_factor_date",
                    "blocked",
                    f"因子截面日期 {factor_day} 距基准日 {as_of} 已超过 {max_age} 天（实际 {age_days} 天）",
                    details={"factor_date": factor_day, "as_of": as_of, "age_days": age_days, "max_age_days": max_age},
                )

    if not isinstance(factors, pd.DataFrame) or len(factors) == 0:
        if requires_pit and ctx.get("effective_required_factors"):
            dim.summary["available_date_checked"] = False
            dim.add_issue(
                "available_date_unverified",
                "unknown",
                "未加载因子明细表，无法离线核验可得日（available_date）",
            )
        else:
            dim.summary["available_date_checked"] = False
        return dim

    col = "available_date" if "available_date" in factors.columns else ("available_at" if "available_at" in factors.columns else None)
    if col is None:
        dim.summary = {"available_date_checked": False, "column_present": False, "requires_pit": requires_pit}
        if requires_pit:
            dim.add_issue(
                "missing_available_date_column",
                "blocked",
                "该操作要求点时可得日校验，但因子表缺少 available_date / available_at 列（拒绝静默降级为无可得日口径）",
                details={"required_column": "available_date"},
            )
        else:
            dim.add_issue(
                "available_date_not_provided",
                "unknown",
                "因子表未提供 available_date / available_at，无法离线确认点时可得性（仅历史观察口径）",
                details={"column_present": False},
            )
        return dim

    obs_dates, obs_err = _normalize_date_series(factors["date"])
    if obs_err or obs_dates is None:
        dim.add_issue("invalid_factor_dates", "blocked", f"factors.date 解析失败：{obs_err}")
        return dim

    if col == "available_date":
        avail_dates, avail_err = _normalize_date_series(factors[col], nullable=True)
        if avail_err or avail_dates is None:
            dim.add_issue("invalid_available_date", "blocked", f"available_date 格式无效：{avail_err}")
            return dim
    else:
        try:
            avail_ts = pd.to_datetime(factors[col], errors="raise")
            if isinstance(avail_ts.dtype, pd.DatetimeTZDtype):
                avail_dates = avail_ts.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None).dt.normalize()
            else:
                avail_dates = avail_ts.dt.normalize()
        except Exception as exc:
            dim.add_issue("invalid_available_at", "blocked", f"available_at 解析失败：{exc}")
            return dim

    signal_sessions = ctx.get("idea_signal_sessions")
    snapshot_factors = (ctx.get("extra") or {}).get("idea_snapshot_factors") or ()
    if signal_sessions is not None and snapshot_factors and {"factor", "value"} <= set(factors):
        numeric = pd.to_numeric(factors["value"], errors="coerce")
        visible = obs_dates.isin(signal_sessions) & avail_dates.le(obs_dates) & np.isfinite(numeric)
        visible_dates = obs_dates.loc[visible].groupby(factors.loc[visible, "factor"]).agg(set)
        for factor in snapshot_factors:
            missing = signal_sessions.difference(visible_dates.get(factor, set()))
            if len(missing):
                dim.add_issue(
                    "signal_factor_missing_sessions",
                    "blocked",
                    f"快照因子 {factor} 缺少 {len(missing)} 个计划信号日的可用记录",
                    details={"missing_count": len(missing), "first_missing": str(missing[0].date())},
                )
                dim.add_gap(
                    "missing_snapshot", blocking=True, is_trailing_immature=False,
                    message=f"快照因子 {factor} 缺少计划信号日记录",
                    details={"missing_count": len(missing)},
                )

    req_start = parse_iso_date(ctx.get("start"))
    req_end = parse_iso_date(ctx.get("end"))
    mask = pd.Series(True, index=factors.index)
    if req_start:
        mask &= obs_dates.ge(pd.Timestamp(req_start))
    if req_end:
        mask &= obs_dates.le(pd.Timestamp(req_end))

    scoped = factors.loc[mask].copy()
    scoped_obs = obs_dates.loc[mask]
    scoped_avail = avail_dates.loc[mask]

    unknown_mask = scoped_avail.isna()
    after_obs_mask = (~unknown_mask) & scoped_avail.gt(scoped_obs)
    after_as_of_mask = (
        (~unknown_mask) & scoped_avail.gt(pd.Timestamp(as_of))
        if as_of is not None
        else pd.Series(False, index=scoped.index)
    )
    visible_mask = (~unknown_mask) & (~after_obs_mask) & (~after_as_of_mask)

    n_total = int(len(scoped))
    n_unknown = int(unknown_mask.sum())
    n_after_obs = int(after_obs_mask.sum())
    n_after_as_of = int(after_as_of_mask.sum())
    n_visible = int(visible_mask.sum())

    # Check conflicting values at identical (date, stock_code, factor, available_date)
    conflict_count = 0
    if {"stock_code", "factor", "value"}.issubset(scoped.columns):
        vis_df = scoped.loc[visible_mask, ["stock_code", "factor", "value"]].copy()
        vis_df["_date"] = scoped_obs.loc[visible_mask]
        vis_df["_avail"] = scoped_avail.loc[visible_mask]
        dedup = vis_df.drop_duplicates(["_date", "stock_code", "factor", "_avail", "value"])
        conflict_count = int(dedup.duplicated(["_date", "stock_code", "factor", "_avail"]).sum())
        if conflict_count > 0:
            dim.add_issue(
                "conflicting_available_date_revision",
                "blocked",
                f"同一交易日与可得日存在 {conflict_count} 条相互冲突的因子修订值",
                details={"conflict_count": conflict_count},
            )

    if n_unknown > 0:
        sev = "blocked" if (requires_pit and n_visible == 0) or (requires_pit and extra.get("disallow_unknown_available_date", False)) else "warn"
        dim.add_issue(
            "unknown_available_date",
            sev,
            f"存在 {n_unknown}/{n_total} 条因子记录缺少可得日（available_date 为空，不可当作当日可见）",
            details={"unknown_rows": n_unknown, "total_rows": n_total, "visible_rows": n_visible},
        )
        dim.add_gap(
            "unknown_available_date",
            blocking=(sev == "blocked"),
            is_trailing_immature=False,
            message=f"{n_unknown} 条因子记录缺少可得日",
            details={"unknown_rows": n_unknown, "total_rows": n_total},
        )

    if n_after_obs > 0 or n_after_as_of > 0:
        # Determine whether any observation has NO earlier visible revision
        if n_visible == 0 and n_total > 0:
            sev = "blocked"
        elif requires_pit and extra.get("strict_no_future_rows", True) and n_after_as_of > 0:
            sev = "blocked"
        elif requires_pit and n_after_obs > 0:
            # Check if every key with future disclosure still has a visible revision
            if {"stock_code", "factor"}.issubset(scoped.columns):
                fut_keys = set(
                    zip(
                        scoped_obs.loc[after_obs_mask].astype(str),
                        scoped.loc[after_obs_mask, "stock_code"].astype(str),
                        scoped.loc[after_obs_mask, "factor"].astype(str),
                    )
                )
                vis_keys = set(
                    zip(
                        scoped_obs.loc[visible_mask].astype(str),
                        scoped.loc[visible_mask, "stock_code"].astype(str),
                        scoped.loc[visible_mask, "factor"].astype(str),
                    )
                )
                uncovered_fut = len(fut_keys - vis_keys)
            else:
                uncovered_fut = n_after_obs
            sev = "blocked" if uncovered_fut > 0 else "warn"
        else:
            sev = "warn"

        dim.add_issue(
            "future_disclosure_lookahead",
            sev,
            f"存在可得日晚于观察日或截止日的未来披露记录（晚于观察日 {n_after_obs} 条，晚于 as_of {n_after_as_of} 条）",
            details={
                "disclosed_after_observation": n_after_obs,
                "disclosed_after_as_of": n_after_as_of,
                "visible_rows": n_visible,
                "total_rows": n_total,
            },
            remediation="按点时可得日过滤或补齐历史时点已披露版本，严禁使用未来财报/修订值",
        )
        dim.add_gap(
            "future_disclosure",
            blocking=(sev == "blocked"),
            is_trailing_immature=False,
            message="存在可得日晚于观察日或截止日的记录",
            details={"disclosed_after_observation": n_after_obs, "disclosed_after_as_of": n_after_as_of},
        )

    if n_visible > 0:
        vis_obs = scoped_obs.loc[visible_mask]
        dim.available_range = {
            "visible_start": vis_obs.min().date().isoformat(),
            "visible_end": vis_obs.max().date().isoformat(),
            "visible_rows": n_visible,
            "total_rows": n_total,
        }
    dim.summary = {
        "available_date_checked": True,
        "column": col,
        "total_rows": n_total,
        "visible_rows": n_visible,
        "unknown_availability": n_unknown,
        "disclosed_after_observation": n_after_obs,
        "disclosed_after_as_of": n_after_as_of,
        "conflicting_revisions": conflict_count,
    }
    return dim


# =============================================================================
# 7. Historical Pool & Weights
# =============================================================================

def _resolve_catalog_entry(entries: Mapping[str, Any], requested: str, frequency: str | None) -> tuple[str | None, Mapping[str, Any] | None, str | None]:
    target = str(requested).strip().casefold()
    found = [
        name
        for name, spec in entries.items()
        if target in {str(x).strip().casefold() for x in [name, *(spec.get("aliases", []) if isinstance(spec, Mapping) else [])]}
    ]
    if len(found) != 1:
        return None, None, f"名称不存在或不唯一：{requested}"
    name = found[0]
    spec = entries[name]
    if frequency is not None:
        avail_freqs = spec.get("frequencies", ["daily", "weekly", "monthly"])
        if frequency not in avail_freqs:
            return None, None, f"{name} 不支持 {frequency} 频率持仓（可用：{avail_freqs}）"
    return name, spec, None


def check_historical_pool_weights(ctx: dict[str, Any]) -> DimensionResult:
    dim = DimensionResult("historical_pool_weights")
    if ctx.get("halt_data_reads"):
        dim.status = "skipped"
        dim.summary = {"skipped_reason": "halted_by_stage_isolation"}
        return dim

    op = ctx["canonical_operation"]
    tables = ctx.get("active_tables") or {}

    # Branch A: Portfolio Attribution holdings & benchmark weight snapshots
    if op == "portfolio-attribution":
        data_root = ctx.get("data_root_path")
        portfolio = ctx.get("portfolio")
        benchmark = ctx.get("benchmark")
        periods = ctx.get("attribution_periods") or []
        freq = ctx.get("resolved_frequency")

        if data_root is None:
            if portfolio or benchmark:
                dim.add_issue("missing_holdings_data_root", "blocked", "组合归因缺少持仓 data_root 目录")
            else:
                dim.summary = {"checked": False}
            return dim

        cat, cerr = read_json_strict(data_root / "catalog.json")
        if cerr or cat is None:
            dim.add_issue("invalid_holdings_catalog", "blocked", f"无法读取持仓 catalog.json：{cerr}")
            return dim
        if cat.get("schema_version") != 1:
            dim.add_issue("invalid_holdings_catalog", "blocked", "不支持的持仓 catalog schema_version")
            return dim
        ctx["attribution_catalog"] = cat

        p_name, p_spec, p_err = _resolve_catalog_entry(cat.get("portfolios", {}), str(portfolio or ""), freq)
        b_name, b_spec, b_err = _resolve_catalog_entry(cat.get("benchmarks", {}), str(benchmark or ""), freq)
        if p_err:
            dim.add_issue("portfolio_not_found", "blocked", f"组合解析失败：{p_err}", details={"portfolio": portfolio})
        if b_err:
            dim.add_issue("benchmark_not_found", "blocked", f"基准解析失败：{b_err}", details={"benchmark": benchmark})
        if p_err or b_err or p_spec is None or b_spec is None or not periods:
            dim.summary = {"portfolio": p_name, "benchmark": b_name, "periods_checked": 0}
            return dim

        ctx["resolved_portfolio"] = p_name
        ctx["resolved_benchmark"] = b_name

        low, high = periods[0][0], periods[-1][1]
        snap_path, s_perr = check_safe_local_path(data_root / cat["snapshots"], root=data_root, allow_missing=False)
        p_path, p_perr = check_safe_local_path(data_root / p_spec["path"], root=data_root, allow_missing=False)
        b_path, b_perr = check_safe_local_path(data_root / b_spec["path"], root=data_root, allow_missing=False)
        for label, perr in (("snapshots", s_perr), ("portfolio_weights", p_perr), ("benchmark_weights", b_perr)):
            if perr:
                dim.add_issue("missing_weight_file", "blocked", f"缺少持仓权重文件 {label}：{perr}")
        if s_perr or p_perr or b_perr or not snap_path or not p_path or not b_path:
            return dim

        snap_df, err1 = _load_table_from_path(snap_path, start=str(low.date()), end=str(high.date()))
        p_df, err2 = _load_table_from_path(p_path, start=str(low.date()), end=str(high.date()))
        b_df, err3 = _load_table_from_path(b_path, start=str(low.date()), end=str(high.date()))
        for label, lerr in (("snapshots", err1), ("portfolio", err2), ("benchmark", err3)):
            if lerr:
                dim.add_issue("unreadable_weight_file", "blocked", f"读取 {label} 权重失败：{lerr}")
        if err1 or err2 or err3 or snap_df is None or p_df is None or b_df is None:
            return dim

        for df in (snap_df, p_df, b_df):
            if "date" in df.columns:
                df["date"] = pd.to_datetime(df["date"])

        holdings_by_t0: dict[str, dict[str, pd.Series]] = {}
        valid_period_starts: list[str] = []
        invalid_snapshots: list[dict[str, Any]] = []

        for t0, t1 in periods:
            t0_str = str(t0.date())
            t1_str = str(t1.date())
            period_ok = True
            holdings_by_t0[t0_str] = {}
            for kind, name, hdf in (("portfolio", p_name, p_df), ("benchmark", b_name, b_df)):
                snap_rows = snap_df[(snap_df["kind"] == kind) & (snap_df["name"] == name) & (snap_df["date"] == t0)]
                if len(snap_rows) != 1 or not bool(snap_rows.iloc[0]["valid"]):
                    period_ok = False
                    invalid_snapshots.append(
                        {"kind": kind, "name": name, "period_start": t0_str, "period_end": t1_str, "reason": "missing_or_invalid_snapshot"}
                    )
                    dim.add_issue(
                        "missing_or_invalid_weight_snapshot",
                        "blocked",
                        f"{kind}（{name}）在期初 {t0_str} 缺少有效权重快照",
                        details={"kind": kind, "name": name, "period_start": t0_str, "period_end": t1_str},
                    )
                    dim.add_gap(
                        "missing_snapshot",
                        blocking=True,
                        is_trailing_immature=False,
                        message=f"{kind} 缺少 {t0_str} 权重快照",
                        details={"kind": kind, "name": name, "date": t0_str},
                    )
                    continue
                sub = hdf[hdf["date"] == t0]
                if sub.empty or sub["stock_code"].duplicated().any():
                    period_ok = False
                    invalid_snapshots.append(
                        {"kind": kind, "name": name, "period_start": t0_str, "period_end": t1_str, "reason": "empty_or_duplicate_weights"}
                    )
                    dim.add_issue(
                        "invalid_weight_rows",
                        "blocked",
                        f"{kind}（{name}）在期初 {t0_str} 权重为空或含重复股票代码",
                        details={"kind": kind, "name": name, "period_start": t0_str},
                    )
                    continue
                weights = sub.set_index("stock_code")["weight"].astype(float)
                expected_total = float(snap_rows.iloc[0]["total"])
                if not np.isfinite(weights.to_numpy()).all() or not (weights > 0).all() or not np.isclose(weights.sum(), expected_total, rtol=1e-10, atol=1e-12):
                    period_ok = False
                    invalid_snapshots.append(
                        {"kind": kind, "name": name, "period_start": t0_str, "period_end": t1_str, "reason": "weight_sum_or_value_invalid"}
                    )
                    dim.add_issue(
                        "invalid_weight_values",
                        "blocked",
                        f"{kind}（{name}）在期初 {t0_str} 权重值非法或合计与快照不符",
                        details={"kind": kind, "name": name, "period_start": t0_str, "weight_sum": float(weights.sum()), "snapshot_total": expected_total},
                    )
                    continue
                holdings_by_t0[t0_str][kind] = weights
            if period_ok:
                valid_period_starts.append(t0_str)

        ctx["attribution_holdings_by_t0"] = holdings_by_t0
        dim.summary = {
            "portfolio": p_name,
            "benchmark": b_name,
            "periods_checked": len(periods),
            "valid_snapshot_periods": len(valid_period_starts),
            "invalid_snapshots": invalid_snapshots,
        }
        dim.available_range = {"valid_period_starts": valid_period_starts}
        return dim

    # Branch B: Historical Universe / Pool checks (index snapshots, custom pool, all_a)
    pool = ctx.get("pool") or {}
    pool_type = str(pool.get("type", "")).lower() if isinstance(pool, Mapping) else ""
    cal_idx = ctx.get("calendar_index")
    req_start = parse_iso_date(ctx.get("start"))
    req_end = parse_iso_date(ctx.get("end"))

    # Custom pool code validation + cache scope compatibility
    if pool_type == "custom":
        raw_codes = pool.get("codes")
        if not isinstance(raw_codes, (list, tuple)) or not raw_codes:
            dim.add_issue("empty_custom_pool", "blocked", "自定义股票池 codes 不能为空")
        else:
            bad_codes = [c for c in raw_codes if not is_a_share_code(normalize_stock_code(c))]
            if bad_codes:
                dim.add_issue(
                    "invalid_pool_codes",
                    "blocked",
                    f"自定义股票池含非合法 A 股代码：{bad_codes[:5]}",
                    details={"invalid_codes": bad_codes[:20], "count": len(bad_codes)},
                )
            else:
                norm_pool = sorted({normalize_stock_code(c) for c in raw_codes})
                dim.summary["custom_pool_size"] = len(norm_pool)
                cache_reuse = ctx.get("cache_reuse")
                if isinstance(cache_reuse, Mapping) and cache_reuse.get("codes"):
                    cached_codes = {normalize_stock_code(c) for c in cache_reuse["codes"] if normalize_stock_code(c)}
                    missing_in_cache = sorted(set(norm_pool) - cached_codes)
                    if missing_in_cache:
                        dim.add_issue(
                            "pool_not_covered_by_cache",
                            "blocked",
                            f"本地代码过滤缓存缺少 {len(missing_in_cache)} 只请求池内股票（拒绝静默缩池）",
                            details={"missing_count": len(missing_in_cache), "sample": missing_in_cache[:10]},
                        )

    if pool_type == "all_a":
        cache_reuse = ctx.get("cache_reuse")
        if isinstance(cache_reuse, Mapping) and (
            cache_reuse.get("codes")
            or "denominator_fabrication_blocked" in (cache_reuse.get("rejection_codes") or ())
            or "full_cross_section_required" in (cache_reuse.get("rejection_codes") or ())
        ):
            dim.add_issue(
                "code_filtered_cache_for_all_a",
                "blocked",
                "all_a 全市场请求不能使用按固定代码过滤的因子缓存（禁止伪造分母或静默缩池）",
                details={"cached_code_count": len(cache_reuse.get("codes") or ())},
            )
    # Also honor Group C cache_reuse missing_code_count when custom/pool cache is incomplete
    cache_reuse = ctx.get("cache_reuse")
    if isinstance(cache_reuse, Mapping):
        c_miss_codes = cache_reuse.get("missing_code_count")
        if isinstance(c_miss_codes, int) and c_miss_codes > 0:
            dim.add_issue(
                "pool_not_covered_by_cache",
                "blocked",
                f"本地缓存缺少 {c_miss_codes} 只请求池内股票（拒绝静默缩池）",
                details={"missing_count": c_miss_codes},
            )
        if pool_type != "all_a" and any(
            r in (cache_reuse.get("rejection_codes") or ())
            for r in ("denominator_fabrication_blocked", "full_cross_section_required")
        ):
            dim.add_issue(
                "denominator_fabrication_blocked",
                "blocked",
                "全截面统计口径拒绝使用代码过滤子池缓存（禁止伪造分母）",
                details={"rejection_codes": list(cache_reuse.get("rejection_codes") or ())},
            )
    if pool_type == "all_a":
        # Require listed-history or prices.listed
        flat_ds = ctx.get("flat_datasets") or {}
        prices_df = tables.get("prices")
        has_listed = (
            bool(flat_ds.get("listed-history", {}).get("present"))
            or (isinstance(prices_df, pd.DataFrame) and "listed" in prices_df.columns)
        )
        if not has_listed and (ctx.get("project_path") is not None or isinstance(prices_df, pd.DataFrame)):
            dim.add_issue(
                "missing_listed_history",
                "blocked",
                "all_a 历史全市场池需要历史在市信息（listed-history 或 prices.listed），不能用当前名单替代",
            )

    # Check universe / universe_status tables (anti-lookahead snapshot check!)
    universe = tables.get("universe")
    universe_status = tables.get("universe_status")
    signal_sessions = ctx.get("idea_signal_sessions")
    snapshot_dates = pool.get("snapshot_dates") if isinstance(pool, Mapping) else None

    if isinstance(snapshot_dates, (list, tuple)) and snapshot_dates:
        parsed_snaps = sorted({parse_iso_date(d) for d in snapshot_dates if parse_iso_date(d)})
        if not parsed_snaps:
            dim.add_issue("invalid_snapshot_dates", "blocked", "历史成分快照日期格式无效")
        else:
            earliest_snap = parsed_snaps[0]
            dim.available_range["earliest_universe_snapshot"] = earliest_snap
            dim.available_range["latest_universe_snapshot"] = parsed_snaps[-1]
            if req_start and req_start < earliest_snap:
                dim.add_issue(
                    "missing_historical_universe_snapshot",
                    "blocked",
                    f"最早历史成分快照 {earliest_snap} 晚于请求起始日 {req_start}（禁止将未来成分快照向前回填）",
                    details={"earliest_snapshot": earliest_snap, "requested_start": req_start},
                    remediation=f"补充 {req_start} 及之前的历史成分快照，或由调用方显式将起始日调整至 {earliest_snap} 起",
                )
                dim.add_gap(
                    "missing_snapshot",
                    blocking=True,
                    is_trailing_immature=False,
                    message=f"区间 [{req_start}, {earliest_snap}) 缺少历史成分快照",
                    details={"requested_start": req_start, "earliest_snapshot": earliest_snap},
                )

    if isinstance(universe_status, pd.DataFrame) and "date" in universe_status.columns and "known" in universe_status.columns:
        u_dates, _ = _normalize_date_series(universe_status["date"])
        if u_dates is not None:
            mask = pd.Series(True, index=universe_status.index)
            if req_start:
                mask &= u_dates.ge(pd.Timestamp(req_start))
            if req_end:
                mask &= u_dates.le(pd.Timestamp(req_end))
            known = universe_status["known"].fillna(False)
            if signal_sessions is None:
                unknown_days = sorted(u_dates.loc[mask & ~known].dt.strftime("%Y-%m-%d").unique())
            else:
                unknown = signal_sessions.difference(u_dates.loc[known])
                unknown = unknown.union(signal_sessions.intersection(u_dates.loc[~known]))
                unknown_days = unknown.strftime("%Y-%m-%d").tolist()
            if unknown_days:
                dim.add_issue(
                    "unknown_historical_universe",
                    "blocked",
                    f"存在 {len(unknown_days)} 个交易日历史股票池覆盖未知（禁止向前回填未来成分）",
                    details={"unknown_dates_count": len(unknown_days), "first_unknown_date": unknown_days[0], "last_unknown_date": unknown_days[-1]},
                )
                dim.add_gap(
                    "missing_snapshot",
                    blocking=True,
                    is_trailing_immature=False,
                    message=f"{len(unknown_days)} 个交易日历史成分未知",
                    details={"unknown_dates": unknown_days[:20], "count": len(unknown_days)},
                )

    if isinstance(universe, pd.DataFrame) and "date" in universe.columns:
        u_dates, u_err = _normalize_date_series(universe["date"])
        if u_err or u_dates is None:
            dim.add_issue("invalid_universe_dates", "blocked", f"universe.date 格式无效：{u_err}")
        else:
            if "in_universe" in universe.columns and universe["in_universe"].isna().any():
                dim.add_issue(
                    "unknown_universe_membership",
                    "blocked",
                    "universe.in_universe 含未知空值（NaN），禁止隐式当作在池或不在池",
                )
            if cal_idx is not None and req_start and req_end:
                req_sessions = signal_sessions
                if req_sessions is None:
                    req_sessions = cal_idx[(cal_idx >= pd.Timestamp(req_start)) & (cal_idx <= pd.Timestamp(req_end))]
                present_sessions = set(u_dates.unique())
                missing_sessions = [str(d.date()) for d in req_sessions if d not in present_sessions]
                if missing_sessions:
                    dim.add_issue(
                        "universe_missing_sessions",
                        "blocked",
                        f"历史股票池缺少 {len(missing_sessions)} 个请求交易日的成分记录",
                        details={"missing_count": len(missing_sessions), "first_missing": missing_sessions[0], "last_missing": missing_sessions[-1]},
                    )
                    dim.add_gap(
                        "missing_snapshot",
                        blocking=True,
                        is_trailing_immature=False,
                        message=f"历史池缺失 {len(missing_sessions)} 个交易日",
                        details={"missing_sessions": missing_sessions[:20], "count": len(missing_sessions)},
                    )
            if len(u_dates):
                dim.available_range["universe_start"] = u_dates.min().date().isoformat()
                dim.available_range["universe_end"] = u_dates.max().date().isoformat()

    dim.summary.setdefault("pool_type", pool_type or "unspecified")
    return dim


# =============================================================================
# 8. Listing & Return Gaps (Distinguishing Real Gaps vs Trailing Immature)
# =============================================================================

def _attribution_gap_values(project, dataset, filename, value, start, end):
    info = inspect_flat_dataset(project, dataset)
    if not info.get("present"):
        return None
    frame, err = _load_table_from_path(
        Path(info["dir"]) / filename, columns=["date", "stock_code", value], start=start, end=end,
    )
    if err or frame is None or frame.empty:
        return None
    frame["date"] = pd.to_datetime(frame["date"])
    series = frame.set_index(["stock_code", "date"])[value]
    if series.index.has_duplicates:
        raise ValueError("Index contains duplicate entries, cannot reshape")
    return series


def _check_attribution_return_gaps(ctx: dict[str, Any], dim: DimensionResult) -> DimensionResult:
    periods = ctx.get("attribution_periods") or []
    cal_idx = ctx.get("calendar_index")
    holdings_by_t0 = ctx.get("attribution_holdings_by_t0") or {}
    flat_ds = ctx.get("flat_datasets") or {}
    project = ctx.get("project_path")
    data_root = ctx.get("data_root_path")
    methods = list(ctx.get("effective_methods", ()))

    if not periods or cal_idx is None or not holdings_by_t0:
        dim.summary = {"checked": False, "reason": "upstream_schedule_or_weights_unavailable"}
        return dim

    low, high = periods[0][0], periods[-1][1]
    low_s, high_s = str(low.date()), str(high.date())

    # Load daily returns from flat attribution-market or legacy catalog market
    market_df: pd.DataFrame | None = None
    mkt_info = flat_ds.get("attribution-market")
    if mkt_info and mkt_info.get("present"):
        years = range(low.year, high.year + 1)
        frames: list[pd.DataFrame] = []
        for yr in years:
            fname = f"{yr:04d}.parquet"
            if fname not in mkt_info["files"]:
                dim.add_issue(
                    "missing_market_year_file",
                    "blocked",
                    f"attribution-market 缺少 {fname}",
                    details={"file": fname},
                )
                return dim
            df_yr, lerr = _load_table_from_path(
                Path(mkt_info["dir"]) / fname,
                columns=["date", "stock_code", "return"],
                start=low_s,
                end=high_s,
            )
            if lerr or df_yr is None:
                dim.add_issue("unreadable_market_file", "blocked", f"读取 {fname} 失败：{lerr}")
                return dim
            if len(df_yr):
                frames.append(df_yr)
        market_df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["date", "stock_code", "return"])
    elif data_root is not None and ctx.get("attribution_catalog"):
        cat = ctx["attribution_catalog"]
        m_files = cat.get("market") or []
        frames = []
        for rel in m_files:
            safe_m, err = check_safe_local_path(data_root / rel, root=data_root, allow_missing=False)
            if err or safe_m is None:
                dim.add_issue("missing_market_file", "blocked", f"缺少行情文件 {rel}：{err}")
                return dim
            df_m, lerr = _load_table_from_path(safe_m, columns=["date", "stock_code", "return"], start=low_s, end=high_s)
            if lerr or df_m is None:
                dim.add_issue("unreadable_market_file", "blocked", f"读取 {rel} 失败：{lerr}")
                return dim
            if len(df_m):
                frames.append(df_m)
        market_df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["date", "stock_code", "return"])

    if market_df is None or market_df.empty:
        dim.add_issue("empty_market_panel", "blocked", "请求归因区间内日收益面板为空")
        return dim

    market_df["date"] = pd.to_datetime(market_df["date"])
    if market_df.duplicated(["date", "stock_code"]).any():
        dim.add_issue("duplicate_market_keys", "blocked", "日收益面板存在重复的 (date, stock_code) 键")
        return dim

    # Optionally load listed-history & adjusted-prices (read-only) to classify listing vs return gaps
    listed_values = None
    adj_values = None
    if project is not None:
        listed_values = _attribution_gap_values(
            project, "listed-history", "listed.parquet", "listed", low_s, high_s,
        )
        adj_values = _attribution_gap_values(
            project, "adjusted-prices", "prices.parquet", "adj_close", low_s, high_s,
        )

    # Check calendar sessions present in market
    req_cal = cal_idx[(cal_idx >= low) & (cal_idx <= high)]
    mkt_dates = set(market_df["date"].unique())
    missing_cal_days = [str(d.date()) for d in req_cal if d not in mkt_dates]
    if missing_cal_days:
        dim.add_issue(
            "missing_trading_day_in_market",
            "blocked",
            f"日收益面板缺少 {len(missing_cal_days)} 个交易日",
            details={"missing_dates": missing_cal_days[:20], "count": len(missing_cal_days)},
        )

    daily_returns = market_df.pivot(index="date", columns="stock_code", values="return").astype(float)
    arr = daily_returns.to_numpy(dtype=float)
    if np.isinf(arr).any() or np.nanmin(arr) < -1.0 if np.isfinite(arr).any() else False:
        dim.add_issue("invalid_return_value", "blocked", "日收益面板含无穷值或小于 -100% 的非法收益")

    period_results: list[dict[str, Any]] = []
    usable_periods: list[tuple[pd.Timestamp, pd.Timestamp]] = []
    blocked_subranges: list[dict[str, Any]] = []

    for t0, t1 in periods:
        t0_s, t1_s = str(t0.date()), str(t1.date())
        expected_days = cal_idx[(cal_idx > t0) & (cal_idx <= t1)]
        first_td = str(expected_days[0].date()) if len(expected_days) else t0_s
        h_map = holdings_by_t0.get(t0_s) or {}
        wp = h_map.get("portfolio")
        wb = h_map.get("benchmark")
        if wp is None or wb is None:
            period_results.append({"period_start": t0_s, "period_end": t1_s, "status": "blocked", "reason": "missing_weights"})
            blocked_subranges.append(
                {"start": first_td, "end": t1_s, "period_start": t0_s, "period_end": t1_s, "reason_code": "missing_or_invalid_weight_snapshot", "affected_stocks": []}
            )
            continue

        held = sorted(wp.index.union(wb.index))
        sub_ret = daily_returns.reindex(index=expected_days, columns=held)
        # Strict skipna=False propagation check
        missing_stocks: list[str] = []
        stock_gap_details: dict[str, dict[str, Any]] = {}

        missing = ~np.isfinite(sub_ret.to_numpy(dtype=float))
        for position in np.flatnonzero(missing.any(axis=0)):
            code = held[position]
            na_mask = missing[:, position]
            missing_stocks.append(code)
            missing_days = expected_days[na_mask]
            first_missing, last_missing = str(missing_days[0].date()), str(missing_days[-1].date())
            listed_zero = 0
            listed_one = 0
            listed_unknown = 0
            if listed_values is not None and code in listed_values.index.levels[0]:
                missing_keys = pd.MultiIndex.from_product([[code], missing_days])
                miss_l = listed_values.reindex(missing_keys)
                listed_zero = int((miss_l == 0).sum())
                listed_one = int((miss_l == 1).sum())
                listed_unknown = int(miss_l.isna().sum())
            adj_missing = None
            if adj_values is not None and code in adj_values.index.levels[0]:
                missing_keys = pd.MultiIndex.from_product([[code], missing_days])
                adj_missing = int(adj_values.reindex(missing_keys).isna().sum())

            if listed_zero > 0 and listed_one == 0:
                gap_type = "delisted_while_held"
            elif listed_unknown > 0 and listed_one == 0:
                gap_type = "unknown_listing"
            else:
                gap_type = "return_gap_propagated"

            detail = {
                "stock_code": code,
                "in_portfolio": code in wp.index,
                "in_benchmark": code in wb.index,
                "portfolio_weight": float(wp[code]) if code in wp.index else 0.0,
                "benchmark_weight": float(wb[code]) if code in wb.index else 0.0,
                "expected_days": int(len(expected_days)),
                "present_return_days": len(expected_days) - len(missing_days),
                "missing_return_days": len(missing_days),
                "first_missing_date": first_missing,
                "last_missing_date": last_missing,
                "listed_zero_days": listed_zero,
                "listed_one_days": listed_one,
                "listed_unknown_days": listed_unknown,
                "adj_close_missing_days": adj_missing,
                "classification": gap_type,
            }
            stock_gap_details[code] = detail
            dim.add_gap(
                gap_type,
                blocking=True,
                is_trailing_immature=False,
                message=f"持仓/基准股票在区间 {t0_s}->{t1_s} 缺失 {len(missing_days)} 个交易日收益（不填零、不推断公司行动）",
                details={**detail, "period_start": t0_s, "period_end": t1_s},
            )

        if missing_stocks:
            dim.add_issue(
                "return_gap_propagated",
                "blocked",
                f"组合或基准持仓股票在区间 {t0_s}->{t1_s} 存在日收益缺失传播（涉及 {len(missing_stocks)} 只股票），拒绝填零或静默截断区间",
                details={
                    "period_start": t0_s,
                    "period_end": t1_s,
                    "affected_count": len(missing_stocks),
                    "missing_count": len(missing_stocks),
                    "stocks": missing_stocks,
                    "stock_gaps": stock_gap_details,
                },
                remediation="显式缩小至无缺口完整子区间（见 available_range.usable_subranges），或待上游核实补齐缺失收益/公司行动后再跑全区间",
            )
            period_results.append(
                {"period_start": t0_s, "period_end": t1_s, "status": "blocked", "missing_stocks": missing_stocks}
            )
            blocked_subranges.append(
                {
                    "start": first_td,
                    "end": t1_s,
                    "period_start": t0_s,
                    "period_end": t1_s,
                    "reason_code": "return_gap_propagated",
                    "affected_count": len(missing_stocks),
                    "affected_stocks": missing_stocks,
                }
            )
        else:
            usable_periods.append((t0, t1))
            period_results.append({"period_start": t0_s, "period_end": t1_s, "status": "usable", "missing_stocks": []})

    # Group contiguous usable periods into usable_subranges
    usable_subranges: list[dict[str, Any]] = []
    if usable_periods:
        run_start_idx = 0
        # Map period index for contiguity
        p_index = {p: i for i, p in enumerate(periods)}
        groups: list[list[tuple[pd.Timestamp, pd.Timestamp]]] = [[usable_periods[0]]]
        for item in usable_periods[1:]:
            if p_index[item] == p_index[groups[-1][-1]] + 1:
                groups[-1].append(item)
            else:
                groups.append([item])
        for grp in groups:
            g_t0, g_t1 = grp[0][0], grp[-1][1]
            days_in = cal_idx[(cal_idx > g_t0) & (cal_idx <= g_t1)]
            first_trading = str(days_in[0].date()) if len(days_in) else str(g_t0.date())
            usable_subranges.append(
                {
                    "start": first_trading,
                    "end": str(g_t1.date()),
                    "period_start_snapshot": str(g_t0.date()),
                    "period_end": str(g_t1.date()),
                    "period_count": len(grp),
                }
            )

    # Per-method structured availability (explicit executable vs blocked per method, never auto-shrinking!)
    by_method: dict[str, dict[str, Any]] = {}
    executable_methods: list[str] = []
    blocked_methods: list[str] = []
    for m in methods:
        ds_needed = "industry-classification" if m == "brinson" else "barra-exposures"
        ds_ok = True
        if project is not None and flat_ds:
            ds_ok = bool(flat_ds.get(ds_needed, {}).get("present")) and bool(flat_ds.get("attribution-market", {}).get("present"))
        if not ds_ok:
            blocked_methods.append(m)
            by_method[m] = {
                "status": "blocked",
                "executable": False,
                "reason_code": "missing_dataset",
                "missing_dataset": ds_needed,
                "usable_start": None,
                "usable_end": None,
                "usable_periods": 0,
                "blocked_periods": len(periods),
            }
        elif blocked_subranges:
            blocked_methods.append(m)
            by_method[m] = {
                "status": "blocked",
                "executable": False,
                "reason_code": "return_gap_propagated",
                "usable_start": usable_subranges[0]["start"] if usable_subranges else None,
                "usable_end": usable_subranges[-1]["end"] if usable_subranges else None,
                "usable_periods": len(usable_periods),
                "blocked_periods": len(blocked_subranges),
                "usable_subranges": usable_subranges,
                "blocked_subranges": blocked_subranges,
            }
        else:
            executable_methods.append(m)
            by_method[m] = {
                "status": "ready",
                "executable": True,
                "usable_start": usable_subranges[0]["start"] if usable_subranges else None,
                "usable_end": usable_subranges[-1]["end"] if usable_subranges else None,
                "usable_periods": len(usable_periods),
                "blocked_periods": 0,
                "usable_subranges": usable_subranges,
            }

    dim.available_range = {
        "overall_usable_start": usable_subranges[0]["start"] if usable_subranges else None,
        "overall_usable_end": usable_subranges[-1]["end"] if usable_subranges else None,
        "usable_subranges": usable_subranges,
        "blocked_subranges": blocked_subranges,
        "by_method": by_method,
        "executable_methods": executable_methods,
        "blocked_methods": blocked_methods,
        "complete_periods": len(usable_periods),
        "blocked_periods": len(blocked_subranges),
        "trailing_immature_periods": 0,
    }
    dim.summary = {
        "checked": True,
        "mode": "attribution_daily_return_propagation",
        "total_periods": len(periods),
        "complete_periods": len(usable_periods),
        "blocked_periods": len(blocked_subranges),
        "periods": period_results,
    }
    return dim


def _rankic_period_pairs(
    calendar_dates: Sequence[str],
    start: str,
    end: str,
    frequency: str,
    calendar_through: str,
) -> list[tuple[str, str | None]]:
    dates = sorted(d for d in calendar_dates if d <= calendar_through)
    if not dates or dates[0] > end:
        return []
    if frequency == "daily":
        return [
            (day, dates[i + 1] if i + 1 < len(dates) else None)
            for i, day in enumerate(dates)
            if start <= day <= end
        ]
    freq_code = _RANKIC_FREQUENCIES[frequency]
    groups: dict[pd.Period, str] = {}
    for day in dates:
        p = pd.Period(day, freq=freq_code)
        if p.end_time.date().isoformat() <= calendar_through:
            groups[p] = day
    return [
        (day, groups.get(period + 1))
        for period, day in sorted(groups.items())
        if start <= day <= end
    ]


def _check_idea_holding_paths(ctx, dim, prices, price_dates, calendar, mature_pairs):
    """Use the daily axis between entry and exit for each mature signal."""
    if not len(calendar):
        return
    off_calendar = pd.DatetimeIndex(price_dates.unique()).difference(calendar)
    if len(off_calendar):
        dim.add_issue(
            "price_sessions_missing_in_calendar", "blocked",
            f"日频价格含 {len(off_calendar)} 个交易日历未覆盖的交易日",
            details={"missing_count": len(off_calendar), "first_missing": str(off_calendar[0].date())},
        )
        dim.add_gap(
            "date_coverage_gap", blocking=True, is_trailing_immature=False,
            message="日频价格与交易日历不一致",
            details={"missing_count": len(off_calendar)},
        )

    if not mature_pairs or "adj_close" not in prices:
        return
    values = pd.to_numeric(prices["adj_close"], errors="coerce")
    listed = prices["listed"].astype("boolean") if "listed" in prices else pd.Series(True, index=prices.index)
    valid = listed.fillna(False) & values.gt(0) & np.isfinite(values)
    valid_sessions = pd.DatetimeIndex(price_dates.loc[valid].unique())
    universe = (ctx.get("active_tables") or {}).get("universe")
    check_members = (
        ctx["frequency"] == "monthly" and isinstance(universe, pd.DataFrame)
        and {"date", "stock_code"} <= set(universe) and "stock_code" in prices
    )
    if check_members:
        members = universe
        if "in_universe" in members:
            members = members.loc[members["in_universe"].fillna(False)]
        member_days = members.groupby(pd.to_datetime(members["date"]))["stock_code"]
        by_day = {day: codes.unique() for day, codes in member_days}
        all_keys = pd.MultiIndex.from_arrays([price_dates, prices["stock_code"]])
        keys = all_keys.unique()
        invalid_keys = all_keys[listed.fillna(False) & ~valid].unique()

    # Multiple horizons share the same entry and are nested. For coverage,
    # the longest mature window includes every shorter mature window.
    windows = {}
    for pair in mature_pairs:
        day = pd.Timestamp(pair["observation_date"])
        exit_day = pd.Timestamp(pair["exit_date"])
        windows[day] = max(exit_day, windows.get(day, exit_day))
    entry_delay = int((ctx.get("extra") or {}).get("entry_delay", 0))
    missing_days = set()
    missing_member_cells = 0
    for signal, exit_day in windows.items():
        entry_pos = calendar.get_loc(signal) + entry_delay
        path = calendar[entry_pos:calendar.get_loc(exit_day) + 1]
        missing_days.update(path.difference(valid_sessions))
        codes = by_day.get(signal) if check_members else None
        if codes is not None:
            expected = pd.MultiIndex.from_product([path, codes])
            missing = (keys.get_indexer(expected) == -1) | (invalid_keys.get_indexer(expected) != -1)
            missing_member_cells += int(missing.sum())

    if missing_days or missing_member_cells:
        details = {
            "holding_path": True,
            "missing_sessions": len(missing_days),
            "missing_member_prices": missing_member_cells,
        }
        if missing_days:
            details["first_missing_session"] = str(min(missing_days).date())
        dim.add_issue(
            "idea_holding_price_gap", "blocked",
            "成熟持有期的日频价格路径有缺口",
            details=details,
        )
        dim.add_gap(
            "missing_price", blocking=True, is_trailing_immature=False,
            message="成熟持有期的日频价格路径有缺口",
            details=details,
        )


def check_listing_return_gaps(ctx: dict[str, Any]) -> DimensionResult:
    dim = DimensionResult("listing_return_gaps")
    if ctx.get("halt_data_reads"):
        dim.status = "skipped"
        dim.summary = {"skipped_reason": "halted_by_stage_isolation"}
        return dim

    if ctx["canonical_operation"] == "portfolio-attribution":
        return _check_attribution_return_gaps(ctx, dim)

    tables = ctx.get("active_tables") or {}
    prices = tables.get("prices")
    cal_idx = ctx.get("calendar_index")
    req_start = parse_iso_date(ctx.get("start"))
    req_end = parse_iso_date(ctx.get("end"))
    as_of = parse_iso_date(ctx.get("as_of"))
    extra = ctx.get("extra") or {}
    horizons = ctx.get("horizons")
    raw_freq = ctx.get("frequency")
    signal_sessions = ctx.get("idea_signal_sessions")
    entry_delay = int(extra.get("entry_delay", 0))

    # Determine price_through & calendar_through
    price_through = parse_iso_date(extra.get("price_through"))
    if price_through is None and isinstance(prices, pd.DataFrame) and "date" in prices.columns and len(prices):
        p_dates, _ = _normalize_date_series(prices["date"])
        if p_dates is not None and len(p_dates):
            price_through = p_dates.max().date().isoformat()
    if price_through is None and as_of is not None:
        price_through = as_of

    cal_dates: list[str] = []
    if cal_idx is not None and len(cal_idx):
        cal_dates = [d.date().isoformat() for d in cal_idx]
    elif isinstance(prices, pd.DataFrame) and "date" in prices.columns and len(prices):
        p_dates, _ = _normalize_date_series(prices["date"])
        if p_dates is not None:
            cal_dates = sorted(p_dates.dt.strftime("%Y-%m-%d").unique())

    if signal_sessions is not None and as_of:
        cal_dates = [d for d in cal_dates if d <= as_of]
        # Idea's engine matures windows against the visible trading calendar.
        # Missing prices for already elapsed sessions are gaps, including at the end.
        price_through = cal_dates[-1] if cal_dates else price_through

    calendar_through = parse_iso_date(extra.get("calendar_through")) or (cal_dates[-1] if cal_dates else price_through)

    mature_pairs: list[dict[str, Any]] = []
    immature_pairs: list[dict[str, Any]] = []

    # 1. Evaluate trailing immature vs mature forward windows
    if cal_dates and req_start and req_end and price_through:
        if horizons:
            horizon_list = [int(h) for h in horizons]
            date_to_pos = {d: i for i, d in enumerate(cal_dates)}
            obs_days = (
                signal_sessions.strftime("%Y-%m-%d").tolist() if signal_sessions is not None
                else [d for d in cal_dates if req_start <= d <= req_end]
            )
            for obs in obs_days:
                pos = date_to_pos[obs]
                for h in horizon_list:
                    exit_pos = pos + entry_delay + h
                    exit_day = cal_dates[exit_pos] if exit_pos < len(cal_dates) else None
                    cutoff = min(price_through, as_of) if as_of else price_through
                    if exit_day is None or exit_day > cutoff:
                        immature_pairs.append(
                            {
                                "observation_date": obs,
                                "horizon": h,
                                "exit_date": exit_day,
                                "price_through": cutoff,
                                "reason": "exit_beyond_available_horizon",
                            }
                        )
                    else:
                        mature_pairs.append({"observation_date": obs, "horizon": h, "exit_date": exit_day})
        elif raw_freq and str(raw_freq).lower() in _RANKIC_FREQUENCIES:
            freq_key = str(raw_freq).lower()
            cal_cap = calendar_through or cal_dates[-1]
            pairs = _rankic_period_pairs(cal_dates, req_start, req_end, freq_key, cal_cap)
            cutoff = min(price_through, as_of) if as_of else price_through
            for obs, exit_day in pairs:
                if exit_day is None or exit_day > cutoff:
                    immature_pairs.append(
                        {
                            "observation_date": obs,
                            "exit_date": exit_day,
                            "price_through": cutoff,
                            "reason": "exit_not_available",
                        }
                    )
                else:
                    mature_pairs.append({"observation_date": obs, "exit_date": exit_day})

        if immature_pairs:
            if not mature_pairs:
                dim.add_issue(
                    "no_mature_periods",
                    "blocked",
                    f"全部 {len(immature_pairs)} 个尾部观察窗口均未到期成熟（截至 {price_through} 无成熟退出日）",
                    details={"immature_count": len(immature_pairs), "immature_samples": immature_pairs[:10], "is_trailing_immature": True},
                    remediation="延长价格/日历截止日或调整持有期/观察区间",
                )
                dim.add_gap(
                    "trailing_immature",
                    blocking=True,
                    is_trailing_immature=True,
                    message="全部观察窗口均为尾部未成熟，无成熟期可计算",
                    details={"immature_count": len(immature_pairs), "samples": immature_pairs[:10]},
                )
            else:
                dim.add_issue(
                    "trailing_immature",
                    "warn",
                    f"尾部 {len(immature_pairs)} 个观察窗口退出日超出当前截止日 {price_through}，属正常尾部未成熟而非数据缺口（已有 {len(mature_pairs)} 个成熟窗口）",
                    details={
                        "mature_count": len(mature_pairs),
                        "immature_count": len(immature_pairs),
                        "immature_samples": immature_pairs[:10],
                        "is_trailing_immature": True,
                    },
                )
                for item in immature_pairs[:20]:
                    dim.add_gap(
                        "trailing_immature",
                        blocking=False,
                        is_trailing_immature=True,
                        message=f"观察日 {item['observation_date']} 的退出日未成熟（price_through={item['price_through']}）",
                        details=item,
                    )

    # 2. Detect REAL interior listing / price / return gaps (never conflated with trailing immature!)
    interior_price_gaps: list[dict[str, Any]] = []
    unknown_listing_count = 0
    if isinstance(prices, pd.DataFrame) and len(prices) > 0 and "date" in prices.columns:
        p_dates, p_err = _normalize_date_series(prices["date"])
        if p_err or p_dates is None:
            dim.add_issue("invalid_price_dates", "blocked", f"prices.date 格式无效：{p_err}")
            return dim

        if signal_sessions is not None:
            visible = p_dates.le(pd.Timestamp(as_of)) if as_of else pd.Series(True, index=prices.index)
            _check_idea_holding_paths(
                ctx, dim, prices.loc[visible], p_dates.loc[visible], pd.DatetimeIndex(cal_dates), mature_pairs,
            )

        # Inspect only mature/requested span (<= price_through)
        mask = pd.Series(True, index=prices.index)
        if req_start:
            mask &= p_dates.ge(pd.Timestamp(req_start))
        upper_cap = price_through or req_end
        if upper_cap:
            mask &= p_dates.le(pd.Timestamp(upper_cap))

        scoped = prices.loc[mask].copy()
        scoped["_iso_date"] = p_dates.loc[mask].dt.strftime("%Y-%m-%d")

        # Check unknown listing flags
        if "listed" in scoped.columns:
            unknown_listing_count = int(scoped["listed"].isna().sum())
            if unknown_listing_count > 0:
                sev = "blocked" if bool(extra.get("strict_listing", False)) else "warn"
                dim.add_issue(
                    "unknown_listing",
                    sev,
                    f"存在 {unknown_listing_count} 条在市标志（listed）未知记录",
                    details={"unknown_listing_rows": unknown_listing_count},
                )
                dim.add_gap(
                    "unknown_listing",
                    blocking=(sev == "blocked"),
                    is_trailing_immature=False,
                    message=f"{unknown_listing_count} 条在市标志缺失",
                    details={"unknown_listing_rows": unknown_listing_count},
                )

        # Check missing/non-positive adj_close or NaN return on listed=1 rows (real interior gaps!)
        listed_one_mask = (
            scoped["listed"].fillna(False).astype(bool)
            if "listed" in scoped.columns
            else pd.Series(True, index=scoped.index)
        )
        if "adj_close" in scoped.columns:
            vals = pd.to_numeric(scoped["adj_close"], errors="coerce")
            bad_price = listed_one_mask & (vals.isna() | (vals <= 0) | (~np.isfinite(vals.to_numpy(dtype=float, na_value=np.nan))))
            if bad_price.any():
                bad_rows = scoped.loc[bad_price]
                for code, grp in bad_rows.groupby("stock_code", sort=True) if "stock_code" in bad_rows.columns else [("UNKNOWN", bad_rows)]:
                    dates_bad = sorted(grp["_iso_date"].unique())
                    entry = {
                        "stock_code": str(code),
                        "missing_days": len(dates_bad),
                        "first_gap_date": dates_bad[0],
                        "last_gap_date": dates_bad[-1],
                    }
                    interior_price_gaps.append(entry)
                    dim.add_gap(
                        "missing_price",
                        blocking=True,
                        is_trailing_immature=False,
                        message=f"在市股票在内部交易日存在 {len(dates_bad)} 条复权价缺失或非正值（非尾部未成熟）",
                        details=entry,
                    )
                dim.add_issue(
                    "interior_price_gap",
                    "blocked",
                    f"在市股票在成熟区间内存在 {int(bad_price.sum())} 条复权收盘价缺失/非正值（涉及 {len(interior_price_gaps)} 只股票，拒绝填零）",
                    details={"affected_stocks": interior_price_gaps[:20], "total_bad_rows": int(bad_price.sum())},
                )

        if "return" in scoped.columns:
            rvals = pd.to_numeric(scoped["return"], errors="coerce")
            bad_ret = listed_one_mask & (rvals.isna() | (~np.isfinite(rvals.to_numpy(dtype=float, na_value=np.nan))) | (rvals < -1.0))
            if bad_ret.any():
                bad_rows = scoped.loc[bad_ret]
                ret_gaps: list[dict[str, Any]] = []
                for code, grp in bad_rows.groupby("stock_code", sort=True) if "stock_code" in bad_rows.columns else [("UNKNOWN", bad_rows)]:
                    dates_bad = sorted(grp["_iso_date"].unique())
                    entry = {
                        "stock_code": str(code),
                        "missing_days": len(dates_bad),
                        "first_gap_date": dates_bad[0],
                        "last_gap_date": dates_bad[-1],
                    }
                    ret_gaps.append(entry)
                    dim.add_gap(
                        "missing_return",
                        blocking=True,
                        is_trailing_immature=False,
                        message=f"在市股票在成熟区间内缺失 {len(dates_bad)} 条日收益（非尾部未成熟）",
                        details=entry,
                    )
                dim.add_issue(
                    "interior_return_gap",
                    "blocked",
                    f"在市股票在成熟区间内存在 {int(bad_ret.sum())} 条日收益缺失/异常（拒绝填零）",
                    details={"affected_stocks": ret_gaps[:20], "total_bad_rows": int(bad_ret.sum())},
                )

    mature_obs_dates = sorted({m["observation_date"] for m in mature_pairs})
    dim.available_range = {
        "mature_start": mature_obs_dates[0] if mature_obs_dates else None,
        "mature_end": mature_obs_dates[-1] if mature_obs_dates else None,
        "mature_periods": len(mature_pairs),
        "trailing_immature_periods": len(immature_pairs),
        "price_through": price_through,
    }
    dim.summary = {
        "checked": True,
        "mode": "forward_horizon_and_interior_gaps",
        "mature_periods": len(mature_pairs),
        "trailing_immature_periods": len(immature_pairs),
        "interior_price_gap_stocks": len(interior_price_gaps),
        "unknown_listing_rows": unknown_listing_count,
    }
    return dim
