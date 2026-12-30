"""Unified logical data contracts, code/date normalization, and metadata models."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
import re
from typing import Any

import pandas as pd


class DataContractError(ValueError):
    """Raised when input data, versions, or schemas violate the Factor Lab contract."""


FACTOR_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}")
VERSION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

BARRA_STYLE_COLUMNS: tuple[str, ...] = (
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

INDEX_ALIASES: dict[str, tuple[str, str]] = {
    "CSI300": ("000300.SH", "沪深300"),
    "HS300": ("000300.SH", "沪深300"),
    "000300.SH": ("000300.SH", "沪深300"),
    "沪深300": ("000300.SH", "沪深300"),
    "CSI500": ("000905.SH", "中证500"),
    "ZZ500": ("000905.SH", "中证500"),
    "000905.SH": ("000905.SH", "中证500"),
    "中证500": ("000905.SH", "中证500"),
    "CSI1000": ("000852.SH", "中证1000"),
    "ZZ1000": ("000852.SH", "中证1000"),
    "000852.SH": ("000852.SH", "中证1000"),
    "中证1000": ("000852.SH", "中证1000"),
}

CANONICAL_INDEX_UNIVERSE_NAMES: dict[str, str] = {
    "000300.SH": "CSI300",
    "000905.SH": "CSI500",
    "000852.SH": "CSI1000",
}


def iso_date(value: Any) -> str:
    """Validate and return a strict ISO calendar date string YYYY-MM-DD."""
    if not isinstance(value, str) or not ISO_DATE_RE.fullmatch(value):
        raise DataContractError(f"Date must be YYYY-MM-DD, got {value!r}")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise DataContractError(f"Invalid calendar date: {value!r}") from exc


def canonical_date(value: Any) -> str:
    """Convert date / midnight-naive datetime / Timestamp / ISO string to YYYY-MM-DD."""
    if isinstance(value, pd.Timestamp):
        if pd.isna(value):
            raise DataContractError("Date value cannot be NaT/null")
        value = value.to_pydatetime()
    if isinstance(value, datetime):
        if value.tzinfo is not None or any((value.hour, value.minute, value.second, value.microsecond)):
            raise DataContractError(f"Canonical dates must be timezone-free midnight dates, got {value!r}")
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return iso_date(value)


def normalize_code(value: Any) -> str:
    """Normalize A-share stock code to exchange-suffixed format (e.g. 000001.SZ)."""
    if not isinstance(value, str):
        raise DataContractError("Stock codes must be strings preserving leading zeros")
    text = value.strip().upper()
    if re.fullmatch(r"(SH|SZ|BJ)\d{6}", text):
        text = text[2:] + "." + text[:2]
    if re.fullmatch(r"\d{6}", text):
        exchange = "SH" if text.startswith(("6", "9")) else "BJ" if text.startswith(("4", "8")) else "SZ"
        if text.startswith("92"):
            exchange = "BJ"
        text = f"{text}.{exchange}"
    if not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", text):
        raise DataContractError(f"Invalid stock code: {value!r}")
    return text


def is_a_share(code: str) -> bool:
    """Check whether a normalized suffixed code belongs to China A-share ranges."""
    return (
        (code.endswith(".SH") and code.startswith("6"))
        or (code.endswith(".SZ") and code.startswith(("00", "30")))
        or (code.endswith(".BJ") and code.startswith(("43", "83", "87", "88", "92")))
    )


def validate_factor_id(value: Any) -> str:
    if not isinstance(value, str) or not FACTOR_ID_RE.fullmatch(value):
        raise DataContractError(f"Invalid factor ID: {value!r}")
    return value


def validate_version_id(value: Any, label: str = "version") -> str:
    if not isinstance(value, str) or not VERSION_ID_RE.fullmatch(value):
        raise DataContractError(f"Invalid {label}: {value!r}")
    return value


def validate_sha256(value: Any, label: str = "sha256") -> str:
    if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
        raise DataContractError(f"Invalid {label}: {value!r}")
    return value


def normalize_index_code(name_or_code: str) -> tuple[str, str]:
    """Resolve index alias (e.g. 'CSI300', '沪深300', '000300.SH') to (index_code, display_name)."""
    if not isinstance(name_or_code, str) or not name_or_code.strip():
        raise DataContractError("Index identifier must be a non-empty string")
    raw = name_or_code.strip()
    hit = INDEX_ALIASES.get(raw) or INDEX_ALIASES.get(raw.upper())
    if hit is None:
        raise DataContractError(
            f"Unsupported index universe {name_or_code!r}; expected CSI300/CSI500/CSI1000 or Wind index code"
        )
    return hit


@dataclass(frozen=True)
class SnapshotMeta:
    """Point-in-time snapshot metadata matching factor_lab_engine.contracts.SnapshotMeta."""

    as_of_date: str | None = None
    snapshot_version: str | None = None
    calendar_through: str | None = None
    price_through: str | None = None
    data_origin: str = "unspecified"
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of_date": self.as_of_date,
            "snapshot_version": self.snapshot_version,
            "calendar_through": self.calendar_through,
            "price_through": self.price_through,
            "data_origin": self.data_origin,
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class DatasetProvenance:
    """Credential-free provenance record for a verified local dataset or MCP export."""

    dataset: str
    version: str
    origin: str
    coverage_start: str | None = None
    coverage_end: str | None = None
    manifest_sha256: str | None = None
    file_sha256: str | None = None
    job_id: str | None = None
    known_gaps: tuple[str, ...] = ()
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "dataset": self.dataset,
            "version": self.version,
            "origin": self.origin,
            "coverage_start": self.coverage_start,
            "coverage_end": self.coverage_end,
            "manifest_sha256": self.manifest_sha256,
            "file_sha256": self.file_sha256,
            "job_id": self.job_id,
            "known_gaps": list(self.known_gaps),
        }
        if self.extra:
            payload["extra"] = dict(self.extra)
        return payload
