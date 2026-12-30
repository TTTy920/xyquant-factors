"""Local-only inputs with explicit observation and availability boundaries."""
from __future__ import annotations

from collections import defaultdict
import csv
from datetime import date
import json
from pathlib import Path
import re
import stat

import numpy as np
import pandas as pd

from shared.factor_lab_data import (
    DataContractError, FactorSourceSpec, ingest_mcp_index_pages, is_a_share, load_factor_long, sha256_file,
)
from shared.factor_lab_data.universe_snapshots import _collect_inline_pages
from shared.candidate_evidence import checked_evidence, observation_bundle
from shared.security_scope import check_upstream, contains, filter_frame
from similarity_engine import METHODS, OPS

CODE = re.compile(r"[0-9]{6}\.(?:SH|SZ|BJ)")
FACTOR = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,79}")
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
SHA = re.compile(r"[a-f0-9]{64}")
LONG_LIMIT = 2_000_000


class SimilarityInputError(ValueError):
    """Safe localized errors from explicit validation, never decoder content."""


class SimilarityScopeError(SimilarityInputError):
    """Raised when a managed cache fails scope, version, or integrity checks."""


def require(ok, msg):
    if not ok:
        raise SimilarityInputError(msg)


def match(rx, x):
    return isinstance(x, str) and rx.fullmatch(x) is not None


def iso(x):
    require(isinstance(x, str) and bool(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", x)), "日期必须为 YYYY-MM-DD")
    return date.fromisoformat(x).isoformat()


def code(x):
    require(match(CODE, x), "输入需要六位股票代码和 .SH/.SZ/.BJ 后缀")
    return x


def schema(obj, required, optional=()):
    require(isinstance(obj, dict) and set(required) <= obj.keys() <= set(required) | set(optional), "配置对象缺字段或含未知字段")
    return obj


def num(x, lo, hi):
    require(type(x) in (int, float) and lo <= x <= hi, "数值配置无效或超限")
    return float(x)


def integer(x, lo, hi):
    require(type(x) is int and lo <= x <= hi, "整数配置无效或超限")
    return x


def checked_path(root, path, *, new=False):
    """Project-relative paths only; reject any symlink/reparse component and hardlinked files."""
    require(isinstance(path, str) and path and not path.startswith(("/", "\\")) and ":" not in path, "路径必须在项目内且用相对路径")
    parts = path.replace("\\", "/").split("/")
    require(all(p not in ("", ".", "..") and p == p.rstrip(" .") for p in parts), "路径含不安全的分段")
    current = root
    for i, part in enumerate(parts):
        current = current / part
        try:
            entry = current.lstat()
        except FileNotFoundError:
            require(new and i == len(parts) - 1, "项目内输入或输出父目录不存在")
            return current
        require(not stat.S_ISLNK(entry.st_mode) and not (getattr(entry, "st_file_attributes", 0) & 0x400), "禁止符号链接或重解析点")
        if i < len(parts) - 1:
            require(stat.S_ISDIR(entry.st_mode), "路径父级必须是目录")
        else:
            require(not new and stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1, "输入必须是普通单链接文件，输出目录不得已存在")
    return current


def read_json(path):
    def pairs(entries):
        result = {}
        for key, val in entries:
            require(key not in result, "JSON 出现重复字段")
            result[key] = val
        return result
    require(path.stat().st_size <= 32 * 1024**2, "JSON 超过 32 MiB")
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=pairs)


def records(path, required, optional=()):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        fields = reader.fieldnames or []
        require(len(fields) == len(set(fields)) and set(required) <= set(fields) <= set(required) | set(optional), "CSV 列名无效")
        for n, row in enumerate(reader, 1):
            require(n <= LONG_LIMIT and None not in row and None not in row.values(), "CSV 行宽错误或超限")
            yield row


def parse_rules(cfg):
    raw = schema(cfg, ("features", "method", "top_k"), ("conditions", "min_coverage", "min_reference", "min_match_features",
                                                          "correlation_threshold", "max_distance", "ridge", "condition_stage",
                                                          "reference_complete", "reference_target", "percentile_convention", "distance_scale", "matching_mode"))
    weights = {}
    require(isinstance(raw["features"], list) and 1 <= len(raw["features"]) <= 20, "需要 1 至 20 个匹配特征")
    for feature in raw["features"]:
        f = schema(feature, ("factor", "weight"))["factor"]
        require(match(FACTOR, f) and f not in weights, "特征 ID 非法或重复")
        weights[f] = num(feature["weight"], 1e-9, 1e9)
    conditions = raw.get("conditions", [])
    require(isinstance(conditions, list) and len(conditions) <= 20, "二次条件数无效")
    for cond in conditions:
        schema(cond, ("factor", "op", "rhs"), ("value",))
        require(match(FACTOR, cond["factor"]) and cond["op"] in OPS and cond["rhs"] in ("target", "constant"), "二次条件无效")
        require(("value" in cond) == (cond["rhs"] == "constant"), "常量条件需要 value；目标相对条件不得填 value")
        if "value" in cond:
            num(cond["value"], -1e100, 1e100)
    require(raw["method"] in METHODS, "未知匹配方法")
    stage = raw.get("condition_stage", "before_top_k")
    reference_complete = raw.get("reference_complete", False)
    reference_target = raw.get("reference_target", False)
    convention = raw.get("percentile_convention", "mid_ecdf")
    require(stage in ("before_top_k", "after_top_k"), "二次过滤顺序不合法")
    require(type(reference_complete) is bool and type(reference_target) is bool, "参考池控制须为布尔值")
    require(convention in ("mid_ecdf", "average_rank_pct", "endpoint_rank_pct"), "未知分位计算口径")
    matching = raw.get("matching_mode", "partial")
    require(matching in ("complete", "partial"), "匹配模式只能为 complete 或 partial")
    scale = raw.get("distance_scale", "normalized_weights")
    require(scale == "normalized_weights" or scale == "raw_weights" and raw["method"] in ("percentile", "zscore"), "该方法不支持指定的距离权重口径")
    require(scale != "raw_weights" or raw.get("matching_mode") == "complete",
            "raw_weights 须显式设置 matching_mode=complete；部分匹配须用 normalized_weights")
    return dict(weights=weights, conditions=conditions, method=raw["method"], top_k=integer(raw["top_k"], 1, 1000),
                condition_stage=stage, reference_complete=reference_complete, reference_target=reference_target,
                percentile_convention=convention, distance_scale=scale, matching_mode=matching,
                min_coverage=num(raw.get("min_coverage", 1), 1e-9, 1), min_reference=integer(raw.get("min_reference", 3), 2, 100_000),
                min_match_features=integer(raw.get("min_match_features", 1), 1, len(weights)),
                correlation_threshold=None if raw.get("correlation_threshold") is None else num(raw["correlation_threshold"], 1e-9, 1),
                max_distance=None if raw.get("max_distance") is None else num(raw["max_distance"], 0, 1e100),
                ridge=num(raw.get("ridge", 1e-6), 0, 1))


def calendar(root, cfg):
    start, end, as_of = (iso(cfg[k]) for k in ("start", "end", "as_of"))
    require(start <= end <= as_of, "必须满足 start <= end <= as_of")
    mode = cfg["mode"]
    if mode == "snapshot":
        require(start == end and "calendar" not in cfg, "snapshot 只允许单日且不读取日历")
        return [start]
    require(mode == "daily" and "calendar" in cfg, "daily 需要声明交易日历")
    path = checked_path(root, cfg["calendar"])
    if path.suffix == ".parquet":
        dates = [iso(x) for x in pd.read_parquet(path, columns=["date"])["date"].dt.strftime("%Y-%m-%d")]
    else:
        dates = [iso(row["date"]) for row in records(path, ("date",))]
    require(len(dates) == len(set(dates)), "交易日历有重复日期")
    axis = sorted(d for d in dates if start <= d <= end)
    require(axis and len(axis) <= 370, "交易日轴为空或超过 370 日；请分区间运行")
    return axis


def exact_rows(root, path, days, value=None):
    p = checked_path(root, path)
    cols = ("date", "stock_code", "available_date") + ((value,) if value else ())
    out = defaultdict(dict)
    keys = set()
    for r in records(p, cols):
        d, avail, c = iso(r["date"]), iso(r["available_date"]), code(r["stock_code"])
        k = d, c
        require(k not in keys, "名录、股票池或行业表有重复日期代码键")
        keys.add(k)
        if d in days and avail <= d:
            out[d][c] = r[value].strip() if value else True
    return out


def resolve_target(root, cfg, first_day):
    t = schema(cfg["target"], (), ("name", "code"))
    require(bool(t), "目标需提供 code 或 name")
    entries = {}
    if "name" in t or ("code" in t and not match(CODE, t["code"])):
        require("names" in cfg, "按名称/无后缀代码解析需要首个观察日的授权证券名称名录")
        entries = exact_rows(root, cfg["names"], {first_day}, "name").get(first_day, {})
    if "code" in t:
        raw = t["code"]
        require(isinstance(raw, str), "股票代码非法")
        raw = raw.strip().upper()
        if match(CODE, raw):
            matches = {raw}
        else:
            require(re.fullmatch(r"[0-9]{6}", raw), "股票代码非法")
            matches = {c for c in entries if c.split(".")[0] == raw}
    else:
        matches = set(entries)
    if "name" in t:
        name = t["name"]
        require(isinstance(name, str) and bool(name.strip()), "股票名称为空")
        matches &= {c for c, n in entries.items() if n == name.strip()}
    require(len(matches) == 1, "目标名称/代码无唯一匹配；请核实首日名录或指定完整代码")
    return next(iter(matches))


def load_panel(root, cfg, days, factors, allow_observational, scratch, scope):
    metadata = []
    vendor = []
    chunks = []
    withheld = defaultdict(int)
    day_set = set(days)
    sources = cfg["sources"]
    require(isinstance(sources, list) and 1 <= len(sources) <= 100, "因子来源数必须在 1 至 100")
    for source in sources:
        schema(source, ("path", "sha256", "version", "basis"), ("factor",))
        require(match(SHA, source["sha256"]) and match(VERSION, source["version"]), "必须提供合法文件 SHA256 和数据版本")
        p = checked_path(root, source["path"])
        basis = source["basis"]
        if basis == "observational":
            require(allow_observational, "观测日导出没有发布/修订证明；仅描述性研究可显式加 --allow-observational")
            require(p.suffix in (".zip", ".parquet"), "观测日导出只支持共享 ZIP/Parquet")
            if p.suffix == ".parquet":
                require(match(FACTOR, source.get("factor")), "单因子 Parquet 需要声明 factor")
            else:
                require("factor" not in source, "多因子 ZIP 不得声明单 factor")
            vendor.append(FactorSourceSpec(p, factors=(source["factor"],) if "factor" in source else (), sha256=source["sha256"]))
        else:
            require(basis == "declared_available_date" and p.suffix == ".csv" and "factor" not in source, "时点输入需要含 available_date 的长表 CSV")
            require(sha256_file(p) == source["sha256"], "输入因子 CSV SHA256 不匹配")
            vals = []
            for r in records(p, ("date", "stock_code", "factor", "value", "available_date")):
                d, a, c, f = iso(r["date"]), iso(r["available_date"]), code(r["stock_code"]), r["factor"]
                require(match(FACTOR, f), "因子 ID 非法")
                if d not in day_set or f not in factors:
                    continue
                val = float(r["value"]) if r["value"].strip() else np.nan
                if a > d:
                    withheld[d] += 1
                vals.append((d, c, f, val if a <= d and np.isfinite(val) else np.nan, a <= d))
            chunks.append(pd.DataFrame(vals, columns=["date", "stock_code", "factor", "value", "published"]))
        metadata.append({k: source[k] for k in ("sha256", "version", "basis")})
    require(len({m["version"] for m in metadata}) == 1 and len({m["basis"] for m in metadata}) == 1, "一个运行只允许同版本同可用性口径的因子数据；请拆分或对齐版本")
    if vendor:
        try:
            obs = load_factor_long(vendor, factors=sorted(factors), selected_dates=days, scratch_dir=scratch)
        except DataContractError as exc:
            detail = str(exc)
            lowered = detail.lower()
            if "no valid credential-free scope record" in lowered or "missing_scope_record" in lowered:
                raise SimilarityScopeError(
                    "缓存任务缺少已核验的无凭据范围标记（例如多日下载包未写入范围标记），"
                    "不可直接作为相似股输入；请使用已核验同日或历史范围标记的导出任务"
                ) from exc
            if "version" in lowered and "does not match" in lowered:
                raise SimilarityScopeError("缓存版本与配置声明版本不匹配，拒绝跨版本复用") from exc
            if "missing declared scope factors" in lowered:
                raise SimilarityScopeError("缓存因子集合与请求特征或条件不匹配") from exc
            if "sha-256 mismatch" in lowered or "size mismatch" in lowered:
                raise SimilarityScopeError("缓存文件大小或 SHA-256 与配置声明不匹配") from exc
            raise
        chunks.append(obs.assign(published=True))
    require(sum(len(chunk) for chunk in chunks) <= LONG_LIMIT, "因子观测超过 200 万条，请拆分日期范围")
    long = pd.concat(chunks, ignore_index=True)
    keys = ["date", "stock_code", "factor"]
    require(not long.duplicated(keys).any(), "因子数据日期/代码/因子键重复")
    # Drop not-yet-published rows entirely, including their membership evidence.
    long = long[long["published"]]
    long, excluded = filter_frame(long, scope)
    wide = long.pivot(index=["date", "stock_code"], columns="factor", values="value")
    return wide, metadata, dict(withheld), excluded


def build_pool(root, spec, days, target, private_local):
    schema(spec, ("kind", "authorization"), ("path", "index", "layout", "scheme", "max_age_days", "coverage_end"))
    kind = spec["kind"]
    require(kind in ("authorized", "index", "peers", "watchlist"), "未知股票池类型")
    require(kind != "watchlist" or private_local, "私有自选池仅限本地，必须显式加 --private-local")
    keys = set(spec) - {"kind", "authorization"}
    layouts = {"authorized": set(), "watchlist": {"path"}, "index": {"path", "index", "coverage_end", "max_age_days"}}
    if kind == "peers":
        layouts[kind] = {"path", "layout"} if spec.get("layout") == "daily_csv" else {"path", "layout", "scheme", "coverage_end", "max_age_days"}
    require(keys == layouts[kind], "股票池配置含多余或缺少字段")
    day_set = set(days)
    auth = None if spec["authorization"] == "panel" else exact_rows(root, spec["authorization"], day_set)
    book = None
    classifier = None
    series = None
    version = None
    last = None
    age = None
    if "coverage_end" in spec:
        last = iso(spec["coverage_end"])
        age = integer(spec["max_age_days"], 0, 370)
    if kind == "watchlist":
        book = exact_rows(root, spec["path"], day_set)
    elif kind == "index":
        series = ingest_mcp_index_pages(read_json(checked_path(root, spec["path"])), index_name_or_code=spec["index"])
        require(series.available_index_dates, "历史指数必须提供公布快照日期轴 index_dates")
        require(set(series.snapshots) <= set(series.available_index_dates), "指数成员快照不在公布日期轴上")
        version = series.data_version
    elif kind == "peers":
        if spec["layout"] == "daily_csv":
            classifier = exact_rows(root, spec["path"], day_set, "industry")
        else:
            require(spec["layout"] == "mcp_pages" and spec["scheme"] in ("sw1", "zx1"), "MCP 同行需要申万/中信一级行业完整分页")
            payload = read_json(checked_path(root, spec["path"]))
            require(isinstance(payload, list) and payload, "MCP 行业需要完整页列表")
            boundaries = [i for i, page in enumerate(payload) if page.get("offset") == 0] + [len(payload)]
            require(boundaries[0] == 0, "MCP 行业分页缺少首页")
            classifier = {}
            for first, stop in zip(boundaries, boundaries[1:]):
                rows, version = _collect_inline_pages(payload[first:stop], "industry", version)
                days_present = {iso(r["date"]) for r in rows}
                require(len(days_present) == 1, "每个行业分页组必须是单日完整快照")
                d = next(iter(days_present))
                require(d not in classifier, "重复行业快照日期")
                industry_map = classifier[d] = {}
                for row in rows:
                    c = row["wind_code"]
                    if not match(CODE, c) or not is_a_share(c):
                        continue
                    require(c not in industry_map, "行业快照日期代码键重复")
                    label = row[spec["scheme"]]
                    industry_map[c] = "" if label is None else str(label).strip()
    info = {"kind": kind, "authorization": "dated_panel_rows" if auth is None else "explicit_dated_authorization", "private": kind == "watchlist"}
    if series:
        info["index"] = series.index_code
    if last is not None:
        info.update(configured_coverage_end=last, max_snapshot_age_days=age, version=version,
                    availability="source_snapshot_date_only")
    if classifier is not None:
        info["industry_basis"] = spec.get("scheme", "dated_industry_rows")

    def universe(day, frame_codes):
        actual = set(frame_codes) if auth is None else set(auth.get(day, {}))
        src = day
        if last is not None and day > last:
            return set(), "pool_outside_coverage", None
        if kind == "authorized":
            return actual, "ok" if auth is None or day in auth else "missing_authorization", src
        if auth is not None and day not in auth:
            return set(), "missing_authorization", None
        if kind == "watchlist":
            return actual & set(book.get(day, {})), "ok" if day in book else "missing_watchlist_date", None
        if series:
            src = max((d for d in series.available_index_dates if d <= day), default=None)
            if src is None or src not in series.snapshots:
                return set(), "missing_index_snapshot", src
            if (date.fromisoformat(day) - date.fromisoformat(src)).days > age:
                return set(), "stale_index_snapshot", src
            return actual & set(series.snapshots[src]), "ok", src
        if last is not None:
            src = max((d for d in classifier if d <= day), default=None)
            if src is not None and (date.fromisoformat(day) - date.fromisoformat(src)).days > age:
                return set(), "stale_industry_snapshot", src
        classification = classifier.get(src, {})
        industry = classification.get(target)
        if industry in (None, "", "0") or pd.isna(industry):
            return set(), "missing_target_industry", src
        return {c for c in actual if classification.get(c) == industry}, "ok", src

    return universe, info


def load_prior(root, spec, dates, as_of, allow_observational, scope, explicit_scope):
    schema(spec, ("path", "source", "version"))
    require(match(VERSION, spec["source"]) and match(VERSION, spec["version"]), "上游候选来源或版本不合法")
    require(isinstance(spec["path"], str), "上游候选目录格式不合法")
    mp = checked_path(root, spec["path"] + "/metadata.json")
    cp = checked_path(root, spec["path"] + "/candidates.csv")
    meta = read_json(mp)
    source = meta.get("source", meta.get("skill"))
    require(source == spec["source"] and meta.get("version") == spec["version"], "上游候选来源或版本不符")
    original = meta.get("original_pool", meta.get("pool", {}))
    require(isinstance(original, dict) and bool(original) and meta.get("visibility") != "private-local"
            and not original.get("private") and original.get("visibility") != "private-local"
            and original.get("kind", original.get("type")) not in ("watchlist", "private"),
            "缺原池说明或上游为私有池；禁止作为共享输入")
    scope_check = check_upstream(meta, scope, explicit_scope)
    cutoff = iso(meta.get("as_of"))
    require(cutoff <= as_of, "上游 as_of 晚于本次截止日")
    try:
        pit = observation_bundle(meta, allow_observational)
    except ValueError as exc:
        raise SimilarityInputError(str(exc)) from exc
    axis = meta.get("date_axis")
    require(isinstance(axis, list) and axis and [iso(d) for d in axis] == sorted(set(axis)), "上游缺有效日期轴")
    bounds = meta.get("date_range", {})
    require(iso(meta.get("start", bounds.get("start"))) <= axis[0] <= axis[-1] <= iso(meta.get("end", bounds.get("end"))) <= cutoff,
            "上游日期范围或截止日不一致")
    mode = meta.get("mode")
    require(mode in ("daily", "snapshot") and (mode != "snapshot" or len(axis) == 1 and dates == axis), "上游快照不可回填或跨日")
    axis_set = set(axis)
    require(set(dates) <= axis_set, "上游须覆盖每个观察日，包括无结果的日期")
    declared = meta.get("files", {}).get("candidates.csv")
    if isinstance(declared, dict):
        declared = declared.get("sha256")
    digest = sha256_file(cp)
    require(digest == declared, "上游候选 SHA256 缺失或无法校验")
    groups = defaultdict(set)
    seen = {}
    for r in records(cp, ("date", "stock_code", "selected"), ("score", "rank", "reason")):
        d, c = iso(r["date"]), code(r["stock_code"])
        require(d in axis_set and (d, c) not in seen and r["selected"] in ("0", "1"), "上游候选越界、重复或 selected 非法")
        seen[(d, c)] = int(r["selected"]), r.get("reason")
        require(contains(c, scope), "上游出现证券范围外代码")
        if r["selected"] == "1":
            groups[d].add(c)
    def member(name):
        (mp.parent / name).lstat()  # Missing optional files are distinct from unsafe paths.
        return checked_path(root, spec["path"] + "/" + name)
    audit, _ = checked_evidence(meta, source, scope, seen, member, dates)
    if audit is not None:
        audit["stages"] = audit["stages"][-1:]  # No independently bound earlier companions here.
    return groups, {"source": source, "version": spec["version"], "mode": mode, "as_of": cutoff,
                    "point_in_time": pit, "candidates_sha256": digest, "metadata_sha256": sha256_file(mp),
                    "scope_validation": scope_check}, audit
