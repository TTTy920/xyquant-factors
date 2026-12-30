"""Strict local, point-in-time inputs for factor-change."""
from __future__ import annotations

import calendar as civil_calendar
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import stat
import sys

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from shared.factor_lab_data.factor_loader import FactorSourceSpec, iter_factor_chunks
from shared.factor_lab_data.universe_snapshots import ingest_mcp_index_pages
from shared.candidate_evidence import candidate_matrix, checked_evidence, observation_bundle, verified_text
from shared.security_scope import DEFAULT, check_upstream, contains, resolve_scope

CODE = re.compile(r"[0-9]{6}\.(?:SH|SZ|BJ)")
TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,119}")
METRICS = frozenset("delta directed_delta change_rate directed_change_rate acceleration streak breakout anomaly_z rank_delta rank_pct_delta fixed_rank_pct_delta pool_residual industry_rank_delta industry_rank_pct_delta fixed_industry_rank_pct_delta industry_pool_residual".split())


class ContractError(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise ContractError(message)


def tag(value, label):
    require(isinstance(value, str) and TAG.fullmatch(value), f"{label} 必须是简短来源/版本标识（非 URL）")
    return value


def date(value):
    require(isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value), "日期必须为 YYYY-MM-DD")
    return dt.date.fromisoformat(value).isoformat()


def month_end(value):
    y, m = map(int, value.split("-")[:2])
    return f"{y:04d}-{m:02d}-{civil_calendar.monthrange(y, m)[1]:02d}"


def keys(obj, allowed, needed, label):
    require(isinstance(obj, dict) and set(needed.split()) <= obj.keys() <= set(allowed.split()), f"{label} 字段缺失或未知")


def local(root, value):
    require(isinstance(value, (str, Path)), "路径格式不合法")
    path = Path(value)
    if not path.is_absolute():
        path = root / path
    require(path.is_absolute() and path.is_relative_to(root) and ".." not in path.parts, "路径必须位于项目内且不允许 ..")
    for node in (path, *path.parents):
        if node == root:
            break
        require(not node.is_reserved() and not any(c in node.name for c in ':*?"<>|') and not node.name.endswith((" ", ".")), "拒绝 Windows 特殊路径")
        try:
            mode = node.lstat()
        except FileNotFoundError:
            continue
        require(not stat.S_ISLNK(mode.st_mode) and not (getattr(mode, "st_file_attributes", 0) & 0x400), "拒绝符号链接和重解析点")
        require(not stat.S_ISREG(mode.st_mode) or mode.st_nlink == 1, "拒绝硬链接")
    return path


def sha(path):
    with path.open("rb") as stream:
        h = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
        return h.hexdigest()


def decode_json(text):
    def pairs(items):
        result = dict(items)
        require(len(result) == len(items), "JSON 含重复键")
        return result
    return json.loads(text, object_pairs_hook=pairs)


def read_json(path):
    return decode_json(path.read_text(encoding="utf-8-sig"))


def finite(value):
    return type(value) in (int, float) and np.isfinite(value)


def config(obj):
    keys(obj, "start end as_of mode lookback_start calendar pool industry filter factors factor_sources rules security_scope", "start end as_of mode calendar pool factors factor_sources rules", "配置")
    resolve_scope(obj)
    a, b, cutoff = (date(obj[k]) for k in ("start", "end", "as_of"))
    require(a <= b <= cutoff, "需 start <= end <= as_of")
    if "lookback_start" in obj:
        require(date(obj["lookback_start"]) <= a, "lookback_start 不可晚于请求开始")
    require(obj["mode"] in ("daily", "snapshot"), "mode 必须 daily 或 snapshot")
    require(isinstance(obj["factors"], dict) and 1 <= len(obj["factors"]) <= 30, "需 1 到 30 个因子")
    for fid, spec in obj["factors"].items():
        tag(fid, "因子")
        keys(spec, "direction unit trailing raw_scale", "direction unit trailing", "因子定义")
        require("raw_scale" not in spec or (spec["unit"] is None and spec["raw_scale"] == "as_reported"), "raw_scale=as_reported 仅限未知单位且确认原尺度一致")
        require(spec["direction"] in ("higher", "lower"), "direction 必须 higher 或 lower")
        require(spec["unit"] is None or isinstance(spec["unit"], str) and re.fullmatch(r"[\w%./^ -]{1,40}", spec["unit"]), "unit 应为明确单位或 null")
        require(type(spec["trailing"]) is int and 2 <= spec["trailing"] <= 252, "trailing 必须为 2 到 252 个窗口节点")
    require(isinstance(obj["factor_sources"], list) and obj["factor_sources"], "缺因子来源")
    for spec in obj["factor_sources"]:
        keys(spec, "path source version sha256 point_in_time factor", "path source version point_in_time", "因子来源")
        require(type(spec["point_in_time"]) is bool, "因子源须明确声明点时可见或仅属历史观察")
        if "factor" in spec:
            require(spec["factor"] in obj["factors"], "单因子 Parquet 声明不匹配")
    require(isinstance(obj["rules"], list) and obj["rules"], "至少需要一条逐日条件")
    labels = set()
    for r in obj["rules"]:
        keys(r, "id factor window periods metric op value", "id factor window periods metric op value", "条件")
        tag(r["id"], "规则 id")
        require(r["id"] not in labels and r["factor"] in obj["factors"] and r["metric"] in METRICS, "规则 ID 重复或因子/指标未知")
        labels.add(r["id"])
        require(r["window"] in ("trading", "month_end") and type(r["periods"]) is int and 1 <= r["periods"] <= 252, "窗口必须 trading/month_end、周期 1 到 252")
        require(r["op"] in (">", ">=", "<", "<=", "==", "!="), "比较符无效")
        require(finite(r["value"]), "条件阈值必须为有限数值")
        definition = obj["factors"][r["factor"]]
        if definition["unit"] is None:
            bare_delta = definition.get("raw_scale") == "as_reported" and r["metric"] == "delta"
            require("rank" in r["metric"] or "residual" in r["metric"] or bare_delta, "单位未知仅允许秩指标，或显式确认原尺度一致后使用原值差 delta")
        if r["metric"].startswith("industry_") or r["metric"].startswith("fixed_industry_"):
            require(obj.get("industry") is not None, "行业排名条件必须提供点时行业数据")
    return obj


def provenance(root, spec):
    path = local(root, spec["path"])
    require(path.is_file(), "输入文件不存在")
    record = {k: tag(spec[k], k) for k in ("source", "version")}
    record["sha256"] = sha(path)
    if "sha256" in spec:
        require(spec["sha256"] == record["sha256"], "输入 SHA256 不一致")
    return path, record


def as_dates(values):
    if pd.api.types.is_datetime64_any_dtype(values):
        require(values.dt.tz is None and values.notna().all() and (values == values.dt.normalize()).all(), "日期含时间或为空")
        values = values.dt.strftime("%Y-%m-%d")
    return values.map(date)


def checked_keys(frame):
    frame["date"] = as_dates(frame["date"])
    require(frame["stock_code"].astype(str).str.fullmatch(CODE).all(), "股票代码须为 6 位附 SH/SZ/BJ 后缀")
    return frame


def table(path, columns, start=None, end=None):
    if path.suffix.lower() == ".csv":
        return pd.read_csv(path, encoding="utf-8-sig", dtype=str, keep_default_na=False, usecols=columns)
    require(path.suffix.lower() == ".parquet", "表格仅接受 CSV/Parquet")
    filters = None
    dtype = pq.read_schema(path).field("date").type
    if start and end and (str(dtype) in ("string", "large_string") or str(dtype).startswith(("date", "timestamp"))):
        def scalar(x):
            if str(dtype).startswith("timestamp"):
                return dt.datetime.fromisoformat(x)
            if str(dtype).startswith("date"):
                return dt.date.fromisoformat(x)
            return x
        filters = [("date", ">=", scalar(start)), ("date", "<=", scalar(end))]
    return pd.read_parquet(path, columns=columns, filters=filters)


def load_calendar(root, spec):
    keys(spec, "path source version sha256 coverage_end", "path source version coverage_end", "交易日历")
    path, record = provenance(root, spec)
    limit = date(spec["coverage_end"])
    axis = as_dates(table(path, ["date"])["date"]).tolist()
    require(axis and axis == sorted(set(axis)) and axis[-1] <= limit, "日历必须唯一升序且不得晚于 coverage_end")
    return axis, {**record, "coverage_start": axis[0], "coverage_end": limit}


def load_panel(root, specs, factors, dates, scratch):
    parts, records, checked_factors = [], [], set(factors)
    count = 0
    axis = set(dates)
    for spec in specs:
        path, record = provenance(root, spec)
        record["point_in_time"] = spec["point_in_time"]
        seen = set()
        if path.suffix.lower() == ".csv":
            require("factor" not in spec, "长表 CSV 不可另声明 factor")
            frame = pd.read_csv(path, encoding="utf-8-sig", dtype=str, keep_default_na=False)
            require({"date", "stock_code", "factor", "value"} <= set(frame), "因子长表字段缺失")
            frame = checked_keys(frame)
            frame = frame[frame.date.between(dates[0], dates[-1]) & frame.factor.isin(checked_factors)].copy()
            if "available_date" in frame:
                known = as_dates(frame.available_date)
                require((known <= frame.date).all(), "因子长表含观测日以后才可得的数据")
            require(frame.date.isin(axis).all(), "因子长表日期不在交易日历")
            raw = frame.value
            frame["value"] = pd.to_numeric(raw, errors="coerce")
            require((frame.value.notna() | raw.isin(["", "NaN", "nan"])).all(), "因子值含非数值文本")
            chunks = [frame[["date", "stock_code", "factor", "value"]]]
        else:
            require(path.suffix.lower() in (".zip", ".parquet"), "因子源仅支持 CSV、Parquet 或因子导出 ZIP")
            require(("factor" in spec) == (path.suffix.lower() == ".parquet"), "单因子 Parquet 必须声明 factor，ZIP 不能声明")
            source = FactorSourceSpec(path, (spec["factor"],) if "factor" in spec else ())
            chunks = iter_factor_chunks([source], factors=list(factors), start=dates[0], end=dates[-1], scratch_dir=scratch)
        for frame in chunks:
            require(frame.date.isin(axis).all(), "因子日期不在交易日历")
            seen.update(frame.factor.unique())
            count += len(frame)
            require(count <= 5_000_000, "因子记录超过 500 万；请分段运行，并保留每段回看")
            parts.append(frame)
        records.append({**record, "factors": sorted(seen)})
    frame = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=["date", "stock_code", "factor", "value"])
    require(not frame.duplicated(["date", "stock_code", "factor"]).any(), "因子长表存在重复键（请消除重叠分片）")
    frame["value"] = pd.to_numeric(frame.value).replace([np.inf, -np.inf], np.nan)
    return frame, records


def load_reference(root, spec, dates, kind):
    if kind == "pool":
        keys(spec, "type path source version sha256 point_in_time index_code visibility", "type source version", "原比较池")
        visibility = spec.get("visibility", "private-local")
        require(visibility in ("public", "private-local"), "原比较池可见性必须为 public 或 private-local")
        require(spec["type"] in ("observed", "daily", "index"), "原比较池仅支持 observed / daily / index")
        if spec["type"] == "observed":
            require(spec.keys() <= {"type", "source", "version", "visibility"}, "observed 比较池不读静态名单")
            return None, {"type": "observed", "source": tag(spec["source"], "source"), "version": tag(spec["version"], "version"), "visibility": visibility}
        if spec["type"] == "index":
            require("index_code" in spec and "path" in spec and type(spec.get("point_in_time")) is bool, "指数池缺路径、指数代码或点时声明")
            path, record = provenance(root, spec)
            series = ingest_mcp_index_pages(read_json(path), index_name_or_code=spec["index_code"], expected_version=record["version"])
            require(series.available_index_dates, "指数池缺独立快照日期轴")
            chosen, groups = {}, {}
            for d in dates:
                known = [s for s in series.available_index_dates if s <= d]
                snapshot, members = series.snapshot_as_of(d)
                require(bool(known) and snapshot == known[-1] and bool(members), "缺最新可用历史成分快照；拒绝静态或未来名单回填")
                chosen[d], groups[d] = snapshot, set(members)
            return groups, {**record, "type": "index", "index_code": series.index_code, "snapshot_dates": chosen, "point_in_time": spec["point_in_time"], "visibility": visibility}
        require("index_code" not in spec, "逐日表不声明 index_code")
        column, earliest = "listed", dates[0]
    else:
        keys(spec, "path source version sha256 point_in_time max_age_days", "path source version point_in_time max_age_days", "行业")
        age = spec["max_age_days"]
        require(type(age) is int and 0 <= age <= 366, "行业 max_age_days 必须为 0 到 366")
        column, earliest = "industry", (dt.date.fromisoformat(dates[0]) - dt.timedelta(days=age)).isoformat()
    require(type(spec.get("point_in_time")) is bool and "path" in spec, "比较池/行业须明确声明点时可见或历史观察")
    path, record = provenance(root, spec)
    record["point_in_time"] = spec["point_in_time"]
    frame = checked_keys(table(path, ["date", "stock_code", column], earliest, dates[-1]))
    frame = frame[frame.date.between(earliest, dates[-1])].copy()
    require(not frame.duplicated(["date", "stock_code"]).any(), "参考表含重复日期股票键")
    if kind == "pool":
        v = frame.listed.replace("", np.nan)
        v = pd.to_numeric(v, errors="raise")
        require(v.dropna().isin([0, 1]).all(), "listed 仅允许 1/0/缺失")
        require(set(dates) <= set(frame.date) and frame.date.isin(dates).all(), "逐日比较池必须覆盖每个读取交易日，禁止回填")
        return {d: set(g.loc[g.listed == 1, "stock_code"]) for d, g in frame.assign(listed=v).groupby("date")}, {**record, "type": "daily", "unknown_listed_rows": int(v.isna().sum()), "visibility": visibility}
    # Latest whole snapshot, not per-code carry forward: an absent code is unknown.
    frame["industry"] = frame.industry.replace(["", "0", 0], np.nan).astype("string")
    require((~frame.industry.dropna().str.match(r"\s*[=+\-@]|.*[\x00-\x1f]")).all(), "行业标签包含不安全的表格文本")
    snapshots = {d: g.set_index("stock_code").industry.dropna().to_dict() for d, g in frame.groupby("date")}
    out, used, last = {}, {}, None
    axis = iter(sorted(snapshots))
    nxt = next(axis, None)
    for d in dates:
        while nxt is not None and nxt <= d:
            last, nxt = nxt, next(axis, None)
        use = last if last and (dt.date.fromisoformat(d) - dt.date.fromisoformat(last)).days <= age else None
        out[d], used[d] = snapshots.get(use, {}), use
    return out, {**record, "max_age_days": age, "snapshot_dates": used}


def load_filter(root, spec, dates, asof, scope=DEFAULT, explicit_scope=False):
    keys(spec, "path source version allow_observational", "path source version", "候选过滤")
    require(type(spec.get("allow_observational", False)) is bool, "allow_observational 必须为布尔值")
    folder = local(root, spec["path"])
    mp, cp = local(root, folder / "metadata.json"), local(root, folder / "candidates.csv")
    meta_bytes = mp.read_bytes()
    meta = decode_json(meta_bytes.decode("utf-8-sig"))
    try:
        scope_check = check_upstream(meta, scope, explicit_scope)
    except ValueError as exc:
        raise ContractError(str(exc)) from exc
    source, version = tag(spec["source"], "source"), tag(spec["version"], "version")
    require(meta.get("source", meta.get("skill")) == source and meta.get("version") == version, "候选来源或版本与预期不同")
    require(meta.get("schema") == "xyquant-candidates-v1" or meta.get("schema_version") == 1, "候选契约版本未识别")
    cutoff = date(meta.get("as_of"))
    require(cutoff <= asof, "候选截止日晚于本次 as_of")
    try:
        pit = observation_bundle(meta, spec.get("allow_observational", False))
    except ValueError as exc:
        raise ContractError(str(exc)) from exc
    axis = meta.get("date_axis")
    mode = meta.get("mode")
    require(isinstance(axis, list) and axis and [date(d) for d in axis] == sorted(set(axis)), "候选日期轴缺失或无序")
    bounds = meta.get("date_range", {})
    first, last = date(meta.get("start", bounds.get("start"))), date(meta.get("end", bounds.get("end")))
    require(first <= axis[0] <= axis[-1] <= last <= cutoff, "候选日期范围或截止日矛盾")
    require(not bounds or (first, last) == (bounds.get("start"), bounds.get("end")), "候选日期范围表示不一致")
    require(mode in ("daily", "snapshot") and (mode != "snapshot" or len(axis) == 1), "候选模式或快照日期轴不合法")
    require(set(dates) <= set(axis) and (mode != "snapshot" or list(dates) == axis), "候选未覆盖所需日期；快照只可同日使用")
    path = lambda name: local(root, folder / name)
    try:
        body = verified_text(meta, "candidates.csv", path)
        require(body is not None, "候选 SHA256 缺失或校验失败")
        rows = candidate_matrix(body, set(axis), lambda c: CODE.fullmatch(c) and contains(c, scope))
    except ValueError as exc:
        raise ContractError(str(exc)) from exc
    declared = meta["files"]["candidates.csv"]
    digest = declared.get("sha256") if isinstance(declared, dict) else declared
    groups = {d: set() for d in axis}
    for (d, c), (picked, _) in rows.items():
        if picked:
            groups[d].add(c)
    pool = meta.get("original_pool", {})
    public = meta.get("visibility") in ("authorized-use-only", "public") and not pool.get("private") and pool.get("visibility", "public") == "public" and pool.get("kind", pool.get("type")) not in (None, "watchlist", "private")
    try:
        audit, _ = checked_evidence(meta, source, scope, rows, path, dates)
        if not public:
            audit = None
        elif audit is not None:
            audit["stages"] = audit["stages"][-1:]
    except ValueError as exc:
        raise ContractError("上游规则或脱敏审计不合法或与候选证据不一致") from exc
    return {d: groups.get(d, set()) for d in dates}, {"source": source, "version": version, "as_of": cutoff, "mode": mode, "candidates_sha256": digest, "metadata_sha256": hashlib.sha256(meta_bytes).hexdigest(), "point_in_time": pit, "visibility": "authorized-use-only" if public else "private-local", "scope_validation": scope_check, "candidate_audit": audit}
