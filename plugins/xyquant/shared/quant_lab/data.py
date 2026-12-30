"""Local data sources, bounded reads and point-in-time input validation."""

from copy import deepcopy
import os
from pathlib import Path
import stat
import sys

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

# The RC10 selection engine uses relative imports within the shared namespace.
PLUGIN_ROOT = Path(__file__).resolve().parents[2]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from shared import factor_lab_data as legacy


SCHEMAS = {
    "prices": ("date", "stock_code", "adj_close", "listed"),
    "factors": ("date", "stock_code", "factor", "value", "available_date"),
    "calendar": ("date",),
    "universe": ("date", "stock_code"),
    "universe_status": ("date", "known"),
    "selections": ("date", "stock_code"),
    "selection_status": ("date", "known"),
    "industries": ("date", "stock_code", "industry"),
    "exposures": ("date", "stock_code"),
    "benchmark": ("date", "adj_close"),
    "availability": ("date", "stock_code", "factor", "available_date"),
}


def date_param(value):
    return pd.Timestamp(legacy.iso_date(value))


def required_table(inputs, name):
    try:
        frame = inputs[name]
    except KeyError as exc:
        raise ValueError(f"Missing input table: {name}") from exc
    if not isinstance(frame, pd.DataFrame) or not frame.columns.is_unique:
        raise ValueError(f"{name} must be a DataFrame with unique column names")
    missing = set(SCHEMAS[name]).difference(frame.columns)
    if missing:
        raise ValueError(f"{name} missing columns: {sorted(missing)}")
    return frame


def _dates(values, *, nullable=False):
    parsed = pd.to_datetime(values, errors="raise")
    if (parsed.dt.tz is not None or (not nullable and parsed.isna().any())
            or parsed.dropna().ne(parsed.dropna().dt.normalize()).any()):
        raise ValueError("Expected timezone-free dates at midnight")
    return parsed.astype("datetime64[ns]")


def _flag(series, name):
    clean = series.replace({"true": True, "false": False, "True": True, "False": False,
                            "1": True, "0": False})
    if not clean.dropna().isin([True, False]).all():
        raise ValueError(f"Invalid {name} flag")
    return clean.astype("boolean")


def normalize_table(frame, name, cutoff, *, start=None, codes=None, check_duplicates=True):
    frame = required_table({name: frame}, name)
    dates = _dates(frame["date"])
    keep = dates.le(cutoff)
    if start is not None:
        keep &= dates.ge(start)
    out = frame.loc[keep].copy()
    out["date"] = dates.loc[keep]
    keys = ["date"]
    if "stock_code" in SCHEMAS[name]:
        keys.append("stock_code")
        raw_codes = out["stock_code"].astype("string").str.strip().str.upper()
        if raw_codes.str.fullmatch(r"\d{6}\.(SH|SZ|BJ)").fillna(False).all():
            out["stock_code"] = raw_codes.astype(str)
        else:
            out["stock_code"] = out["stock_code"].map(legacy.normalize_code)
        if codes is not None:
            out = out[out["stock_code"].isin(codes)].copy()
    if "factor" in SCHEMAS[name]:
        keys.append("factor")
        for factor in out["factor"].unique():
            legacy.validate_factor_id(factor)
        out["available_date"] = _dates(out["available_date"], nullable=True)
    for col in ("listed", "in_universe", "known", "buy", "sell", "delisted"):
        if col in out:
            out[col] = _flag(out[col], col)
    for col in ("adj_close", "value", "adj_open", "adj_vwap", "settlement", "float_cap"):
        if col in out:
            values = pd.to_numeric(out[col], errors="raise").astype(float)
            out[col] = values.where(np.isfinite(values))
    if check_duplicates:
        if name == "factors":
            return out.sort_values([*keys, "available_date"]).reset_index(drop=True)
        return _unique(out, keys, name)
    return out


def _unique(frame, keys, name):
    if frame.duplicated(keys).any():
        raise ValueError(f"{name} contains duplicate ({', '.join(keys)}) keys")
    return frame.sort_values(keys).reset_index(drop=True)


FACTOR_KEYS = ["date", "stock_code", "factor"]


def _latest_visible(out):
    visible = out.loc[out["available_date"].le(out["date"])]
    revision_keys = [*FACTOR_KEYS, "available_date"]
    visible = visible.drop_duplicates([*revision_keys, "value"])
    if visible.duplicated(revision_keys).any():
        raise ValueError("Conflicting factor values at the same visible available_date")
    return visible.sort_values(revision_keys).drop_duplicates(FACTOR_KEYS, keep="last")


def visible_factors(frame, cutoff, *, start=None):
    """Resolve revisions independently at each signal date, after visibility filtering."""
    raw = required_table({"factors": frame}, "factors")
    date = _dates(raw["date"])
    disclosure = _dates(raw["available_date"], nullable=True)
    keep = date.le(cutoff) & disclosure.le(date)
    if start is not None:
        keep &= date.ge(start)
    return _latest_visible(normalize_table(raw.loc[keep], "factors", cutoff, start=start))


def decision_factors(frame, cutoff, *, start=None):
    """Translate decision-date factor values to the RC10 long-table contract."""
    return visible_factors(frame, cutoff, start=start).drop(columns="available_date")


def listed_universe(prices, universe):
    """Intersect a dated membership table with confirmed listings on that session."""
    members = universe
    if "in_universe" in members:
        members = members[members["in_universe"].fillna(False)]
    actual = prices.loc[prices["listed"].fillna(False), ["date", "stock_code"]]
    return members[["date", "stock_code"]].merge(actual, on=["date", "stock_code"])


def _local_path(project, value):
    path = (project / value).resolve()
    if not path.is_relative_to(project):
        raise ValueError("Source path must stay within sources.project")
    return path


def _file(project, descriptor):
    item = {"path": descriptor} if isinstance(descriptor, str) else descriptor
    path = _local_path(project, item["path"])
    digest = legacy.sha256_file(path)
    if item.get("sha256") is not None and legacy.validate_sha256(item["sha256"]) != digest:
        raise ValueError(f"Source SHA-256 mismatch: {path.name}")
    return path, digest


def _local_table(project, descriptor, name, cutoff, start, codes, limits, *, strict=False):
    path, digest = _file(project, descriptor)
    size = limits["batch_size"]
    if path.suffix.lower() == ".csv":
        batches = pd.read_csv(path, dtype={"stock_code": "string", "factor": "string"},
                              chunksize=size, encoding="utf-8-sig")
    elif path.suffix.lower() == ".parquet":
        parquet = pq.ParquetFile(path)
        missing = set(SCHEMAS[name]) - set(parquet.schema_arrow.names)
        if missing:
            raise ValueError(f"{name} missing columns: {sorted(missing)}")
        groups = None if strict else legacy.prune_parquet_row_groups(
            parquet, "date", start=None if start is None else start.date().isoformat(),
            end=cutoff.date().isoformat(),
        )
        batches = (batch.to_pandas(ignore_metadata=True)
                   for batch in parquet.iter_batches(batch_size=size, row_groups=groups))
    else:
        raise ValueError(f"{name}: expected local CSV or parquet")
    frames, rows, memory = [], 0, 0
    empty = pd.DataFrame(columns=SCHEMAS[name])
    for batch in batches:
        if strict:
            dates = _dates(required_table({name: batch}, name)["date"])
            if (dates.lt(start) | dates.gt(cutoff)).any():
                raise ValueError(f"{name} file spans partitions; split it into standalone dated files")
        part = normalize_table(batch, name, cutoff, start=start, codes=codes, check_duplicates=False)
        empty = part.iloc[:0].copy()
        if not part.empty:
            rows += len(part)
            memory += part.memory_usage(deep=True).sum()
            if rows > limits["max_rows"] or memory > limits["max_memory_mb"] * 1024**2:
                raise ValueError(f"{name} retained rows exceed the configured local read budget")
            frames.append(part)
    table = pd.concat(frames, ignore_index=True) if frames else empty
    return normalize_table(table, name, cutoff), {"origin": "local_file", "sha256": digest}


def _exports(project, settings, cutoff, start, codes, scratch, limits):
    descriptors = settings.get("exports", [])
    job_ids = settings.get("cache_job_ids", [])
    if not descriptors and not job_ids:
        raise ValueError("factors requires exports or cache_job_ids")
    sources, manifest = [], []
    for item in descriptors:
        path, digest = _file(project, item)
        options = item if isinstance(item, dict) else {}
        sources.append(legacy.FactorSourceSpec(path, factors=tuple(options.get("factors", ())),
                                               columns=options.get("columns")))
        manifest.append({"origin": "local_export", "sha256": digest})
    local_cache = ({export.job_id: export for export in legacy.discover_cached_exports(project, verify_sha256=False)}
                   if job_ids else {})
    for job in job_ids:
        if job not in local_cache:
            raise ValueError("Requested factor cache job has no ready local export and valid scope")
        cached = local_cache[job]
        _local_path(project, cached.path)
        if cached.codes and (codes is None or not set(codes).issubset(cached.codes)):
            raise ValueError("A code-scoped factor cache requires explicit matching sources.codes")
        sources.append(legacy.FactorSourceSpec(cached.path, factors=cached.factors, sha256=cached.sha256,
                                               start=cached.start, end=cached.end))
        manifest.append({"origin": "verified_cache", "sha256": cached.sha256,
                         "version": cached.data_version, "start": cached.start, "end": cached.end})
    if any(source.path.suffix.lower() == ".zip" for source in sources):
        if scratch is None or not scratch.is_dir():
            raise ValueError("Local ZIP loading requires an existing sources.scratch_dir within project")
    loaded = legacy.load_factor_long(
        sources, factors=settings.get("names"), codes=codes, scratch_dir=scratch,
        start=start.date().isoformat() if start is not None else None,
        end=cutoff.date().isoformat(), **limits,
    )
    loaded["available_date"] = pd.NaT
    sidecar = settings.get("availability")
    if sidecar is not None:
        availability, receipt = _local_table(project, sidecar, "availability", cutoff, start, codes, limits)
        keys = ["date", "stock_code", "factor"]
        loaded["date"] = _dates(loaded["date"])
        loaded = loaded.drop(columns="available_date").merge(
            availability[[*keys, "available_date"]], on=keys, how="left", validate="one_to_one",
        )
        manifest.append(receipt)
    return normalize_table(loaded, "factors", cutoff), manifest


def _audit(tables, cutoff):
    rows = []
    factors = tables.get("factors")
    universe = tables.get("universe")
    if factors is not None:
        for name, frame in factors.groupby("factor", sort=True):
            available = frame["available_date"]
            audit = {"table": "factors", "factor": name, "rows": len(frame),
                     "missing_value": int(frame["value"].isna().sum()),
                     "unknown_availability": int(available.isna().sum()),
                     "disclosed_after_observation": int(available.gt(frame["date"]).sum()),
                     "disclosed_after_as_of": int(available.gt(cutoff).sum())}
            if universe is not None:
                keys = ["date", "stock_code"]
                matched = universe[keys].merge(frame[keys].drop_duplicates(), on=keys, validate="one_to_one")
                same_day = frame.loc[available.le(frame["date"]) & frame["value"].notna(), keys]
                usable = universe[keys].merge(same_day.drop_duplicates(), on=keys, validate="one_to_one")
                audit.update(pool_rows=len(universe), absent_pool_rows=len(universe) - len(matched),
                             unusable_pool_rows=len(universe) - len(usable))
            rows.append(audit)
    prices = tables.get("prices")
    if prices is not None:
        rows.append({"table": "prices", "rows": len(prices),
                     "missing_value": int((prices["adj_close"].isna() | prices["adj_close"].le(0)).sum()),
                     "unknown_listing": int(prices["listed"].isna().sum())})
    calendar = tables.get("calendar")
    if calendar is not None and universe is not None:
        rows.append({"table": "universe", "rows": len(universe),
                     "sessions_without_members": int((~calendar["date"].isin(universe["date"])).sum())})
    return rows


def load_inputs(spec, inputs):
    """Load standard long tables exclusively from explicit local sources or supplied frames."""
    return _load_inputs(spec, inputs)


def _load_inputs(spec, inputs, *, strict=False, calendar_start=None):
    cutoff = date_param(spec["as_of"])
    settings = spec.get("sources", {})
    project = Path(settings.get("project", ".")).resolve()
    start = date_param(settings["start"]) if "start" in settings else None
    if start is not None and start > cutoff:
        raise ValueError("sources.start exceeds as_of")
    codes = settings.get("codes")
    if codes is not None:
        codes = sorted({legacy.normalize_code(code) for code in codes})
        if not codes:
            raise ValueError("sources.codes must not be empty")
    limits = {key: settings.get(key, default) for key, default in (
        ("batch_size", legacy.DEFAULT_BATCH_SIZE), ("max_rows", legacy.DEFAULT_MAX_ROWS),
        ("max_memory_mb", legacy.DEFAULT_MAX_MEMORY_MB),
    )}
    if (any(type(limits[key]) is not int or limits[key] <= 0 for key in ("batch_size", "max_rows"))
            or type(limits["max_memory_mb"]) not in (int, float)
            or not np.isfinite(limits["max_memory_mb"]) or limits["max_memory_mb"] <= 0):
        raise ValueError("Invalid local read budget")
    warnings, provenance = [], {}
    tables = {name: normalize_table(inputs[name], name, cutoff, start=start, codes=codes)
              for name in SCHEMAS if name != "availability" and name in inputs}
    provenance.update({name: {"origin": "provided"} for name in tables})
    verify = settings.get("verify_sha256", True)
    if settings.get("market") == "managed":
        if start is None:
            raise ValueError("Managed market requires sources.start")
        if "prices" in tables or "calendar" in tables or "prices" in settings or "calendar" in settings:
            raise ValueError("Managed market conflicts with explicit prices or calendar")
        start_s, end_s = start.date().isoformat(), cutoff.date().isoformat()
        prices, bundle = legacy.load_market_long(
            project, start=start_s, end=end_s, codes=codes, verify_sha256=verify, **limits,
        )
        calendar, cal_receipt = legacy.load_calendar(project, start=start_s, end=end_s, verify_sha256=verify)
        tables["prices"] = normalize_table(prices, "prices", cutoff, start=start, codes=codes)
        tables["calendar"] = normalize_table(pd.DataFrame({"date": calendar}), "calendar", cutoff)
        provenance.update({"prices": {k: v.to_dict() for k, v in bundle.provenance.items()},
                           "calendar": cal_receipt.to_dict()})
        warnings.extend(bundle.known_gaps)

    special = {"universe": ("index_snapshot", "listed"), "factors": ("exports", "cache_job_ids"),
               "industries": ("managed",)}
    for name in SCHEMAS:
        if name not in settings or name == "availability":
            continue
        if name in tables:
            raise ValueError(f"{name} supplied twice")
        source = settings[name]
        if isinstance(source, dict) and any(key in source for key in special.get(name, ())):
            continue
        lower = calendar_start if name == "calendar" and calendar_start is not None else start
        tables[name], provenance[name] = _local_table(
            project, source, name, cutoff, lower, codes, limits, strict=strict,
        )

    factor_source = settings.get("factors")
    if isinstance(factor_source, dict) and ({"exports", "cache_job_ids"} & factor_source.keys()):
        scratch = _local_path(project, settings["scratch_dir"]) if "scratch_dir" in settings else None
        tables["factors"], export_receipts = _exports(
            project, factor_source, cutoff, start, codes, scratch, limits,
        )
        provenance["factors"] = {"origin": "local_exports", "files": export_receipts}
    universe_source = settings.get("universe")
    if isinstance(universe_source, dict) and "index_snapshot" in universe_source:
        path, digest = _file(project, universe_source["index_snapshot"])
        snapshots = legacy.ingest_mcp_index_pages(path, index_name_or_code=universe_source["index"])
        sessions = required_table(tables, "calendar")["date"].dt.strftime("%Y-%m-%d")
        universe, audit = snapshots.to_universe_dataframe(sessions, authorized_codes=codes)
        if audit["missing_snapshot_dates"]:
            warnings.append("Some sessions have no historical index snapshot at or before the session.")
        tables["universe"] = normalize_table(universe, "universe", cutoff)
        tables["universe_status"] = normalize_table(
            pd.DataFrame({"date": sessions, "known": ~sessions.isin(audit["missing_snapshot_dates"])}),
            "universe_status", cutoff,
        )
        provenance["universe"] = {"origin": "index_snapshot", "sha256": digest,
                                  "version": snapshots.data_version, "index": snapshots.index_code}
        provenance["universe_status"] = {"origin": "index_snapshot_coverage"}
    elif isinstance(universe_source, dict) and universe_source.get("listed") is True:
        prices = required_table(tables, "prices")
        tables["universe"] = prices.loc[prices["listed"].fillna(False), ["date", "stock_code"]].copy()
        provenance["universe"] = {"origin": "known_historical_listings"}
    industry_source = settings.get("industries")
    if isinstance(industry_source, dict) and industry_source.get("managed") is True:
        sessions = required_table(tables, "calendar")["date"].dt.strftime("%Y-%m-%d").tolist()
        if not sessions:
            raise ValueError("Managed industry classification requires a nonempty calendar")
        industry, receipts, notes = legacy.load_exposures_long(
            project, start=sessions[0], end=sessions[-1], target_dates=sessions, codes=codes,
            include_float_cap=False, verify_sha256=verify, **limits,
        )
        tables["industries"] = normalize_table(industry, "industries", cutoff)
        provenance["industries"] = {k: v.to_dict() for k, v in receipts.items()}
        warnings.extend(notes)

    if not tables:
        raise ValueError("No local input tables were supplied")
    if "universe" in tables:
        universe = tables["universe"]
        if "universe_status" not in tables:
            coverage = (universe.assign(known=universe["in_universe"].notna())
                        if "in_universe" in universe else universe.assign(known=True))
            tables["universe_status"] = coverage.groupby("date", as_index=False)["known"].all()
            provenance["universe_status"] = {"origin": "explicit_membership_coverage"}
        if "prices" in tables:
            tables["universe"] = listed_universe(tables["prices"], universe)
        elif "in_universe" in universe:
            tables["universe"] = universe[universe["in_universe"].fillna(False)].copy()
    factors = tables.get("factors")
    audit = _audit(tables, cutoff)
    if factors is not None:
        unknown = factors["available_date"].isna()
        future = factors["available_date"].gt(cutoff)
        if unknown.any():
            warnings.append("Factor observations with unknown disclosure dates have no usable value.")
        if future.any():
            warnings.append("Factor observations with disclosure dates after as_of have no usable value.")
        # A research signal may use old observations, including revisions first
        # published after the observation date. Keep their disclosure history so
        # each consumer can select the version visible at its own decision time.
        disclosed = factors.loc[~(unknown | future)]
        unresolved = factors.loc[unknown | future, FACTOR_KEYS].drop_duplicates()
        covered = pd.MultiIndex.from_frame(disclosed[FACTOR_KEYS])
        unresolved = unresolved.loc[~pd.MultiIndex.from_frame(unresolved).isin(covered)]
        masked = unresolved.assign(value=np.nan, available_date=pd.NaT)
        tables["factors"] = (pd.concat([disclosed, masked], ignore_index=True)
                             .sort_values([*FACTOR_KEYS, "available_date"]).reset_index(drop=True))
    manifest = {name: {**provenance[name], "rows": len(table),
                       "start": None if table.empty else table["date"].min().date().isoformat(),
                       "end": None if table.empty else table["date"].max().date().isoformat()}
                for name, table in tables.items()}
    return {"summary": {"as_of": spec["as_of"], "data_manifest": manifest, "missing_audit": audit},
            "tables": tables, "warnings": warnings}


def _partition_lexical_path(project, value):
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("Strict partitions require a nonempty local source path")
    path = Path(os.path.abspath(project / value))
    if not path.is_relative_to(project) or path == project:
        raise ValueError("Source path must stay within sources.project")
    return path


def _partition_learning_path(project, value):
    """Check learning paths without following a link into a declared test file."""
    source = project / value
    if not source.is_relative_to(project):
        raise ValueError("Source path must stay within sources.project")
    path = project
    for part in source.relative_to(project).parts:
        if part == "..":
            if path == project:
                raise ValueError("Source path must stay within sources.project")
            path = path.parent
            continue
        path /= part
        info = path.lstat()
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("Strict learning partitions cannot follow symbolic links or junctions")
    if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
        raise ValueError("Strict learning partition source file was reused via a hard link")
    return _local_path(project, value), info


def partition_loader(sources, *, split):
    """Build a callable which opens only the named period's independent local files."""
    periods = ("train", "validation", "test")
    controls = {"project", "partitions", "batch_size", "max_rows", "max_memory_mb"}
    if not isinstance(sources, dict) or set(sources) - controls:
        raise ValueError("Strict split requires a sources object with independent partitions")
    partitions = sources.get("partitions")
    if not isinstance(partitions, dict) or set(partitions) != set(periods):
        raise ValueError("Provide independent train, validation and test source mappings")
    project = Path(sources.get("project", ".")).resolve()
    if not isinstance(split, dict) or not set(periods).issubset(split):
        raise ValueError("split requires train, validation and test date intervals")
    bounds = {period: tuple(date_param(split[period][key]) for key in ("start", "end"))
              for period in periods}
    previous, paths = None, {}
    for period in periods:
        start, end = bounds[period]
        if start > end or (previous is not None and start <= previous):
            raise ValueError("Strict split intervals must be ordered and disjoint")
        previous = end
        tables = partitions[period]
        if not isinstance(tables, dict) or "calendar" not in tables:
            raise ValueError(f"{period} requires an independent calendar file")
        for name, descriptor in tables.items():
            if name not in SCHEMAS or name == "availability":
                raise ValueError(f"Unsupported strict partition table: {name}")
            item = {"path": descriptor} if isinstance(descriptor, str) else descriptor
            if not isinstance(item, dict) or "path" not in item or set(item) - {"path", "sha256"}:
                raise ValueError("Strict partitions accept independent CSV/Parquet files; split mixed sources first")
            path = _partition_lexical_path(project, item["path"])
            if path.suffix.lower() not in {".csv", ".parquet"}:
                raise ValueError("Strict partitions accept independent CSV/Parquet files; split mixed sources first")
            if path in paths:
                raise ValueError("A source file was reused; supply independent files for each partition table")
            paths[path] = (period, name)
            if "sha256" in item:
                legacy.validate_sha256(item["sha256"])
    partitions = deepcopy(partitions)
    limits = {key: sources[key] for key in controls - {"project", "partitions"} if key in sources}
    learning_identities = {}

    def load_period(period):
        if period not in bounds:
            raise ValueError("Unknown input partition")
        index = periods.index(period)
        start, end = bounds[period]
        calendar_start = bounds[periods[index - 1]][1] + pd.Timedelta(days=1) if index else start
        checked = {}
        owners = dict(paths)
        file_ids = dict(learning_identities)
        for name, descriptor in partitions[period].items():
            item = {"path": descriptor} if isinstance(descriptor, str) else descriptor
            owner = (period, name)
            if period == "test":
                path = _local_path(project, item["path"])
                info = path.stat()
            else:
                path, info = _partition_learning_path(project, item["path"])
            if path.suffix.lower() not in {".csv", ".parquet"}:
                raise ValueError("Strict partitions accept independent CSV/Parquet files; split mixed sources first")
            file_id = (info.st_dev, info.st_ino)
            if owners.get(path, owner) != owner or file_ids.get(file_id, owner) != owner:
                raise ValueError("A source file was reused; supply independent files for each partition table")
            owners[path] = owner
            if info.st_ino:
                file_ids[file_id] = owner
            checked[name] = {**item, "path": str(path)}
        settings = {**checked, **limits, "project": str(project),
                    "start": start.date().isoformat()}
        loaded = _load_inputs({"as_of": end.date().isoformat(), "sources": settings}, {},
                              strict=True, calendar_start=calendar_start)
        if period != "test":
            learning_identities.update(file_ids)
        return loaded

    return load_period
