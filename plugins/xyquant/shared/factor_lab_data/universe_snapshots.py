"""Point-in-time index constituent snapshots (CSI300/CSI500/CSI1000) and local watchlist pools.

Strict anti-lookahead invariant:
For any observation date ``d``, only snapshots with ``snapshot_date <= d`` are eligible.
Future constituent lists are NEVER backfilled onto earlier observation dates.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

import pandas as pd

from .contracts import (
    CANONICAL_INDEX_UNIVERSE_NAMES,
    DataContractError,
    is_a_share,
    iso_date,
    normalize_code,
    normalize_index_code,
    validate_version_id,
)

MAX_INLINE_PAGES = 10_000
MAX_INLINE_LIMIT = 200
MAX_INLINE_TOTAL_ROWS = 100_000


def _collect_inline_pages(
    pages: Sequence[Mapping[str, Any]],
    expected_dataset: str,
    expected_version: str | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Validate and assemble paginated ``query_index_allocation_data`` inline responses."""
    if not isinstance(pages, Sequence) or isinstance(pages, (str, bytes)) or not 1 <= len(pages) <= MAX_INLINE_PAGES:
        raise DataContractError(f"Inline pages missing or out of bounds for dataset={expected_dataset}")

    version = expected_version or validate_version_id(str(pages[0].get("data_version", "")), "data_version")
    first_total = pages[0].get("total_rows")
    first_limit = pages[0].get("limit")
    if type(first_limit) is not int or not 1 <= first_limit <= MAX_INLINE_LIMIT:
        raise DataContractError("Inline page limit must be an int in 1..200")
    if type(first_total) is not int or not 0 <= first_total <= MAX_INLINE_TOTAL_ROWS:
        raise DataContractError("Inline page total_rows out of bounds")

    rows: list[dict[str, Any]] = []
    for idx, page in enumerate(pages):
        batch = page.get("rows")
        if (
            page.get("dataset") != expected_dataset
            or page.get("data_version") != version
            or page.get("delivery") != "inline"
            or page.get("operation") != "public_data_query"
            or not isinstance(batch, list)
            or page.get("total_rows") != first_total
            or page.get("limit") != first_limit
            or page.get("offset") != len(rows)
            or page.get("returned_rows") != len(batch)
            or len(batch) > first_limit
        ):
            raise DataContractError(
                f"Inline page {idx} for {expected_dataset} failed version/offset/count integrity check"
            )
        rows.extend(batch)
        if idx + 1 == len(pages):
            if len(rows) != first_total or page.get("next_offset") is not None:
                raise DataContractError(f"Inline pagination for {expected_dataset} is incomplete")
        else:
            if not batch or page.get("next_offset") != len(rows) or len(rows) >= first_total:
                raise DataContractError(f"Inline pagination for {expected_dataset} broke mid-stream")
    return rows, version


@dataclass(frozen=True)
class IndexSnapshotSeries:
    """Validated historical constituent snapshots for one index (e.g. CSI300/CSI500/CSI1000)."""

    index_code: str
    universe_name: str
    display_name: str
    data_version: str
    snapshots: dict[str, tuple[str, ...]]  # snapshot_date -> sorted unique A-share codes
    available_index_dates: tuple[str, ...] = ()
    source: str = "XYQuant MCP query_index_allocation_data"

    @property
    def snapshot_dates(self) -> tuple[str, ...]:
        return tuple(sorted(self.snapshots))

    def snapshot_as_of(self, obs_date: str) -> tuple[str | None, tuple[str, ...]]:
        """Return ``(snapshot_date, codes)`` for latest snapshot ``<= obs_date``.

        Returns ``(None, ())`` if no snapshot exists on or before ``obs_date`` (never backfills!).
        """
        day = iso_date(obs_date)
        eligible = [d for d in self.snapshot_dates if d <= day]
        if not eligible:
            return None, ()
        chosen = eligible[-1]
        return chosen, self.snapshots[chosen]

    def to_universe_dataframe(
        self,
        obs_dates: Sequence[str],
        *,
        authorized_codes: Sequence[str] | None = None,
    ) -> tuple[pd.DataFrame, dict[str, Any]]:
        """Materialize ``(date, stock_code, in_universe)`` DataFrame for ``FactorLabEngine``.

        Dates before the earliest available snapshot are NOT backfilled and are
        explicitly reported in ``diagnostics['missing_snapshot_dates']``.
        """
        auth_set = {normalize_code(c) for c in authorized_codes} if authorized_codes is not None else None
        records: list[tuple[str, str, int]] = []
        missing_dates: list[str] = []
        used_snapshots: dict[str, str] = {}

        for raw_d in sorted({iso_date(d) for d in obs_dates}):
            snap_date, members = self.snapshot_as_of(raw_d)
            if snap_date is None:
                missing_dates.append(raw_d)
                continue
            used_snapshots[raw_d] = snap_date
            for code in members:
                if auth_set is not None and code not in auth_set:
                    continue
                records.append((raw_d, code, 1))

        df = pd.DataFrame(records, columns=["date", "stock_code", "in_universe"])
        if not df.empty:
            df["in_universe"] = df["in_universe"].astype("int8")
        diagnostics = {
            "index_code": self.index_code,
            "universe_name": self.universe_name,
            "data_version": self.data_version,
            "snapshot_dates_loaded": list(self.snapshot_dates),
            "obs_dates_covered": len(used_snapshots),
            "missing_snapshot_dates": missing_dates,
            "backfilled_future_snapshots": False,
        }
        return df, diagnostics


def ingest_mcp_index_pages(
    pages_payload: Mapping[str, Any] | Path | str,
    *,
    index_name_or_code: str,
    constituents_keys: Sequence[str] = ("constituents", "constituents_q1", "constituents_latest"),
    expected_version: str | None = None,
) -> IndexSnapshotSeries:
    """Ingest credential-free ``query_index_allocation_data`` pages into an ``IndexSnapshotSeries``.

    Supports both single-date and multi-date paginated constituent streams (as in real
    ``000905.SH-snapshots.json`` with ``index_dates``, ``constituents_q1``, ``constituents_latest``).
    """
    if isinstance(pages_payload, (str, Path)):
        payload = json.loads(Path(pages_payload).read_text(encoding="utf-8"))
    elif isinstance(pages_payload, Mapping):
        payload = pages_payload
    else:
        raise DataContractError("pages_payload must be a mapping or JSON file path")

    index_code, display_name = normalize_index_code(index_name_or_code)
    universe_name = CANONICAL_INDEX_UNIVERSE_NAMES[index_code]

    version = expected_version
    available_dates: tuple[str, ...] = ()
    if "index_dates" in payload and payload["index_dates"]:
        date_rows, version = _collect_inline_pages(payload["index_dates"], "index_dates", version)
        parsed_dates = [iso_date(r["date"]) for r in date_rows]
        if len(set(parsed_dates)) != len(parsed_dates):
            raise DataContractError("Duplicate dates in index_dates")
        available_dates = tuple(sorted(parsed_dates))

    # Collect constituent groups from whichever keys are present
    groups: list[Sequence[Mapping[str, Any]]] = []
    for key in constituents_keys:
        if key not in payload or not payload[key]:
            continue
        raw_pages = payload[key]
        if not isinstance(raw_pages, Sequence) or isinstance(raw_pages, (str, bytes)):
            raise DataContractError(f"Expected list of pages under {key!r}")
        # Split into sub-streams whenever offset == 0
        current: list[Mapping[str, Any]] = []
        for pg in raw_pages:
            if pg.get("offset") == 0:
                if current:
                    groups.append(current)
                current = [pg]
            else:
                if not current:
                    raise DataContractError(f"Constituents stream under {key!r} missing offset=0 first page")
                current.append(pg)
        if current:
            groups.append(current)

    if not groups:
        raise DataContractError(f"No constituent pages found for {index_code} under keys {constituents_keys}")

    by_date: dict[str, set[str]] = {}
    for group in groups:
        rows, version = _collect_inline_pages(group, "constituents", version)
        for row in rows:
            if row.get("index") != index_code:
                raise DataContractError(f"Constituent row index {row.get('index')!r} != expected {index_code!r}")
            snap_date = iso_date(row["date"])
            code = normalize_code(row["wind_code"])
            if not is_a_share(code):
                continue
            by_date.setdefault(snap_date, set()).add(code)

    if not by_date:
        raise DataContractError(f"No valid A-share constituents extracted for {index_code}")
    assert version is not None
    snapshots = {d: tuple(sorted(codes)) for d, codes in sorted(by_date.items())}
    return IndexSnapshotSeries(
        index_code=index_code,
        universe_name=universe_name,
        display_name=display_name,
        data_version=version,
        snapshots=snapshots,
        available_index_dates=available_dates,
    )


def ingest_mcp_industry_pages(
    pages: Sequence[Mapping[str, Any]],
    *,
    scheme: str = "sw1",
    expected_version: str | None = None,
) -> tuple[pd.DataFrame, str]:
    """Ingest credential-free MCP ``industry`` inline pages into ``(date, stock_code, industry)``."""
    if scheme not in ("sw1", "zx1"):
        raise DataContractError(f"Industry scheme must be 'sw1' or 'zx1', got {scheme!r}")
    rows, version = _collect_inline_pages(pages, "industry", expected_version)
    records: list[tuple[str, str, str | None]] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        day = iso_date(row["date"])
        code = normalize_code(row["wind_code"])
        if not is_a_share(code):
            continue
        key = (day, code)
        if key in seen:
            raise DataContractError(f"Duplicate (date, stock_code) in MCP industry pages: {key}")
        seen.add(key)
        raw_ind = row.get(scheme)
        label = None if raw_ind in (None, "", "0", 0) else str(raw_ind).strip()
        records.append((day, code, label))
    df = pd.DataFrame(records, columns=["date", "stock_code", "industry"])
    return df, version


def intersect_watchlist_locally(
    watchlist_codes: Sequence[str],
    authorized_codes: Sequence[str] | None = None,
) -> tuple[tuple[str, ...], dict[str, Any]]:
    """Locally intersect a private watchlist with authorized A-share codes without server upload."""
    if not watchlist_codes:
        raise DataContractError("Watchlist pool cannot be empty")
    normalized: list[str] = []
    non_a_share: list[str] = []
    for raw in watchlist_codes:
        code = normalize_code(raw)
        if is_a_share(code):
            normalized.append(code)
        else:
            non_a_share.append(code)
    unique_a = sorted(set(normalized))
    if authorized_codes is not None:
        auth_set = {normalize_code(c) for c in authorized_codes}
        effective = tuple(c for c in unique_a if c in auth_set)
        excluded_unauthorized = len(unique_a) - len(effective)
    else:
        effective = tuple(unique_a)
        excluded_unauthorized = 0
    if not effective:
        raise DataContractError("Watchlist has zero remaining A-share stocks after local authorization intersection")
    stats = {
        "input_count": len(watchlist_codes),
        "unique_a_share_count": len(unique_a),
        "non_a_share_dropped": len(non_a_share),
        "unauthorized_dropped": excluded_unauthorized,
        "effective_count": len(effective),
        "uploaded_to_server": False,
    }
    return effective, stats
