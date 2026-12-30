"""Local daily timing inputs. See load_prices for the scale and calendar contract."""

from collections.abc import Mapping
from contextlib import ExitStack
from functools import lru_cache
from pathlib import Path
import re
from zipfile import ZipFile

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

if "." in __package__:
    from .. import factor_lab_data as _lab
    from ..factor_lab_data import _compat, factor_loader
else:  # Installed skills may put shared/ directly on sys.path.
    import factor_lab_data as _lab
    from factor_lab_data import _compat, factor_loader


_KEYS = ["date", "stock_code"]
_MAX_ROWS = 5_000_000
_NS_PER_DAY = 86_400_000_000_000
_RTN_FILE = re.compile(r"RTN_1D(?:_\d{4}-\d{2}-\d{2}_\d{4}-\d{2}-\d{2})?")


def _date_index(values):
    if pd.api.types.is_datetime64_any_dtype(values):
        dates = pd.DatetimeIndex(values)
    else:
        dates = pd.DatetimeIndex([
            pd.Timestamp(value) if isinstance(value, (pd.Timestamp, np.datetime64))
            else _lab.canonical_date(value)
            for value in values
        ])
    if dates.tz is not None or dates.hasnans or not (dates == dates.normalize()).all():
        raise ValueError("dates must be non-null, timezone-free midnight dates")
    return dates.astype("datetime64[ns]")


def _slice(frame, cutoff, codes, start=None):
    if not frame.columns.is_unique or "date" not in frame or len({"stock_code", "stock_cd"} & set(frame)) != 1:
        raise ValueError("table requires date and exactly one of stock_code or stock_cd")
    frame = frame.rename(columns={"stock_cd": "stock_code"})
    dates = _date_index(frame["date"])
    keep = dates <= cutoff
    if start is not None:
        keep &= dates >= start
    out = frame.loc[keep].copy()
    out["date"] = dates[keep]
    # Normalize distinct symbols once per batch and detect aliases before checking duplicates.
    normalized = {value: _lab.normalize_code(value) for value in out["stock_code"].unique()}
    out["stock_code"] = out["stock_code"].map(normalized)
    if codes is not None:
        out = out.loc[out["stock_code"].isin(codes)]
    return out


def _read_slice(source, cutoff, codes, start=None, *, listing=False, managed=False):
    if isinstance(source, pd.DataFrame):
        frame = _slice(source, cutoff, codes, start)
        if len(frame) > _MAX_ROWS:
            raise ValueError("price or listing input is too large; select codes or a start date")
        return frame
    path = Path(source)
    suffix = path.suffix.lower()
    if suffix == ".csv":
        with pd.read_csv(path, dtype=str, keep_default_na=False, chunksize=100_000) as batches:
            return _collect(batches, cutoff, codes, start)
    if suffix in {".parquet", ".pqt"}:
        return _read_parquet(path, cutoff, codes, start, listing=listing, managed=managed)
    if suffix == ".zip":
        with ZipFile(path) as archive:
            members = [member for member in archive.infolist() if member.filename == "RTN_1D.parquet"]
            if len(members) != 1 or not 0 < members[0].file_size <= factor_loader.MAX_MEMBER_BYTES:
                raise ValueError("factor ZIP requires one bounded RTN_1D.parquet member")
            # Read just the named member. No extraction or archive-supplied filesystem paths.
            with archive.open(members[0]) as stream:
                return _read_parquet(stream, cutoff, codes, start, listing=listing)
    raise ValueError("supported price/listing formats are CSV, Parquet/PQT and RTN_1D ZIP")


def _collect(batches, cutoff, codes, start, columns=None):
    parts = []
    rows = 0
    for batch in batches:
        part = _slice(batch, cutoff, codes, start)
        rows += len(part)
        if rows > _MAX_ROWS:
            raise ValueError("price or listing input is too large; select codes or a start date")
        if not part.empty or not parts:
            parts.append(part)
    if parts:
        return pd.concat(parts, ignore_index=True)
    return _slice(pd.DataFrame(columns=columns), cutoff, codes, start)


def _arrow_string(dtype):
    return pa.types.is_string(dtype) or pa.types.is_large_string(dtype)


def _parquet_date_mask(dates, cutoff, start):
    if dates.type == pa.timestamp("ns"):
        ticks = dates.view(pa.int64()).to_numpy()
        # The remainder also rejects pandas' NaT sentinel, even if the Arrow
        # value itself is marked as present. Negative midnight ticks are valid.
        if np.any(ticks % _NS_PER_DAY):
            raise ValueError("dates must be non-null, timezone-free midnight dates")
        if not ticks.size or (ticks.max() <= cutoff.value and (start is None or ticks.min() >= start.value)):
            return None
        in_window = ticks <= cutoff.value
        if start is not None:
            in_window &= ticks >= start.value
        return pa.array(in_window)
    date_keys = pc.dictionary_encode(dates)
    days = _date_index(date_keys.dictionary.to_pandas())
    in_window = days <= cutoff
    if start is not None:
        in_window &= days >= start
    return None if in_window.all() else pc.take(pa.array(in_window), date_keys.indices)


def _code_matcher(codes):
    normalize = lru_cache(maxsize=16_384)(_lab.normalize_code)
    previous = mask = None

    def matches(dictionary):
        nonlocal previous, mask
        if previous is None or not dictionary.equals(previous):
            selected = [normalize(symbol) in codes for symbol in dictionary.to_pylist()]
            mask = None if all(selected) else pa.array(selected, type=pa.bool_())
            previous = dictionary
        return mask

    return matches


def _decode_codes(batch, column):
    if column is not None:
        symbols = batch.column(column)
        if pa.types.is_dictionary(symbols.type):
            batch = batch.set_column(column, batch.schema.field(column).with_type(symbols.type.value_type),
                                     pc.dictionary_decode(symbols))
    return batch


def _filter_parquet_batch(batch, cutoff, codes, start, matches, native_index):
    names = batch.schema.names
    if len(set(names)) != batch.num_columns or "date" not in names:
        return batch
    code_columns = {"stock_code", "stock_cd"}.intersection(names)
    if len(code_columns) != 1:
        return batch
    code_index = names.index(code_columns.pop())
    dates = batch.column(names.index("date"))
    # Other physical date types and nulls go through the original pandas checks.
    if dates.null_count or not (
        _arrow_string(dates.type) or pa.types.is_date32(dates.type)
        or (pa.types.is_timestamp(dates.type) and dates.type.tz is None)
    ):
        return batch

    # Validate all dates in each scanned batch before discarding any row.
    # The date dictionary is small for date-sorted market tables.
    in_window = _parquet_date_mask(dates, cutoff, start)
    if in_window is not None:
        batch = batch.filter(in_window)

    symbols = batch.column(code_index)
    if native_index is not None and pa.types.is_dictionary(symbols.type) and not symbols.null_count and len(symbols):
        try:
            selected = matches(symbols.dictionary)
        except ValueError:
            # The dictionary can include values that no in-window row references.
            # Decode before checking which bad keys are actually used.
            batch = _decode_codes(batch, native_index)
            symbols = batch.column(code_index)
        else:
            return batch if selected is None else batch.filter(pc.take(selected, symbols.indices))
    if codes is not None and _arrow_string(symbols.type) and not symbols.null_count and len(symbols):
        # Like _slice, validate every in-window code, including unrequested ones.
        # Use the contract normalizer to preserve all aliases and duplicate checks.
        symbol_keys = pc.dictionary_encode(symbols)
        selected = matches(symbol_keys.dictionary)
        if selected is not None:
            batch = batch.filter(pc.take(selected, symbol_keys.indices))
    return batch


def _read_parquet(source, cutoff, codes, start, *, listing=False, managed=False):
    fields = {"date", "stock_code", "stock_cd", "listed"}
    if not listing:
        # Keep all price candidates so _price_spec can still reject ambiguous schemas.
        fields.update({"adj_close", "close", "alpha", "value", "RTN_1D", "return", "valid"})
    with ExitStack() as stack:
        if managed and codes is not None:
            # Reuse the handle and the already-read footer when changing the
            # Arrow representation of the managed stock column.
            source = stack.enter_context(pa.OSFile(str(source), "rb"))
        parquet = stack.enter_context(pq.ParquetFile(source))
        columns = [name for name in parquet.schema_arrow.names if name in fields]
        groups = factor_loader.prune_parquet_row_groups(
            parquet, "date", start=start.date().isoformat() if start is not None else None,
            end=cutoff.date().isoformat(),
        )
        native_index = None
        aliases = {"stock_code", "stock_cd"}.intersection(columns)
        if managed and codes is not None and len(aliases) == 1 and len(set(columns)) == len(columns):
            symbol = aliases.pop()
            if pa.types.is_string(parquet.schema_arrow.field(symbol).type):
                parquet = stack.enter_context(
                    pq.ParquetFile(source, metadata=parquet.metadata, read_dictionary=[symbol])
                )
                native_index = columns.index(symbol)
        matches = _code_matcher(codes)
        batches = parquet.iter_batches(columns=columns, row_groups=groups, batch_size=100_000)

        def materialize():
            for index, batch in enumerate(batches):
                filtered = _filter_parquet_batch(batch, cutoff, codes, start, matches, native_index)
                if filtered.num_rows:
                    yield _decode_codes(filtered, native_index).to_pandas(ignore_metadata=True)
                elif index == 0:
                    # Preserve the dtypes of the original first pandas slice if
                    # no stock ultimately matches anywhere in the file.
                    yield _decode_codes(batch, native_index).to_pandas(ignore_metadata=True)

        return _collect(materialize(), cutoff, codes, start, columns)


def _managed_rankic(path, need_calendar, need_listed):
    """Resolve the manifest-backed RankIC inputs from the project or dataset directory."""
    dataset_root = path / "xyquant-data" / "inputs" / "datasets"
    if (path / "inputs" / "datasets").is_dir() and path.name == "xyquant-data":
        path = path.parent
        dataset_root = path / "xyquant-data" / "inputs" / "datasets"
    if path.name == "datasets" and path.parent.name == "inputs" and path.parent.parent.name == "xyquant-data":
        dataset_root = path
        path = path.parents[2]
    if not dataset_root.is_dir():
        raise ValueError("RankIC source must point to a project with xyquant-data/inputs/datasets")

    flat = _compat.get_xyquant_flat()
    datasets = {"price": flat.Dataset(str(path), "adjusted-prices")}
    if need_calendar:
        datasets["calendar"] = flat.Dataset(str(path), "trading-calendar")
    if need_listed:
        datasets["listed"] = flat.Dataset(str(path), "listed-history")
    if len({dataset.version for dataset in datasets.values()}) != 1:
        raise ValueError("RankIC datasets must share the same manifest version")
    paths = {role: dataset.file(verify=True)[0] for role, dataset in datasets.items()}
    return paths, datasets


def _price_spec(frame, kind, scale, source_name):
    ret_named = bool(_RTN_FILE.fullmatch(Path(source_name).stem)) or source_name.lower().endswith(".zip")
    returns = kind == "rtn_1d" or "RTN_1D" in frame or ret_named
    price_columns = {"adj_close", "close"} & set(frame)
    if returns:
        columns = {"RTN_1D", "alpha", "value", "return"} & set(frame)
        if (price_columns or len(columns) != 1 or kind in {"adjusted_close", "rankic"}
                or scale not in {None, "normalized"}):
            raise ValueError("RTN_1D requires one return column and normalized scale")
        return columns.pop(), "normalized", True
    if price_columns == {"adj_close"} and scale in {None, "adjusted_close"}:
        return "adj_close", "adjusted_close", False
    if price_columns == {"close"} and scale in {"adjusted_close", "normalized"}:
        if kind in {"rankic", "adjusted_close"} and scale != "adjusted_close":
            raise ValueError("adjusted-close source cannot use normalized scale")
        return "close", scale, False
    raise ValueError("expected adj_close or unambiguous close with explicitly declared scale")


def _binary(column, label):
    """Keep true, false and unknown distinct. CSV booleans are parsed explicitly."""
    text = column.astype("string").str.strip().str.lower()
    text = text.replace({"": pd.NA, "nan": pd.NA, "true": "1", "false": "0"})
    values = pd.to_numeric(text, errors="coerce")
    if (text.notna() & ~values.isin([0, 1])).any():
        raise ValueError(f"{label} must contain only true/false, 0/1 or null")
    return values.eq(1).fillna(False), values.isna()


def _calendar_index(calendar):
    source = "explicit sequence"
    if isinstance(calendar, (str, Path)):
        path = Path(calendar)
        source = str(path)
        if path.suffix.lower() == ".csv":
            calendar = pd.read_csv(path, dtype=str)
        elif path.suffix.lower() in {".pqt", ".parquet"}:
            calendar = pd.read_parquet(path, columns=["date"])
        else:
            raise ValueError("calendar path must be CSV or Parquet/PQT")
    if isinstance(calendar, pd.DataFrame):
        if list(calendar.columns) != ["date"]:
            raise ValueError("calendar requires one date column")
        calendar = calendar["date"]
    dates = _date_index(calendar)
    if dates.has_duplicates:
        raise ValueError("duplicate trading calendar date")
    return dates.sort_values(), source


def _listing_states(frame, listed, cutoff, codes, start, *, managed=False):
    if "listed" in frame:
        if listed is not None:
            raise ValueError("provide listing history either inline or separately")
        listed = frame[_KEYS + ["listed"]]
        inline = True
    else:
        inline = False
    if listed is None:
        # A quoted price or nonzero return can be an observation, but can never
        # establish membership of a historical listed universe.
        return None, {"listing_source": "unknown"}
    history = _read_slice(listed, cutoff, codes, start, listing=True, managed=managed)
    if "listed" not in history or history.duplicated(_KEYS).any():
        raise ValueError("listing history requires unique date/stock_code and a listed column")
    confirmed, unknown = _binary(history["listed"], "listed")
    index = pd.MultiIndex.from_frame(history[["stock_code", "date"]])
    states = pd.Series(confirmed.mask(unknown, pd.NA).array, index=index).astype("boolean")
    return states, {
        "listing_source": "inline" if inline else ("DataFrame" if isinstance(listed, pd.DataFrame) else str(listed)),
    }


def _normalize_runs(values, valid, *, returns):
    """Anchor each contiguous run at 1.0. Keep an invalid row between runs."""
    levels = np.full(len(values), np.nan)
    boundaries = np.flatnonzero(np.diff(np.r_[False, valid, False]))
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        for first, end in boundaries.reshape(-1, 2):
            if returns:
                levels[first] = 1.0
                # The return at the first close has no preceding observed close in this run.
                levels[first + 1:end] = np.cumprod(1 + values[first + 1:end])
            else:
                levels[first:end] = values[first:end] / values[first]
    if not (np.isfinite(levels[valid]) & (levels[valid] > 0)).all():
        raise ValueError("normalized close overflow or underflow")
    return levels


def load_prices(source, *, as_of, calendar=None, codes=None):
    """Return sorted, unique date/stock_code/close/valid observations through as_of.

    Source is a long DataFrame, a local CSV/Parquet/PQT/RTN_1D ZIP path, a RankIC
    project root (or an explicitly chosen legacy RankIC sample directory), or a
    mapping with path and optional kind, scale, start,
    calendar and listed. Kinds are rankic, adjusted_close and rtn_1d.
    Non-RankIC sources need a supplied session calendar (date sequence, one-column
    DataFrame, CSV or Parquet). Supply an updated calendar for recent samples.
    Declaring listed (inline or in a separate table) adds a nullable ``listed``
    column aligned independently to sessions, including days without quotes.
    Unknown and false listing states invalidate the price observation. Without listed, valid indicates
    price observation only, and a zero RTN_1D requires an explicit valid flag
    to distinguish it from an unknown placeholder.
    RTN_1D values are decimal returns. Each continuous segment is rebased to 1.0.
    ``attrs['calendar']`` ends at as_of for evaluation. ``attrs['trading_dates']``
    preserves the independent schedule, including later sessions that can certify
    early period ends. Price and listing records always end at as_of.
    """
    options = source if isinstance(source, Mapping) else {"path": source}
    if "path" not in options or set(options) - {"path", "kind", "scale", "start", "calendar", "listed"}:
        raise ValueError("invalid price source descriptor")
    path = options["path"]
    kind = options.get("kind")
    if kind not in {None, "rankic", "adjusted_close", "rtn_1d"}:
        raise ValueError(f"unknown price source kind: {kind}")
    cutoff = _date_index([as_of])[0]
    start = _date_index([options["start"]])[0] if "start" in options else None
    if start is not None and start > cutoff:
        raise ValueError("source start must be on or before as_of")
    if isinstance(codes, str):
        codes = [codes]
    requested = None if codes is None else {_lab.normalize_code(code) for code in codes}
    source_name = "DataFrame" if isinstance(path, pd.DataFrame) else str(path)
    calendar = options.get("calendar") if calendar is None else calendar
    if calendar is None and isinstance(path, pd.DataFrame):
        calendar = path.attrs.get("calendar")
    listed = options.get("listed")
    datasets = {}
    if kind == "rankic" or (not isinstance(path, pd.DataFrame) and Path(path).is_dir()):
        kind = "rankic"
        root = Path(path)
        if root.is_dir() and (root / "adj_close.pqt").is_file() and (root / "calendar.pqt").is_file():
            paths = {"price": root / "adj_close.pqt", "calendar": calendar if calendar is not None else root / "calendar.pqt"}
            if listed is None and (root / "listed.pqt").is_file():
                paths["listed"] = root / "listed.pqt"
        else:
            paths, datasets = _managed_rankic(root, calendar is None, listed is None)
        path = paths["price"]
        calendar = paths.get("calendar", calendar)
        listed = paths.get("listed", listed)
    if calendar is None:
        raise ValueError("an explicit trading calendar is required for this source")
    schedule, calendar_source = _calendar_index(calendar)
    sessions = schedule[schedule <= cutoff]
    if start is not None:
        sessions = sessions[sessions >= start]
    frame = _read_slice(path, cutoff, requested, start, managed="price" in datasets)
    if frame.duplicated(_KEYS).any():
        raise ValueError("duplicate price date/stock_code after normalization")
    if not frame["date"].isin(sessions).all():
        raise ValueError("price dates outside the trading calendar; provide an updated or complete calendar")

    scale = options.get("scale")
    if isinstance(path, pd.DataFrame):
        declared = path.attrs.get("scale")
        if declared is not None and scale is not None and declared != scale:
            raise ValueError("source scale conflicts with DataFrame scale")
        scale = declared if scale is None else scale
    column, scale, returns = _price_spec(frame, kind, scale, source_name)
    numeric = frame[column]
    if pd.api.types.is_bool_dtype(numeric):
        numeric = numeric.mask(numeric.notna())
    elif pd.api.types.is_object_dtype(numeric):
        numeric = numeric.mask(numeric.map(lambda item: isinstance(item, (bool, np.bool_))))
    values = pd.to_numeric(numeric, errors="coerce").to_numpy(dtype=float, na_value=np.nan)
    valid = np.isfinite(values) & (values > (-1 if returns else 0))
    states, listing = _listing_states(frame, listed, cutoff, requested, start, managed="listed" in datasets)
    if states is not None:
        mapped = states.reindex(pd.MultiIndex.from_frame(frame[["stock_code", "date"]]))
        valid &= mapped.fillna(False).to_numpy(dtype=bool)
        listing.update(listing_unknown_rows=int(mapped.isna().sum()), listing_false_rows=int(mapped.eq(False).sum()))
    if "valid" in frame:
        explicit, _ = _binary(frame["valid"], "valid")
        valid &= explicit.to_numpy(dtype=bool)
    elif returns and states is None:
        valid &= values != 0
    frame = frame.assign(close=np.where(valid, values, np.nan), valid=valid)

    pieces = []
    expected = 0
    price_groups = frame.groupby("stock_code", sort=True)
    first_dates = price_groups["date"].min()
    listing_groups = None
    if states is not None:
        listed_rows = states.loc[states.fillna(False) & states.index.get_level_values("date").isin(sessions)]
        first_listed = listed_rows.reset_index().groupby("stock_code")["date"].min()
        first_dates = pd.concat([first_dates, first_listed]).groupby(level=0).min()
        listing_groups = states.groupby(level="stock_code")
    price_symbols = price_groups.indices
    listing_symbols = {} if listing_groups is None else listing_groups.indices
    empty_prices = frame.set_index("date")[["close", "valid"]].iloc[:0]
    for code, first in first_dates.items():
        dates = sessions[sessions.searchsorted(first):]
        expected += len(dates)
        if expected > _MAX_ROWS:
            raise ValueError("calendar-aligned output is too large; select codes or a start date")
        rows = price_groups.get_group(code).set_index("date")[["close", "valid"]] if code in price_symbols else empty_prices
        aligned = rows.reindex(dates)
        observed = aligned["valid"].astype("boolean").fillna(False).to_numpy(dtype=bool)
        levels = np.where(observed, aligned["close"], np.nan)
        if scale == "normalized":
            levels = _normalize_runs(levels, observed, returns=returns)
        piece = pd.DataFrame({"date": dates, "stock_code": code, "close": levels, "valid": observed})
        if states is not None:
            listed_dates = listing_groups.get_group(code).droplevel("stock_code") if code in listing_symbols else pd.Series(dtype="boolean")
            piece["listed"] = listed_dates.reindex(dates).array
        pieces.append(piece)
    result = pd.concat(pieces, ignore_index=True) if pieces else frame[_KEYS + ["close", "valid"]].iloc[:0].copy()
    if states is not None:
        if "listed" not in result:
            result["listed"] = pd.Series(dtype="boolean")
        listing.update(listing_aligned_unknown_rows=int(result["listed"].isna().sum()),
                       listing_aligned_false_rows=int(result["listed"].eq(False).sum()),
                       listing_aligned_true_rows=int(result["listed"].eq(True).sum()))
    def day(value):
        return value.date().isoformat() if pd.notna(value) else None

    valid_dates = result.loc[result["valid"], "date"]
    known_gaps = {role: dataset.gaps for role, dataset in datasets.items()}
    result.attrs = {
        "source": source_name,
        "source_kind": "rtn_1d" if returns else kind or "table",
        "source_path": "DataFrame" if isinstance(path, pd.DataFrame) else str(path),
        "scale": scale,
        "calendar": tuple(day(date) for date in sessions),
        "trading_dates": tuple(day(date) for date in schedule),
        "calendar_source": calendar_source,
        "as_of": day(cutoff),
        "coverage": {
            "start": day(frame["date"].min()), "end": day(frame["date"].max()),
            "valid_start": day(valid_dates.min()), "valid_end": day(valid_dates.max()),
            "calendar_end": day(sessions.max()),
            "calendar_coverage_limited": bool(sessions.empty or sessions[-1] < cutoff),
            "missing_codes": sorted(requested - set(frame["stock_code"])) if requested is not None else [],
        },
        "gaps": {
            "missing_sessions": len(result) - len(frame),
            "invalid_source_rows": int((~valid).sum()),
            "known": known_gaps,
        },
        "listing": listing,
        "dataset_pins": {role: dataset.pin() for role, dataset in datasets.items()},
    }
    return result
