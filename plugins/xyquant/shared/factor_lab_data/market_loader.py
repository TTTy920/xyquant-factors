"""Chunked, version-checked loader for local flat market, industry, cap, and Barra datasets."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Sequence

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from ._compat import get_xyquant_flat
from .contracts import (
    BARRA_STYLE_COLUMNS,
    DataContractError,
    DatasetProvenance,
    canonical_date,
    is_a_share,
    iso_date,
    normalize_code,
)
from .factor_loader import DEFAULT_BATCH_SIZE, DEFAULT_MAX_MEMORY_MB, DEFAULT_MAX_ROWS, prune_parquet_row_groups


@dataclass(frozen=True)
class FlatDatasetBundle:
    """Verified handles and provenance for local ``xyquant-data/inputs/datasets/*``."""

    project: Path
    versions: dict[str, str]
    provenance: dict[str, DatasetProvenance]
    calendar_through: str
    price_through: str
    known_gaps: tuple[str, ...]


def verify_flat_datasets(
    project: str | Path,
    *,
    datasets: Sequence[str] = ("adjusted-prices", "trading-calendar", "listed-history"),
    verify_sha256: bool = False,
    require_same_version: bool = True,
) -> FlatDatasetBundle:
    """Validate flat dataset manifests (and optionally full file SHA-256) via ``xyquant_flat.Dataset``."""
    flat = get_xyquant_flat()
    proj = Path(project)
    versions: dict[str, str] = {}
    provenance: dict[str, DatasetProvenance] = {}
    all_gaps: list[str] = []
    cal_end: str | None = None
    price_end: str | None = None

    for name in datasets:
        ds = flat.Dataset(str(proj), name)
        versions[name] = ds.version
        file_sha = None
        if ds.single:
            _, sig = ds.file(verify=verify_sha256)
            file_sha = sig["sha256"]
        elif verify_sha256:
            for fname in sorted(ds.files):
                ds.file(fname, verify=True)
        provenance[name] = DatasetProvenance(
            dataset=name,
            version=ds.version,
            origin="local_reference",
            coverage_start=ds.start,
            coverage_end=ds.end,
            manifest_sha256=ds.digest,
            file_sha256=file_sha,
            known_gaps=tuple(ds.gaps),
        )
        for gap in ds.gaps:
            if gap not in all_gaps:
                all_gaps.append(gap)
        if name == "trading-calendar":
            cal_end = ds.end
        if name == "adjusted-prices":
            price_end = ds.end

    unique_versions = set(versions.values())
    if require_same_version and len(unique_versions) > 1:
        raise DataContractError(f"Flat dataset version mismatch across inputs/datasets: {versions}")

    return FlatDatasetBundle(
        project=proj,
        versions=versions,
        provenance=provenance,
        calendar_through=cal_end or price_end or "",
        price_through=price_end or cal_end or "",
        known_gaps=tuple(all_gaps),
    )


def _normalize_date_series(series: pd.Series) -> pd.Series:
    if pd.api.types.is_datetime64_any_dtype(series):
        if getattr(series.dt, "tz", None) is not None:
            raise DataContractError("Dataset dates must be timezone-free")
        return series.dt.strftime("%Y-%m-%d").astype(object)
    return series.map(canonical_date)


def _normalize_code_series(series: pd.Series) -> pd.Series:
    if series.dtype == object or pd.api.types.is_string_dtype(series):
        s = series.astype(str).str.strip().str.upper()
        if s.str.fullmatch(r"\d{6}\.(SH|SZ|BJ)").all():
            return s.astype(object)
    return series.map(normalize_code)


def load_calendar(
    project: str | Path,
    *,
    start: str | None = None,
    end: str | None = None,
    verify_sha256: bool = False,
) -> tuple[list[str], DatasetProvenance]:
    """Load unique sorted ISO trading dates from ``trading-calendar/calendar.parquet``."""
    flat = get_xyquant_flat()
    ds = flat.Dataset(str(project), "trading-calendar")
    path, sig = ds.file(verify=verify_sha256)
    pf = pq.ParquetFile(path)
    try:
        table = pf.read(columns=["date"])
        frame = table.to_pandas(ignore_metadata=True)
    finally:
        pf.close()
    dates = _normalize_date_series(frame["date"]).tolist()
    if len(set(dates)) != len(dates):
        raise DataContractError("Duplicate dates in trading-calendar")
    dates.sort()
    start_iso = iso_date(start) if start is not None else None
    end_iso = iso_date(end) if end is not None else None
    if start_iso is not None:
        dates = [d for d in dates if d >= start_iso]
    if end_iso is not None:
        dates = [d for d in dates if d <= end_iso]
    prov = DatasetProvenance(
        dataset="trading-calendar",
        version=ds.version,
        origin="local_reference",
        coverage_start=ds.start,
        coverage_end=ds.end,
        manifest_sha256=ds.digest,
        file_sha256=sig["sha256"],
        known_gaps=tuple(ds.gaps),
    )
    return dates, prov


def _iter_parquet_slice(
    path: Path,
    columns: Sequence[str],
    *,
    start: str | None,
    end: str | None,
    selected_dates: set[str] | None,
    code_filter: set[str] | None,
    a_share_only: bool,
    batch_size: int,
) -> Iterator[pd.DataFrame]:
    pf = pq.ParquetFile(path)
    try:
        missing = set(columns) - set(pf.schema_arrow.names)
        if missing:
            raise DataContractError(f"{path.name} missing required columns: {sorted(missing)}")
        row_groups = prune_parquet_row_groups(
            pf, "date", start=start, end=end, selected_dates=selected_dates
        )
        if row_groups == []:
            return
        for batch in pf.iter_batches(batch_size=batch_size, columns=list(columns), row_groups=row_groups):
            frame = batch.to_pandas(ignore_metadata=True)
            if frame.empty:
                continue
            dates = _normalize_date_series(frame["date"])
            mask = pd.Series(True, index=frame.index)
            if start is not None:
                mask &= dates >= start
            if end is not None:
                mask &= dates <= end
            if selected_dates is not None:
                mask &= dates.isin(selected_dates)
            if not mask.any():
                continue
            sub = frame.loc[mask].copy()
            sub["date"] = dates.loc[mask].to_numpy(dtype=object)
            if "stock_code" in sub.columns:
                codes = _normalize_code_series(sub["stock_code"])
                cmask = pd.Series(True, index=sub.index)
                if a_share_only:
                    cmask &= codes.map(is_a_share)
                if code_filter is not None:
                    cmask &= codes.isin(code_filter)
                if not cmask.any():
                    continue
                sub = sub.loc[cmask].copy()
                sub["stock_code"] = codes.loc[cmask].to_numpy(dtype=object)
            yield sub
    finally:
        pf.close()


def _collect_bounded(
    iterator: Iterator[pd.DataFrame],
    columns: Sequence[str],
    *,
    max_rows: int,
    max_memory_mb: float,
    label: str,
) -> pd.DataFrame:
    chunks: list[pd.DataFrame] = []
    total_rows = 0
    total_bytes = 0
    max_bytes = int(max_memory_mb * 1024 * 1024)
    for chunk in iterator:
        total_rows += len(chunk)
        if total_rows > max_rows:
            raise DataContractError(f"{label} exceeded max_rows={max_rows} (got {total_rows})")
        total_bytes += int(chunk.memory_usage(deep=True).sum())
        if total_bytes > max_bytes:
            raise DataContractError(f"{label} exceeded max_memory_mb={max_memory_mb:.1f} MiB")
        chunks.append(chunk)
    if not chunks:
        return pd.DataFrame(columns=list(columns))
    return pd.concat(chunks, ignore_index=True)


def load_market_long(
    project: str | Path,
    *,
    start: str,
    end: str,
    selected_dates: Sequence[str] | None = None,
    codes: Sequence[str] | None = None,
    include_listed: bool = True,
    a_share_only: bool = True,
    verify_sha256: bool = False,
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_rows: int = DEFAULT_MAX_ROWS,
    max_memory_mb: float = DEFAULT_MAX_MEMORY_MB,
) -> tuple[pd.DataFrame, FlatDatasetBundle]:
    """Load unified ``market_df`` (``date, stock_code, adj_close, listed``) with memory bounds.

    Preserves unknown ``listed`` values as ``np.nan`` (NEVER coerced to ``0``).
    """
    start_iso, end_iso = iso_date(start), iso_date(end)
    if start_iso > end_iso:
        raise DataContractError("start cannot exceed end")
    sel_dates_set = {iso_date(d) for d in selected_dates} if selected_dates is not None else None
    code_filter = {normalize_code(c) for c in codes} if codes is not None else None

    req_ds = ("adjusted-prices", "trading-calendar", "listed-history") if include_listed else (
        "adjusted-prices", "trading-calendar"
    )
    bundle = verify_flat_datasets(project, datasets=req_ds, verify_sha256=verify_sha256)
    flat = get_xyquant_flat()

    price_ds = flat.Dataset(str(project), "adjusted-prices")
    price_path, _ = price_ds.file(verify=False)
    price_df = _collect_bounded(
        _iter_parquet_slice(
            price_path,
            ("date", "stock_code", "adj_close"),
            start=start_iso,
            end=end_iso,
            selected_dates=sel_dates_set,
            code_filter=code_filter,
            a_share_only=a_share_only,
            batch_size=batch_size,
        ),
        ("date", "stock_code", "adj_close"),
        max_rows=max_rows,
        max_memory_mb=max_memory_mb,
        label="adjusted-prices",
    )
    if price_df.duplicated(subset=["date", "stock_code"]).any():
        raise DataContractError("Duplicate (date, stock_code) keys in adjusted-prices")
    price_df["adj_close"] = pd.to_numeric(price_df["adj_close"], errors="raise").astype("float64")

    if include_listed:
        listed_ds = flat.Dataset(str(project), "listed-history")
        listed_path, _ = listed_ds.file(verify=False)
        listed_df = _collect_bounded(
            _iter_parquet_slice(
                listed_path,
                ("date", "stock_code", "listed"),
                start=start_iso,
                end=end_iso,
                selected_dates=sel_dates_set,
                code_filter=code_filter,
                a_share_only=a_share_only,
                batch_size=batch_size,
            ),
            ("date", "stock_code", "listed"),
            max_rows=max_rows,
            max_memory_mb=max_memory_mb,
            label="listed-history",
        )
        if listed_df.duplicated(subset=["date", "stock_code"]).any():
            raise DataContractError("Duplicate (date, stock_code) keys in listed-history")
        # Preserve nulls as float64 NaN — NEVER coerce unknown to 0!
        listed_df["listed"] = pd.to_numeric(listed_df["listed"], errors="raise").astype("float64")
        invalid_listed = listed_df["listed"].dropna()
        if not invalid_listed.isin([0.0, 1.0]).all():
            raise DataContractError("listed-history contains values other than 0, 1, or NaN")
        market_df = pd.merge(price_df, listed_df, on=["date", "stock_code"], how="outer")
    else:
        market_df = price_df.copy()
        market_df["listed"] = np.nan

    market_df = market_df[["date", "stock_code", "adj_close", "listed"]]
    market_df = market_df.sort_values(["date", "stock_code"], kind="mergesort").reset_index(drop=True)
    return market_df, bundle


def _align_monthly_point_in_time(
    monthly_df: pd.DataFrame,
    target_dates: Sequence[str],
    value_cols: Sequence[str],
) -> pd.DataFrame:
    """Map each target date d to the latest monthly snapshot with snapshot_date <= d (no lookahead)."""
    if monthly_df.empty or not target_dates:
        return pd.DataFrame(columns=["date", "stock_code", *value_cols])
    snap_dates = sorted(monthly_df["date"].unique())
    by_snap = {d: grp.drop(columns=["date"]) for d, grp in monthly_df.groupby("date", sort=False)}
    out_frames: list[pd.DataFrame] = []
    for d in sorted(set(target_dates)):
        eligible = [s for s in snap_dates if s <= d]
        if not eligible:
            continue  # Strictly never backfill future snapshots to earlier dates!
        latest = eligible[-1]
        sub = by_snap[latest].copy()
        sub.insert(0, "date", d)
        out_frames.append(sub)
    if not out_frames:
        return pd.DataFrame(columns=["date", "stock_code", *value_cols])
    return pd.concat(out_frames, ignore_index=True)


def load_exposures_long(
    project: str | Path,
    *,
    start: str,
    end: str,
    target_dates: Sequence[str] | None = None,
    codes: Sequence[str] | None = None,
    include_industry: bool = True,
    include_float_cap: bool = True,
    barra_columns: Sequence[str] = (),
    align_monthly_to_target_dates: bool = True,
    a_share_only: bool = True,
    verify_sha256: bool = False,
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_rows: int = DEFAULT_MAX_ROWS,
    max_memory_mb: float = DEFAULT_MAX_MEMORY_MB,
) -> tuple[pd.DataFrame, dict[str, DatasetProvenance], list[str]]:
    """Load optional exposures ``(date, stock_code, [industry], [float_cap], [*barra])``.

    - Month-end industry comes from ``industry-classification/monthly.parquet`` and is
      aligned point-in-time (``snapshot_date <= target_date``) with zero lookahead.
    - ``float_cap`` comes from yearly ``attribution-market/{year}.parquet``.
    - Optional Barra style exposures come from yearly ``barra-exposures/{year}.parquet``.
    """
    start_iso, end_iso = iso_date(start), iso_date(end)
    if start_iso > end_iso:
        raise DataContractError("start cannot exceed end")
    sel_dates_set = {iso_date(d) for d in target_dates} if target_dates is not None else None
    code_filter = {normalize_code(c) for c in codes} if codes is not None else None
    req_barra = tuple(barra_columns)
    unknown_barra = [c for c in req_barra if c not in BARRA_STYLE_COLUMNS]
    if unknown_barra:
        raise DataContractError(f"Unknown Barra style columns: {unknown_barra}")

    flat = get_xyquant_flat()
    provenance: dict[str, DatasetProvenance] = {}
    warnings: list[str] = []
    frames: list[pd.DataFrame] = []

    if include_industry:
        ind_ds = flat.Dataset(str(project), "industry-classification")
        ind_path, ind_sig = ind_ds.file(verify=verify_sha256)
        provenance["industry-classification"] = DatasetProvenance(
            dataset="industry-classification",
            version=ind_ds.version,
            origin="local_reference",
            coverage_start=ind_ds.start,
            coverage_end=ind_ds.end,
            manifest_sha256=ind_ds.digest,
            file_sha256=ind_sig["sha256"],
            known_gaps=tuple(ind_ds.gaps),
        )
        # Need at least one prior month-end <= start_iso so early-month dates have point-in-time industry
        ind_raw = _collect_bounded(
            _iter_parquet_slice(
                ind_path,
                ("date", "stock_code", "industry"),
                start=None,
                end=end_iso,
                selected_dates=None,
                code_filter=code_filter,
                a_share_only=a_share_only,
                batch_size=batch_size,
            ),
            ("date", "stock_code", "industry"),
            max_rows=max_rows,
            max_memory_mb=max_memory_mb,
            label="industry-classification",
        )
        if ind_raw.duplicated(subset=["date", "stock_code"]).any():
            raise DataContractError("Duplicate (date, stock_code) keys in industry-classification")
        if align_monthly_to_target_dates and sel_dates_set:
            ind_df = _align_monthly_point_in_time(ind_raw, sorted(sel_dates_set), ("industry",))
            missing_early = [d for d in sorted(sel_dates_set) if ind_raw.empty or d < ind_raw["date"].min()]
            if missing_early:
                warnings.append(
                    f"industry-classification has no snapshot <= {missing_early[0]}; "
                    f"{len(missing_early)} early dates left without industry (never backfilled)"
                )
        else:
            ind_df = ind_raw[(ind_raw["date"] >= start_iso) & (ind_raw["date"] <= end_iso)].copy()
        frames.append(ind_df)

    if include_float_cap:
        mkt_ds = flat.Dataset(str(project), "attribution-market")
        year_files = mkt_ds.years(start_iso, min(end_iso, mkt_ds.end)) if start_iso <= mkt_ds.end else []
        if end_iso > mkt_ds.end:
            warnings.append(
                f"attribution-market coverage ends at {mkt_ds.end} < requested end {end_iso}; tail float_cap is missing"
            )
        provenance["attribution-market"] = DatasetProvenance(
            dataset="attribution-market",
            version=mkt_ds.version,
            origin="local_reference",
            coverage_start=mkt_ds.start,
            coverage_end=mkt_ds.end,
            manifest_sha256=mkt_ds.digest,
            known_gaps=tuple(mkt_ds.gaps),
        )
        cap_parts: list[pd.DataFrame] = []
        for yfile in year_files:
            ypath, _ = mkt_ds.file(yfile, verify=verify_sha256)
            part = _collect_bounded(
                _iter_parquet_slice(
                    ypath,
                    ("date", "stock_code", "float_cap"),
                    start=start_iso,
                    end=end_iso,
                    selected_dates=sel_dates_set,
                    code_filter=code_filter,
                    a_share_only=a_share_only,
                    batch_size=batch_size,
                ),
                ("date", "stock_code", "float_cap"),
                max_rows=max_rows,
                max_memory_mb=max_memory_mb,
                label=f"attribution-market/{yfile}",
            )
            if not part.empty:
                cap_parts.append(part)
        cap_df = pd.concat(cap_parts, ignore_index=True) if cap_parts else pd.DataFrame(
            columns=["date", "stock_code", "float_cap"]
        )
        if cap_df.duplicated(subset=["date", "stock_code"]).any():
            raise DataContractError("Duplicate (date, stock_code) keys in attribution-market")
        cap_df["float_cap"] = pd.to_numeric(cap_df["float_cap"], errors="raise").astype("float64")
        frames.append(cap_df)

    if req_barra:
        barra_ds = flat.Dataset(str(project), "barra-exposures")
        year_files = barra_ds.years(start_iso, min(end_iso, barra_ds.end)) if start_iso <= barra_ds.end else []
        if end_iso > barra_ds.end:
            warnings.append(
                f"barra-exposures coverage ends at {barra_ds.end} < requested end {end_iso}; tail Barra is missing"
            )
        provenance["barra-exposures"] = DatasetProvenance(
            dataset="barra-exposures",
            version=barra_ds.version,
            origin="local_reference",
            coverage_start=barra_ds.start,
            coverage_end=barra_ds.end,
            manifest_sha256=barra_ds.digest,
            known_gaps=tuple(barra_ds.gaps),
        )
        barra_parts: list[pd.DataFrame] = []
        cols = ("date", "stock_code", *req_barra)
        for yfile in year_files:
            ypath, _ = barra_ds.file(yfile, verify=verify_sha256)
            part = _collect_bounded(
                _iter_parquet_slice(
                    ypath,
                    cols,
                    start=start_iso,
                    end=end_iso,
                    selected_dates=sel_dates_set,
                    code_filter=code_filter,
                    a_share_only=a_share_only,
                    batch_size=batch_size,
                ),
                cols,
                max_rows=max_rows,
                max_memory_mb=max_memory_mb,
                label=f"barra-exposures/{yfile}",
            )
            if not part.empty:
                barra_parts.append(part)
        barra_df = pd.concat(barra_parts, ignore_index=True) if barra_parts else pd.DataFrame(columns=list(cols))
        if barra_df.duplicated(subset=["date", "stock_code"]).any():
            raise DataContractError("Duplicate (date, stock_code) keys in barra-exposures")
        for col in req_barra:
            barra_df[col] = pd.to_numeric(barra_df[col], errors="raise").astype("float64")
        frames.append(barra_df)

    if not frames:
        return pd.DataFrame(columns=["date", "stock_code"]), provenance, warnings

    merged = frames[0]
    for extra in frames[1:]:
        merged = pd.merge(merged, extra, on=["date", "stock_code"], how="outer")
    merged = merged.sort_values(["date", "stock_code"], kind="mergesort").reset_index(drop=True)
    return merged, provenance, warnings
