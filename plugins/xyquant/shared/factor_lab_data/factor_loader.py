"""Chunked, memory-bounded historical factor loader producing unified long tables."""
from __future__ import annotations

from bisect import bisect_left
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
from pathlib import Path
import shutil
import stat
import tempfile
from typing import Any, Iterator, Mapping, Sequence
from zipfile import BadZipFile, ZipFile

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .cache_store import resolve_managed_cache_record
from .contracts import (
    DataContractError,
    canonical_date,
    is_a_share,
    iso_date,
    normalize_code,
    validate_factor_id,
    validate_sha256,
)

MAX_MEMBER_BYTES = 1024**3
DEFAULT_BATCH_SIZE = 100_000
DEFAULT_MAX_ROWS = 5_000_000
DEFAULT_MAX_MEMORY_MB = 512.0


@dataclass(frozen=True)
class FactorSourceSpec:
    """Explicit descriptor for one verified factor artifact (Parquet or multi-factor ZIP)."""

    path: Path
    factors: tuple[str, ...] = ()
    sha256: str | None = None
    start: str | None = None
    end: str | None = None
    version: str | None = None
    job_id: str | None = None
    columns: Mapping[str, str] | None = None
    project: Path | None = None
    account_scope: str | None = None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def prune_parquet_row_groups(
    parquet: pq.ParquetFile,
    date_column: str,
    *,
    start: str | None = None,
    end: str | None = None,
    selected_dates: set[str] | None = None,
) -> list[int] | None:
    """Conservatively prune Parquet row groups using date min/max statistics."""
    if start is None and end is None and selected_dates is None:
        return None
    sorted_dates = sorted(selected_dates) if selected_dates is not None else None
    if sorted_dates is not None and not sorted_dates:
        return []
    indices = [i for i in range(len(parquet.schema)) if parquet.schema.column(i).path == date_column]
    if len(indices) != 1:
        return None
    col_idx = indices[0]
    groups: list[int] = []
    for rg in range(parquet.metadata.num_row_groups):
        stats = parquet.metadata.row_group(rg).column(col_idx).statistics
        if stats is not None and stats.has_min_max:
            try:
                lower = canonical_date(stats.min)
                upper = canonical_date(stats.max)
            except (DataContractError, ValueError, TypeError, OverflowError, NotImplementedError):
                pass
            else:
                if lower <= upper:
                    if start is not None and upper < start:
                        continue
                    if end is not None and lower > end:
                        continue
                    if sorted_dates is not None:
                        pos = bisect_left(sorted_dates, lower)
                        if pos == len(sorted_dates) or sorted_dates[pos] > upper:
                            continue
        groups.append(rg)
    return groups


def _coerce_source_spec(source: FactorSourceSpec | Mapping[str, Any] | Path | str) -> FactorSourceSpec:
    if isinstance(source, FactorSourceSpec):
        return source
    if isinstance(source, (Path, str)):
        return FactorSourceSpec(path=Path(source))
    if isinstance(source, Mapping):
        raw_path = source.get("path")
        if not isinstance(raw_path, (Path, str)) or not str(raw_path).strip():
            raise DataContractError("Factor source mapping must provide a non-empty 'path'")
        raw_factors = source.get("factors", ())
        if raw_factors is None:
            raw_factors = ()
        if isinstance(raw_factors, str) or not isinstance(raw_factors, Sequence):
            raise DataContractError("Factor source mapping 'factors' must be a sequence of factor IDs")
        raw_cols = source.get("columns")
        if raw_cols is not None and not isinstance(raw_cols, Mapping):
            raise DataContractError("Factor source mapping 'columns' must be a mapping")
        raw_project = source.get("project")
        if raw_project is not None and not isinstance(raw_project, (Path, str)):
            raise DataContractError("Factor source mapping 'project' must be a path")
        return FactorSourceSpec(
            path=Path(raw_path),
            factors=tuple(raw_factors),
            sha256=source.get("sha256"),
            start=source.get("start"),
            end=source.get("end"),
            version=source.get("version"),
            job_id=source.get("job_id"),
            columns=raw_cols,
            project=Path(raw_project) if raw_project is not None else None,
            account_scope=source.get("account_scope"),
        )
    raise DataContractError(f"Unsupported factor source descriptor type: {type(source).__name__}")


@contextmanager
def _open_factor_parquet_members(
    source: FactorSourceSpec,
    requested_factors: set[str] | None,
    scratch_dir: Path | None,
) -> Iterator[list[tuple[str, Path]]]:
    path = Path(source.path)
    if not path.exists() and not path.is_symlink():
        raise DataContractError(f"Factor source file not found: {path}")

    managed = resolve_managed_cache_record(
        path,
        expected_sha256=source.sha256,
        expected_job_id=source.job_id,
        expected_version=source.version,
        expected_factors=source.factors,
        expected_project=source.project,
        expected_account_scope=source.account_scope,
    )
    if managed is not None:
        path = managed.path
        expected_sha: str | None = managed.sha256
    else:
        if not path.is_file():
            raise DataContractError(f"Factor source file not found: {path}")
        expected_sha = validate_sha256(source.sha256) if source.sha256 is not None else None

    if expected_sha is not None:
        actual = sha256_file(path)
        if actual != expected_sha:
            raise DataContractError(f"SHA-256 mismatch for {path.name}: expected {expected_sha}, got {actual}")
        if managed is not None and path.stat().st_size != managed.bytes:
            raise DataContractError(f"Managed cache file size mismatch for {path.name}")

    suffix = path.suffix.lower()
    if suffix == ".parquet":
        if source.factors:
            if len(source.factors) != 1:
                raise DataContractError("Single Parquet factor source must declare exactly one factor")
            fid = validate_factor_id(source.factors[0])
        elif managed is not None:
            if len(managed.factors) != 1:
                raise DataContractError(f"Single Parquet managed cache must declare exactly one factor: {path.name}")
            fid = validate_factor_id(managed.factors[0])
        else:
            # Fallback to stem before first date pattern if present
            stem = path.stem.split("_20")[0]
            fid = validate_factor_id(stem)
        if requested_factors is not None and fid not in requested_factors:
            yield []
            return
        yield [(fid, path)]
        return

    if suffix == ".zip":
        with tempfile.TemporaryDirectory(prefix="flab-zip-", dir=str(scratch_dir) if scratch_dir else None) as tmp_str:
            tmp = Path(tmp_str)
            extracted: list[tuple[str, Path]] = []
            zip_factors: set[str] = set()
            try:
                with ZipFile(path) as zf:
                    members = zf.infolist()
                    seen_names: set[str] = set()
                    for info in members:
                        if info.is_dir():
                            continue
                        if stat.S_ISLNK(info.external_attr >> 16):
                            raise DataContractError(f"Symlink member refused in ZIP: {info.filename}")
                        if "/" in info.filename or "\\" in info.filename or ".." in info.filename:
                            raise DataContractError(f"Unsafe member path in ZIP: {info.filename}")
                        if not info.filename.endswith(".parquet"):
                            continue
                        if info.filename in seen_names:
                            raise DataContractError(f"Duplicate member in ZIP: {info.filename}")
                        seen_names.add(info.filename)
                        if not 0 < info.file_size <= MAX_MEMBER_BYTES:
                            raise DataContractError(f"ZIP member size out of bounds: {info.filename}")
                        fid = validate_factor_id(info.filename[: -len(".parquet")])
                        zip_factors.add(fid)
                        if requested_factors is not None and fid not in requested_factors:
                            continue
                        out_path = tmp / info.filename
                        with zf.open(info) as src, out_path.open("xb") as dst:
                            shutil.copyfileobj(src, dst, length=1024 * 1024)
                        if out_path.stat().st_size != info.file_size:
                            raise DataContractError(f"Extracted size mismatch for {info.filename}")
                        extracted.append((fid, out_path))
                if managed is not None and not set(managed.factors).issubset(zip_factors):
                    raise DataContractError(
                        f"Managed cache ZIP {path.name} missing declared scope factors {managed.factors!r}"
                    )
            except DataContractError:
                raise
            except (BadZipFile, RuntimeError, OSError) as exc:
                raise DataContractError(f"Cannot read factor ZIP archive {path.name}") from exc
            yield extracted
            return

    raise DataContractError(f"Unsupported factor artifact format: {path.suffix}")


def _resolve_columns(schema_names: Sequence[str], override: Mapping[str, str] | None) -> tuple[str, str, str]:
    available = set(schema_names)
    if override:
        date_col = override.get("date", "date")
        code_col = override.get("stock_code", "stock_code")
        val_col = override.get("value", "value")
    else:
        date_col = "date"
        code_col = "stock_cd" if "stock_cd" in available else "stock_code"
        val_col = "alpha" if "alpha" in available else "value"
    missing = {date_col, code_col, val_col} - available
    if missing:
        raise DataContractError(f"Factor Parquet missing required columns: {sorted(missing)}")
    if len({date_col, code_col, val_col}) != 3:
        raise DataContractError("Factor column mapping must be one-to-one")
    return date_col, code_col, val_col


def _normalize_date_series(series: pd.Series) -> pd.Series:
    if pd.api.types.is_datetime64_any_dtype(series):
        if getattr(series.dt, "tz", None) is not None:
            raise DataContractError("Factor dates must be timezone-free")
        if ((series.dt.hour != 0) | (series.dt.minute != 0) | (series.dt.second != 0) | (series.dt.microsecond != 0)).any():
            raise DataContractError("Factor dates contain non-midnight intraday timestamps")
        return series.dt.strftime("%Y-%m-%d").astype(object)
    return series.map(canonical_date)


def _normalize_code_series(series: pd.Series) -> pd.Series:
    # Fast path when all strings already match standard suffixed A-share format
    if series.dtype == object or pd.api.types.is_string_dtype(series):
        s = series.astype(str).str.strip().str.upper()
        if s.str.fullmatch(r"\d{6}\.(SH|SZ|BJ)").all():
            return s.astype(object)
    return series.map(normalize_code)


def iter_factor_chunks(
    sources: Sequence[FactorSourceSpec | Path | str],
    *,
    factors: Sequence[str] | None = None,
    start: str | None = None,
    end: str | None = None,
    selected_dates: Sequence[str] | None = None,
    codes: Sequence[str] | None = None,
    a_share_only: bool = True,
    batch_size: int = DEFAULT_BATCH_SIZE,
    scratch_dir: Path | None = None,
) -> Iterator[pd.DataFrame]:
    """Stream normalized factor chunks with columns ``date, stock_code, factor, value``.

    - Prunes Parquet row groups by date bounds before decoding.
    - Uses ``ignore_metadata=True`` so pandas MultiIndex metadata in MCP Parquets
      does not distort physical columns (``date, stock_cd, alpha``).
    - Preserves NaN and coerces +/-Inf to NaN; never forward-fills.
    """
    start_iso = iso_date(start) if start is not None else None
    end_iso = iso_date(end) if end is not None else None
    if start_iso and end_iso and start_iso > end_iso:
        raise DataContractError("start cannot exceed end")
    sel_dates_set = {iso_date(d) for d in selected_dates} if selected_dates is not None else None
    req_factors = {validate_factor_id(f) for f in factors} if factors is not None else None
    code_filter = {normalize_code(c) for c in codes} if codes is not None else None

    specs: list[FactorSourceSpec] = [_coerce_source_spec(s) for s in sources]
    if not specs:
        raise DataContractError("At least one factor source is required")

    for spec in specs:
        with _open_factor_parquet_members(spec, req_factors, scratch_dir) as members:
            for fid, pq_path in members:
                pf = pq.ParquetFile(pq_path)
                try:
                    date_col, code_col, val_col = _resolve_columns(pf.schema_arrow.names, spec.columns)
                    row_groups = prune_parquet_row_groups(
                        pf, date_col, start=start_iso, end=end_iso, selected_dates=sel_dates_set
                    )
                    if row_groups == []:
                        continue
                    for batch in pf.iter_batches(
                        batch_size=batch_size,
                        columns=[date_col, code_col, val_col],
                        row_groups=row_groups,
                    ):
                        frame = batch.to_pandas(ignore_metadata=True)
                        if frame.empty:
                            continue
                        dates = _normalize_date_series(frame[date_col])
                        mask = pd.Series(True, index=frame.index)
                        if start_iso is not None:
                            mask &= dates >= start_iso
                        if end_iso is not None:
                            mask &= dates <= end_iso
                        if sel_dates_set is not None:
                            mask &= dates.isin(sel_dates_set)
                        if not mask.any():
                            continue
                        sub = frame.loc[mask]
                        sub_dates = dates.loc[mask]
                        sub_codes = _normalize_code_series(sub[code_col])

                        code_mask = pd.Series(True, index=sub.index)
                        if a_share_only:
                            code_mask &= sub_codes.map(is_a_share)
                        if code_filter is not None:
                            code_mask &= sub_codes.isin(code_filter)
                        if not code_mask.any():
                            continue

                        values = pd.to_numeric(sub.loc[code_mask, val_col], errors="raise").astype("float64")
                        values = values.where(np.isfinite(values), np.nan)

                        out = pd.DataFrame(
                            {
                                "date": sub_dates.loc[code_mask].to_numpy(dtype=object),
                                "stock_code": sub_codes.loc[code_mask].to_numpy(dtype=object),
                                "factor": fid,
                                "value": values.to_numpy(dtype="float64"),
                            }
                        )
                        yield out
                finally:
                    pf.close()


def load_factor_long(
    sources: Sequence[FactorSourceSpec | Path | str],
    *,
    factors: Sequence[str] | None = None,
    start: str | None = None,
    end: str | None = None,
    selected_dates: Sequence[str] | None = None,
    codes: Sequence[str] | None = None,
    a_share_only: bool = True,
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_rows: int = DEFAULT_MAX_ROWS,
    max_memory_mb: float = DEFAULT_MAX_MEMORY_MB,
    scratch_dir: Path | None = None,
) -> pd.DataFrame:
    """Load verified factor sources into a bounded unified long DataFrame.

    Raises ``DataContractError`` on duplicate ``(date, stock_code, factor)`` keys
    or if row/memory guardrails are exceeded.
    """
    chunks: list[pd.DataFrame] = []
    total_rows = 0
    total_bytes = 0
    max_bytes = int(max_memory_mb * 1024 * 1024)

    for chunk in iter_factor_chunks(
        sources,
        factors=factors,
        start=start,
        end=end,
        selected_dates=selected_dates,
        codes=codes,
        a_share_only=a_share_only,
        batch_size=batch_size,
        scratch_dir=scratch_dir,
    ):
        total_rows += len(chunk)
        if total_rows > max_rows:
            raise DataContractError(
                f"Factor load exceeded max_rows={max_rows} (got {total_rows}); narrow date/factor window or stream chunks"
            )
        total_bytes += int(chunk.memory_usage(deep=True).sum())
        if total_bytes > max_bytes:
            raise DataContractError(
                f"Factor load exceeded max_memory_mb={max_memory_mb:.1f} MiB; narrow window or use iter_factor_chunks"
            )
        chunks.append(chunk)

    if not chunks:
        return pd.DataFrame(columns=["date", "stock_code", "factor", "value"])

    result = pd.concat(chunks, ignore_index=True)
    if result.duplicated(subset=["date", "stock_code", "factor"]).any():
        raise DataContractError("Duplicate (date, stock_code, factor) keys detected in factor data")
    result = result.sort_values(["date", "factor", "stock_code"], kind="mergesort").reset_index(drop=True)
    return result
