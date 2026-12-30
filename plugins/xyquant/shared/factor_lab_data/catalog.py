"""Real MCP authorized factor catalog parser and authorization validator."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .contracts import DataContractError, iso_date, validate_factor_id, validate_version_id


@dataclass(frozen=True)
class FactorCatalogEntry:
    """Authorized metadata for one factor returned by query_factor_catalog."""

    factor_id: str
    name: str = ""
    category: str = ""
    description: str = ""
    authorized_start: str | None = None
    authorized_end: str | None = None
    frequency: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def covers_window(self, start: str, end: str) -> bool:
        start_d, end_d = iso_date(start), iso_date(end)
        if start_d > end_d:
            raise DataContractError("Requested start date cannot exceed end date")
        if self.authorized_start is not None and start_d < self.authorized_start:
            return False
        if self.authorized_end is not None and end_d > self.authorized_end:
            return False
        return True

    def clamp_window(self, start: str, end: str) -> tuple[str, str]:
        start_d, end_d = iso_date(start), iso_date(end)
        eff_start = max(start_d, self.authorized_start) if self.authorized_start else start_d
        eff_end = min(end_d, self.authorized_end) if self.authorized_end else end_d
        if eff_start > eff_end:
            raise DataContractError(
                f"Factor {self.factor_id} authorized range "
                f"[{self.authorized_start}, {self.authorized_end}] does not overlap [{start_d}, {end_d}]"
            )
        return eff_start, eff_end


@dataclass(frozen=True)
class FactorCatalog:
    """Validated snapshot of the MCP authorized factor catalog."""

    entries: dict[str, FactorCatalogEntry]
    catalog_version: str | None = None
    as_of_date: str | None = None
    total_count: int | None = None

    @property
    def factor_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self.entries))

    def __len__(self) -> int:
        return len(self.entries)

    def __contains__(self, factor_id: object) -> bool:
        return factor_id in self.entries

    def get(self, factor_id: str) -> FactorCatalogEntry:
        fid = validate_factor_id(factor_id)
        if fid not in self.entries:
            raise DataContractError(f"Factor {fid!r} is not in the authorized MCP catalog")
        return self.entries[fid]

    def search(self, keyword: str) -> list[FactorCatalogEntry]:
        needle = keyword.strip().lower()
        if not needle:
            return [self.entries[k] for k in self.factor_ids]
        return [
            self.entries[k]
            for k in self.factor_ids
            if needle in k.lower()
            or needle in self.entries[k].name.lower()
            or needle in self.entries[k].category.lower()
            or needle in self.entries[k].description.lower()
        ]


def _extract_date_field(item: Mapping[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        val = item.get(key)
        if val is not None and val != "":
            return iso_date(str(val)[:10])
    return None


def _parse_entry(raw: Any) -> FactorCatalogEntry:
    if isinstance(raw, str):
        fid = validate_factor_id(raw)
        return FactorCatalogEntry(factor_id=fid)
    if not isinstance(raw, Mapping):
        raise DataContractError(f"Catalog entry must be a mapping or factor ID string, got {type(raw).__name__}")
    fid_raw = raw.get("factor") or raw.get("factor_id") or raw.get("id") or raw.get("code")
    fid = validate_factor_id(fid_raw)
    coverage = raw.get("coverage") if isinstance(raw.get("coverage"), Mapping) else {}
    auth_start = _extract_date_field(
        raw, ("authorized_start", "start_date", "start", "min_date", "date_start")
    ) or _extract_date_field(coverage, ("start", "start_date", "min_date"))
    auth_end = _extract_date_field(
        raw, ("authorized_end", "end_date", "end", "max_date", "date_end")
    ) or _extract_date_field(coverage, ("end", "end_date", "max_date"))
    if auth_start and auth_end and auth_start > auth_end:
        raise DataContractError(f"Factor {fid} has inverted authorized date range: {auth_start} > {auth_end}")
    known_keys = {
        "factor", "factor_id", "id", "code", "name", "title", "category", "group",
        "description", "definition", "authorized_start", "authorized_end",
        "start_date", "end_date", "start", "end", "min_date", "max_date",
        "date_start", "date_end", "coverage", "frequency",
    }
    extra = {k: v for k, v in raw.items() if k not in known_keys and not _is_secret_key(k)}
    return FactorCatalogEntry(
        factor_id=fid,
        name=str(raw.get("name") or raw.get("title") or ""),
        category=str(raw.get("category") or raw.get("group") or ""),
        description=str(raw.get("description") or raw.get("definition") or ""),
        authorized_start=auth_start,
        authorized_end=auth_end,
        frequency=str(raw["frequency"]) if raw.get("frequency") is not None else None,
        extra=extra,
    )


def _is_secret_key(key: str) -> bool:
    low = key.lower()
    return any(tok in low for tok in ("ticket", "token", "secret", "password", "cookie", "download", "url"))


def parse_factor_catalog(payload: Any) -> FactorCatalog:
    """Parse a raw ``query_factor_catalog`` MCP JSON response into a validated FactorCatalog."""
    version: str | None = None
    as_of: str | None = None
    total_count: int | None = None

    if isinstance(payload, Sequence) and not isinstance(payload, (str, bytes)):
        raw_items = list(payload)
    elif isinstance(payload, Mapping):
        ver_raw = payload.get("data_version") or payload.get("catalog_version") or payload.get("version")
        if ver_raw is not None:
            version = validate_version_id(str(ver_raw), "catalog_version")
        as_of_raw = payload.get("as_of_date") or payload.get("published_date") or payload.get("updated_at")
        if as_of_raw is not None:
            as_of = iso_date(str(as_of_raw)[:10])
        if isinstance(payload.get("total"), int):
            total_count = payload["total"]
        elif isinstance(payload.get("total_count"), int):
            total_count = payload["total_count"]
        if isinstance(payload.get("factors"), Sequence) and not isinstance(payload["factors"], (str, bytes)):
            raw_items = list(payload["factors"])
        elif isinstance(payload.get("items"), Sequence) and not isinstance(payload["items"], (str, bytes)):
            raw_items = list(payload["items"])
        elif isinstance(payload.get("catalog"), Sequence) and not isinstance(payload["catalog"], (str, bytes)):
            raw_items = list(payload["catalog"])
        elif any(k in payload for k in ("factor", "factor_id", "id")):
            raw_items = [payload]
        else:
            raise DataContractError("Unrecognized query_factor_catalog response structure")
    else:
        raise DataContractError("Catalog payload must be a dict or list")

    entries: dict[str, FactorCatalogEntry] = {}
    for raw in raw_items:
        entry = _parse_entry(raw)
        if entry.factor_id in entries:
            raise DataContractError(f"Duplicate factor ID in catalog: {entry.factor_id}")
        entries[entry.factor_id] = entry

    if not entries:
        raise DataContractError("Authorized factor catalog is empty")
    if total_count is not None and total_count < len(entries):
        raise DataContractError(f"Catalog total_count ({total_count}) < parsed entries ({len(entries)})")
    return FactorCatalog(
        entries=entries,
        catalog_version=version,
        as_of_date=as_of,
        total_count=total_count if total_count is not None else len(entries),
    )


def validate_authorized_factors(
    catalog: FactorCatalog,
    factors: Sequence[str],
    *,
    start: str | None = None,
    end: str | None = None,
    strict_window: bool = True,
) -> list[FactorCatalogEntry]:
    """Validate requested factors against an authorized MCP catalog and optional date range."""
    if not factors:
        raise DataContractError("At least one factor must be requested")
    seen: set[str] = set()
    resolved: list[FactorCatalogEntry] = []
    for raw_fid in factors:
        fid = validate_factor_id(raw_fid)
        if fid in seen:
            raise DataContractError(f"Duplicate requested factor: {fid}")
        seen.add(fid)
        entry = catalog.get(fid)
        if start is not None and end is not None:
            if strict_window:
                if not entry.covers_window(start, end):
                    raise DataContractError(
                        f"Factor {fid} is only authorized for "
                        f"[{entry.authorized_start}, {entry.authorized_end}], "
                        f"not [{start}, {end}]"
                    )
            else:
                entry.clamp_window(start, end)
        resolved.append(entry)
    return resolved
