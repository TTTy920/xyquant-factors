"""Read-only local data adapter for Quant Lab feature exploration."""

import hashlib
import json
from pathlib import Path
import re
import stat
from uuid import UUID
from zipfile import BadZipFile, ZipFile

import numpy as np
import pandas as pd
from pyarrow import ArrowException
from pyarrow.parquet import ParquetFile

if __package__ == "quant_lab.explore":
    from factor_lab_data.cache_store import resolve_managed_cache_record
    from factor_lab_data.contracts import DataContractError
    from factor_lab_data.factor_loader import sha256_file
    from factor_lab_data.market_loader import load_calendar, load_market_long
else:
    from ...factor_lab_data.cache_store import resolve_managed_cache_record
    from ...factor_lab_data.contracts import DataContractError
    from ...factor_lab_data.factor_loader import sha256_file
    from ...factor_lab_data.market_loader import load_calendar, load_market_long


KEY = ["date", "stock_code"]
FACTOR_KEY = [*KEY, "factor"]
MARKET_FIELDS = ("amount", "volume", "turnover_rate")
MARKET_DATASETS = ("adjusted-prices", "listed-history", "trading-calendar")
TABLE_COLUMNS = {
    "prices": [*KEY, "adj_close", "listed"],
    "market_fields": KEY,
    "factors": [*FACTOR_KEY, "value"],
    "calendar": ["date"],
    "universe": KEY,
}
HASH = re.compile(r"[a-f0-9]{64}")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}")


class InputError(ValueError):
    """A safe input error that can be shown in a report."""


def _within(project, value, *, directory=False):
    if not isinstance(value, (str, Path)) or not project:
        raise InputError("本地数据路径须指定 project。")
    path = Path(value)
    if path.drive and not path.is_absolute():
        raise InputError("拒绝盘符相对路径。")
    path = project / path
    if ".." in path.parts or not path.is_relative_to(project):
        raise InputError("本地数据路径超出项目范围。")
    if not path.resolve(strict=True).is_relative_to(project):
        raise InputError("本地数据路径超出项目范围。")
    for node in (path, *path.parents):
        info = node.lstat()
        want_directory = node != path or directory
        kind = stat.S_ISDIR if want_directory else stat.S_ISREG
        if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
                or not kind(info.st_mode)):
            raise InputError("本地数据路径包含链接或类型错误。")
    return path


def _project(config, inputs):
    candidate = inputs.get("project", config.get("project_root"))
    if candidate is None:
        return None
    if not isinstance(candidate, (str, Path)):
        raise InputError("project 必须为项目目录。")
    path = Path(candidate).absolute()
    project = _within(path, path, directory=True)
    if "project_root" in config:
        bound = Path(config["project_root"]).absolute()
        if not project.is_relative_to(bound):
            raise InputError("输入项目超出 project_root。")
    return project


def _dates(series, label, *, nullable=False):
    if len(series) and pd.api.types.infer_dtype(series, skipna=True) in {
        "integer", "floating", "mixed-integer", "mixed-integer-float"
    }:
        raise InputError(f"{label} 必须是日期。")
    try:
        converted = pd.to_datetime(series, errors="raise", format="mixed")
    except (ValueError, TypeError, OverflowError):
        raise InputError(f"{label} 含无效或混合时区日期。") from None
    if (not pd.api.types.is_datetime64_dtype(converted.dtype)
            or (converted.notna() & converted.ne(converted.dt.normalize())).any()
            or (not nullable and converted.isna().any())):
        raise InputError(f"{label} 须为无时区日级日期。")
    return converted.astype("datetime64[ns]")


def _normalize(frame, label, *, assumed_clock=False):
    required = TABLE_COLUMNS[label]
    if not frame.columns.is_unique or not set(required).issubset(frame.columns):
        raise InputError(f"{label} 缺少必要列或存在重复列。")
    optional = {
        "prices": MARKET_FIELDS, "market_fields": MARKET_FIELDS,
        "factors": ("available_date", "version", "revision"),
        "universe": ("available_date", "listed", "member", "is_member", "index_code", "version"),
        "calendar": (),
    }[label]
    cols = [*required, *(column for column in optional if column in frame)]
    result = frame.loc[:, cols].copy(deep=False)
    result["date"] = _dates(result["date"], f"{label}.date")
    if label == "factors" and (assumed_clock or "available_date" not in result):
        result["available_date"] = pd.NaT
    if "available_date" in result:
        result["available_date"] = _dates(result["available_date"], f"{label}.available_date", nullable=True)
    for column in ("stock_code", "factor", "index_code"):
        if column not in result:
            continue
        series = result[column]
        if len(series) and (series.isna().any() or pd.api.types.infer_dtype(series, skipna=True) != "string"
                            or series.str.strip().eq("").any()):
            raise InputError(f"{label}.{column} 须为非空字符串。")
    for column in ("adj_close", "listed", "amount", "volume", "turnover_rate", "value"):
        if column not in result:
            continue
        try:
            numbers = pd.to_numeric(result[column], errors="raise").astype("float64")
        except (ValueError, TypeError, OverflowError):
            raise InputError(f"{label}.{column} 须为数值或空值。") from None
        if np.isinf(numbers).any() or (column == "listed" and not numbers.dropna().isin([0, 1]).all()):
            raise InputError(f"{label}.{column} 含无效数值。")
        result[column] = numbers
    return result


def _json_sha(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _table_digest(frame):
    fingerprint = hashlib.sha256()
    fingerprint.update(_json_sha([(column, str(dtype)) for column, dtype in frame.dtypes.items()]).encode())
    for start in range(0, len(frame), 100_000):
        sums = pd.util.hash_pandas_object(frame.iloc[start:start + 100_000], index=False)
        fingerprint.update(sums.to_numpy(dtype="<u8").tobytes())
    return fingerprint.hexdigest()


def _local_table(inputs, project, name, sources, *, assumed_clock=False):
    value = inputs[name]
    if isinstance(value, pd.DataFrame):
        result = _normalize(value, name, assumed_clock=assumed_clock)
        sources[name] = {"kind": "memory", "sha256": _table_digest(result)}
        return result
    path = _within(project, value)
    ext = path.suffix.lower()
    if ext == ".parquet":
        frame = pd.read_parquet(path)
    elif ext == ".csv":
        frame = pd.read_csv(path, dtype={key: "string" for key in ("stock_code", "factor", "index_code")})
    else:
        raise InputError(f"{name} 仅接受 CSV 或 Parquet。")
    sources[name] = {"kind": ext[1:], "sha256": sha256_file(path)}
    return _normalize(frame, name, assumed_clock=assumed_clock)


def _rc16_market(config, project, sources):
    if project is None:
        raise InputError("RC16 底表须指定 project。")
    for dataset in MARKET_DATASETS:
        root = project / "xyquant-data/inputs/datasets" / dataset
        _within(project, root / "manifest.json")
    dates, _ = load_calendar(project, end=config["as_of"])
    previous = [day for day in dates if day < config["start_date"]]
    warmup_start = previous[max(0, len(previous) - 240)] if previous else config["start_date"]
    prices, bundle = load_market_long(
        project, start=warmup_start, end=config["as_of"], verify_sha256=True,
        max_rows=10_000_000, max_memory_mb=1536,
    )
    sources["market"] = {
        "kind": "rc16_flat", "versions": bundle.versions,
        "datasets": {name: item.to_dict() for name, item in bundle.provenance.items()},
    }
    calendar = pd.DataFrame({"date": pd.to_datetime([day for day in dates if day >= warmup_start])})
    return _normalize(prices, "prices"), calendar


def _read_export(source, factor, selected):
    with ParquetFile(source) as parquet:
        columns = parquet.schema_arrow.names
        if selected is not None and "factor" not in columns and factor not in selected:
            return None
        frame = parquet.read().to_pandas(ignore_metadata=True)
    if "factor" not in frame:
        frame["factor"] = factor
    frame = frame.rename(columns={"stock_cd": "stock_code", "alpha": "value"})
    if selected is not None:
        frame = frame.loc[frame["factor"].isin(selected)]
    return _normalize(frame, "factors")


def _received_scope(project, path, descriptor, digest):
    receipt_name = descriptor.get("receipt")
    if receipt_name is None:
        return None
    receipt_path = _within(project, receipt_name)
    if receipt_path.stat().st_size > 8192:
        raise InputError("接收回执超出允许大小。")
    receipt = json.loads(receipt_path.read_bytes())
    artifact = receipt["artifact"]
    relative = Path(artifact)
    if (relative.is_absolute() or relative.drive or len(relative.parts) != 5
            or relative.parts[:3] != ("xyquant-data", "mcp-cache", "factors")
            or not re.fullmatch(r"[a-f0-9]{32}", relative.parts[3])):
        raise InputError("接收回执的原生缓存路径无效。")
    request = receipt["request_id"]
    file_path = _within(project, receipt_path.parent / relative)
    if (file_path != path or receipt["sha256"] != digest or descriptor.get("sha256") != digest
            or type(receipt["bytes"]) is not int or receipt["bytes"] != path.stat().st_size
            or type(receipt["rows"]) is not int or receipt["rows"] <= 0
            or str(UUID(request)) != request):
        raise InputError("接收回执与导出文件不匹配。")
    fields = descriptor.get("request_factors")
    if (not isinstance(fields, list) or not fields or any(
        not isinstance(name, str) or not IDENTIFIER.fullmatch(name) for name in fields
    ) or len(set(fields)) != len(fields)):
        raise InputError("接收回执须附无敏授权请求因子清单。")
    return {"authorization": "verified_request_receipt", "factors": fields,
            "request_id": request, "bytes": receipt["bytes"], "rows": receipt["rows"]}


def _exports(config, inputs, project, sources):
    descriptors = inputs.get("factor_exports", [])
    if not isinstance(descriptors, list):
        raise InputError("factor_exports 须为列表。")
    frames, evidence = [], []
    for descriptor in descriptors:
        item = descriptor if isinstance(descriptor, dict) else {"path": descriptor}
        path = _within(project, item.get("path"))
        digest = sha256_file(path)
        if item.get("sha256", digest) != digest:
            raise InputError("因子导出 SHA-256 不符。")
        version = item.get("version")
        if version is not None and not (isinstance(version, str) and IDENTIFIER.fullmatch(version)):
            raise InputError("因子导出版本格式错误。")
        kind = "local_export"
        managed = None
        received = _received_scope(project, path, item, digest)
        if received is None:
            try:
                managed = resolve_managed_cache_record(
                    path, expected_sha256=digest, expected_version=version,
                    expected_account_scope=item.get("account_scope"),
                )
            except DataContractError:
                if (config.get("data_mode") != "historical_observation" or item.get("archive") is not True
                        or item.get("sha256") != digest):
                    raise InputError("RC16 缓存范围、版本或校验未通过。") from None
                kind = "hash_matched_archive"
        source_evidence = {"kind": kind, "sha256": digest, "version": version, "authorization": "unverified"}
        if received:
            source_evidence.update(received, kind="received_export")
        if managed:
            source_evidence.update(kind="rc16_cache", version=managed.data_version,
                                   authorization="recorded_scope", scope_kind=managed.scope_kind,
                                   coverage=[managed.start, managed.end], factors=list(managed.factors),
                                   scoped_stock_count=len(managed.codes) if managed.codes is not None else None)
        selected = item.get("factors")
        if selected is not None and (not isinstance(selected, list) or any(
            not isinstance(name, str) or not IDENTIFIER.fullmatch(name) for name in selected
        )):
            raise InputError("导出因子选择须为因子标识列表。")
        if selected is not None and managed and not set(selected).issubset(managed.factors):
            raise InputError("导出所选因子超出缓存记录范围。")
        if received and selected is not None and not set(selected).issubset(received["factors"]):
            raise InputError("导出所选因子超出接收回执请求范围。")
        if path.suffix.lower() == ".parquet":
            if received and len(received["factors"]) != 1:
                raise InputError("单因子回执必须只声明一个请求因子。")
            default_factor = received["factors"][0] if received else path.stem.split("_20", 1)[0]
            factor = item.get("factor", default_factor)
            if not isinstance(factor, str) or not IDENTIFIER.fullmatch(factor):
                raise InputError("单因子 Parquet 缺少有效因子标识。")
            if received:
                with ParquetFile(path) as parquet:
                    if factor != default_factor or parquet.metadata.num_rows != received["rows"]:
                        raise InputError("单因子导出的名称或物理行数与回执不一致。")
            candidate_frames = [_read_export(path, factor, selected)]
        elif path.suffix.lower() == ".zip":
            with ZipFile(path) as archive:
                members = [member for member in archive.infolist() if member.filename.endswith(".parquet")]
                names = [member.filename[:-8] for member in members]
                if not names or len(set(names)) != len(names) or any(
                    not IDENTIFIER.fullmatch(name) or ".." in name for name in names
                ):
                    raise InputError("因子 ZIP Parquet 成员名称无效或重复。")
                if selected is not None and not set(selected).issubset(names):
                    raise InputError("因子 ZIP 缺少明确请求的成员。")
                if managed and not set(managed.factors).issubset(names):
                    raise InputError("因子 ZIP 成员与缓存范围不符。")
                if received and set(names) != set(received["factors"]):
                    raise InputError("因子 ZIP 成员与接收回执请求清单不一致。")
                candidate_frames = []
                row_count = 0
                for factor, member in zip(names, members):
                    if stat.S_ISLNK(member.external_attr >> 16):
                        raise InputError("因子 ZIP 含链接成员。")
                    if selected is None or factor in selected:
                        with archive.open(member) as file:
                            frame = _read_export(file, factor, None)
                            if received and not frame["factor"].eq(factor).all():
                                raise InputError("因子 ZIP 行标识与授权成员不一致。")
                            candidate_frames.append(frame)
                            row_count += len(frame)
                    elif received:
                        with archive.open(member) as file, ParquetFile(file) as parquet:
                            row_count += parquet.metadata.num_rows
                if received and row_count != received["rows"]:
                    raise InputError("因子 ZIP 物理行数与接收回执不一致。")
        else:
            raise InputError("因子导出仅支持 Parquet 或 ZIP。")
        for frame in candidate_frames:
            if frame is None:
                continue
            if managed and not frame["factor"].isin(managed.factors).all():
                raise InputError("因子行超出缓存记录范围。")
            if received and not frame["factor"].isin(received["factors"]).all():
                raise InputError("因子行超出接收回执请求范围。")
            source_version = source_evidence["version"]
            if source_version is not None and "version" not in frame:
                frame["version"] = source_version
            frames.append(frame)
        evidence.append(source_evidence)
    if evidence:
        sources["factor_exports"] = evidence
    return frames


def _factor_data(config, inputs, project, sources, assumed_clock):
    frames = _exports(config, inputs, project, sources)
    if "factors" in inputs:
        frames.insert(0, _local_table(inputs, project, "factors", sources, assumed_clock=assumed_clock))
    if not frames:
        return pd.DataFrame({
            "date": pd.Series(dtype="datetime64[ns]"), "stock_code": pd.Series(dtype="string"),
            "factor": pd.Series(dtype="string"), "value": pd.Series(dtype="float64"),
            "available_date": pd.Series(dtype="datetime64[ns]"),
        })
    return pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0]


def _sha(value):
    return isinstance(value, str) and HASH.fullmatch(value) is not None


def _authorization(meta, inputs):
    raw = inputs.get("factor_metadata", meta.get("factor_metadata", {}))
    if isinstance(raw, dict):
        for item in raw.values():
            if isinstance(item, dict) and "carry_forward_max_days" in item:
                days = item["carry_forward_max_days"]
                if type(days) is not int or days < 0:
                    raise InputError("carry_forward_max_days 必须为非负整数。")
    attested = meta.get("authorization_verified") is True and _sha(meta.get("authorization_sha256"))
    authorized = meta.get("authorized_factors", [])
    if not attested or not isinstance(authorized, list):
        return [], {}
    ids = [name for name in authorized if isinstance(name, str) and IDENTIFIER.fullmatch(name)]
    result = {}
    if isinstance(raw, dict):
        for factor in ids:
            item = raw.get(factor)
            if not isinstance(item, dict) or item.get("authorized") is not True or item.get("verified") is not True:
                continue
            groups, category, version = (item.get(key) for key in ("groups", "category", "version"))
            if (isinstance(groups, list) and isinstance(category, str) and IDENTIFIER.fullmatch(category)
                    and isinstance(version, str) and IDENTIFIER.fullmatch(version)
                    and all(isinstance(group, str) and IDENTIFIER.fullmatch(group) for group in groups)):
                result[factor] = dict(authorized=True, verified=True, groups=list(groups),
                                      category=category, version=version)
                if "carry_forward_max_days" in item:
                    result[factor]["carry_forward_max_days"] = item["carry_forward_max_days"]
    return ids, result


def _strict_evidence(config, meta, factors, *, has_universe):
    required = {"market", "calendar", "listing"}
    if not factors.empty or config.get("base_conditions"):
        required.update(("disclosures", "revisions"))
    universe = config.get("universe")
    if has_universe or (isinstance(universe, dict) and universe.get("type") == "index"):
        required.add("universe")
    evidence = meta.get("pit_evidence")
    entries = {name: evidence[name] for name in sorted(required)
               if isinstance(evidence, dict) and _sha(evidence.get(name))}
    # Local JSON hashes are claims. This distribution has no independent PIT trust adapter.
    return entries, sorted(required)


def _coverage(frame):
    if frame.empty:
        return {"rows": 0, "first": None, "last": None}
    date = frame["date"]
    return {"rows": len(frame), "first": date.min().date().isoformat(), "last": date.max().date().isoformat()}


def _load(config, inputs):
    project = _project(config, inputs)
    meta = inputs.get("data_manifest", {})
    if not isinstance(meta, dict):
        raise InputError("data_manifest 须为对象。")
    sources, warnings = {}, []
    assumed_clock = meta.get("availability_basis") == "observation_date_assumed"
    history = config.get("data_mode", "strict_pit") == "historical_observation"
    market = inputs.get("market")
    if market == "rc16":
        if "prices" in inputs or "calendar" in inputs:
            raise InputError("RC16 底表与显式 prices/calendar 输入冲突。")
        prices, calendar = _rc16_market(config, project, sources)
    elif market is None:
        if "prices" not in inputs or "calendar" not in inputs:
            raise InputError("须提供 prices 和 calendar 或选用 RC16 底表。")
        prices = _local_table(inputs, project, "prices", sources)
        calendar = _local_table(inputs, project, "calendar", sources)
    else:
        raise InputError("market 仅支持 rc16。")
    if "market_fields" in inputs:
        fields = _local_table(inputs, project, "market_fields", sources)
        if not set(fields.columns).intersection(MARKET_FIELDS):
            raise InputError("market_fields 未提供受支持的量价字段。")
        if set(fields.columns).intersection(prices.columns) - set(KEY):
            raise InputError("market_fields 与 prices 含重叠指标。")
        prices = prices.merge(fields, on=KEY, how="outer", validate="1:1")
    factors = _factor_data(config, inputs, project, sources, assumed_clock)
    tables = dict(prices=prices, calendar=calendar, factors=factors)
    universe = _local_table(inputs, project, "universe", sources) if "universe" in inputs else None
    if universe is not None:
        tables["universe"] = universe
    pit_claims, missing_evidence = _strict_evidence(
        config, meta, factors, has_universe=universe is not None,
    )
    authorized, factor_metadata = _authorization(meta, inputs)
    receipts = [source for source in sources.get("factor_exports", [])
                if source["authorization"] == "verified_request_receipt"]
    package_factors = [factor for source in receipts for factor in source["factors"]]
    export_authorized = list(dict.fromkeys([*authorized, *package_factors]))
    version = meta.get("version")
    if version is not None and not (isinstance(version, str) and IDENTIFIER.fullmatch(version)):
        raise InputError("输入版本格式无效。")
    if version is None:
        version = sources.get("market", {}).get("versions", {}).get("adjusted-prices", "unversioned")
    start, end, cutoff = (pd.Timestamp(config[key]) for key in ("start_date", "end_date", "as_of"))
    cal_dates = calendar["date"]
    signal_days = cal_dates.loc[cal_dates.between(start, end)]
    first_signal = signal_days.min()
    warmup = int(cal_dates.lt(first_signal).sum())
    price_warmup = int(prices.loc[prices["date"].lt(first_signal) & prices["adj_close"].notna(), "date"].nunique())
    duplicates = {
        "prices": int(prices.duplicated(KEY).sum()),
        "calendar": int(cal_dates.duplicated().sum()),
        "factor_observation": int(factors.duplicated(FACTOR_KEY).sum()),
        "factor_availability": int(factors.duplicated([*FACTOR_KEY, "available_date"]).sum()),
    }
    required = {condition["factor"] for condition in config.get("base_conditions", [])}
    existing = factors["date"].between(start, end) if history else factors["date"].le(signal_days.max())
    observable = factors.loc[existing & factors["value"].notna()]
    timely = observable.loc[observable["available_date"].le(signal_days.max())]
    missing_base = sorted(required - set(observable["factor"]))
    unverified_base = sorted(required - set(timely["factor"]))
    gaps = {
        "market_missing": {name: int(prices[name].isna().sum()) if name in prices else None
                           for name in ("adj_close", "listed", *MARKET_FIELDS)},
        "factors_missing_value": int(factors["value"].isna().sum()),
        "factors_unknown_availability": int(factors["available_date"].isna().sum()),
        "factors_available_after_observation": int(factors["available_date"].gt(factors["date"]).sum()),
        "missing_base_factors": missing_base,
        "base_factors_without_timely_values": unverified_base,
        "signal_calendar_days": int(signal_days.nunique()),
        "calendar_warmup_sessions": warmup,
        "price_warmup_sessions_with_value": price_warmup,
        "calendar_sessions_after_end_through_as_of": int(cal_dates.loc[cal_dates.gt(end) & cal_dates.le(cutoff)].nunique()),
        "missing_pit_evidence": missing_evidence,
    }
    manifest = {
        "version": version, "pit_status": "historical_observation" if history else "unverified",
        "sources": sources, "coverage": {name: _coverage(frame) for name, frame in tables.items()},
        "gaps": gaps, "duplicates": duplicates, "pit_evidence": {}, "pit_evidence_declared": pit_claims,
        "authorized_factors": export_authorized,
        "authorization_status": "verified_request_receipt" if receipts else "attested" if authorized else "unverified",
        "availability_basis": "source_reported_or_unknown",
    }
    if authorized:
        manifest["authorization_sha256"] = meta["authorization_sha256"]
    manifest["version_fingerprint"] = _json_sha(manifest)
    if history:
        warnings.append("历史观察口径。归档快照的历史可得性和修订未经时点验证。")
    if assumed_clock:
        warnings.append("已移除由观察日假设生成的披露日，原披露时间保持未知。")
    if duplicates["factor_observation"]:
        warnings.append("存在重复因子观测键或多个时间版本，均保留供后续判断。")
    if duplicates["prices"] or duplicates["calendar"]:
        warnings.append("价格或日历含重复主键，无法确定交易时点或挂牌覆盖。")
    if gaps["factors_unknown_availability"] and not history:
        warnings.append("存在缺少真实披露日的因子行，严格时点下不得用于信号。")
    if not history:
        warnings.append("当前本地入口无独立可信时点证据适配器，用户填写的摘要仅记录为声明。")
    status = "ok"
    if (duplicates["prices"] or duplicates["calendar"] or signal_days.empty or missing_base
            or not history):
        status = "blocked"
        warnings.append("数据覆盖、唯一键或严格时点证据未通过。")
    return {**tables, "data_manifest": manifest, "factor_metadata": factor_metadata,
            "status": status, "warnings": warnings}


def load_inputs(config, state):
    """Normalize and audit local tables, without a download or global cache."""
    try:
        inputs = state.get("inputs")
        if not isinstance(inputs, dict):
            raise InputError("inputs 须为对象。")
        return _load(config, inputs)
    except InputError as error:
        message = str(error)
    except (ArrowException, BadZipFile, OSError, TypeError, ValueError, KeyError, OverflowError, RuntimeError):
        message = "本地数据、版本或列契约校验失败。"
    return {"status": "blocked", "warnings": [message],
            "data_manifest": {"version": "unresolved", "pit_status": "unverified"}}
