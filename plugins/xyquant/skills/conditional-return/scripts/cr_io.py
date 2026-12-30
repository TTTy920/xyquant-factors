from __future__ import annotations

import csv
import hashlib
import io
import json
import math
from pathlib import Path
import re
import stat
import sys
import zipfile

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from shared.candidate_audit import factor_labels, pool_kind, read_candidate_audit, scope_view
from shared.candidate_evidence import (
    COMBINED_RANKING_SCHEMA, candidate_matrix, checked_evidence, observation_bundle, validate_dates, verified_text,
)
from collections import Counter
from shared.security_scope import DEFAULT, RULE_VERSION, check_upstream, contains

CODE = r"[0-9]{6}\.(?:SH|SZ|BJ)"
SAFE_ID = r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}"
KEY = ["date", "stock_code"]
VERSION = "1.0.0"


def iso(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("日期应为 YYYY-MM-DD")
    return pd.Timestamp(value)


def days(values):
    if isinstance(values.dtype, pd.DatetimeTZDtype):
        raise ValueError("日期列不能含时区")
    if not pd.api.types.is_datetime64_any_dtype(values):
        if not values.astype('string').str.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", na=False).all():
            raise ValueError("日期列格式无效")
    values = pd.to_datetime(values, errors="raise")
    if values.isna().any() or not (values == values.dt.normalize()).all():
        raise ValueError("日期列包含缺失或非日级时间戳")
    return values


def label(value):
    if not isinstance(value, str) or not re.fullmatch(SAFE_ID, value):
        raise ValueError("标识符须是无路径 ASCII 安全标识")
    return value


def confined(root, raw):
    """No traversal, symlink, or Windows reparse/junction across input/output boundaries."""
    p = Path(raw)
    if p.is_absolute() or p.anchor or ".." in p.parts or not p.parts:
        raise ValueError("路径必须是项目内相对路径")
    node = root
    for part in p.parts:
        if ":" in part or part.rstrip(" .") != part or any(ord(c) < 32 for c in part):
            raise ValueError("路径分量不安全")
        node = node / part
        try:
            meta = node.lstat()
            if stat.S_ISLNK(meta.st_mode) or getattr(meta, "st_file_attributes", 0) & 0x400:
                raise ValueError("拒绝符号链接/重解析点")
        except FileNotFoundError:
            pass
    if not node.resolve().is_relative_to(root):
        raise ValueError("路径越出项目")
    return node


def dump(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(value, f, ensure_ascii=False, allow_nan=False, indent=2)
        f.write("\n")


def _json_object(text):
    def pairs(items):
        obj = dict(items)
        if len(obj) != len(items):
            raise ValueError("JSON 包含重复字段")
        return obj
    return json.loads(text, object_pairs_hook=pairs)


def load(path):
    return _json_object(path.read_text(encoding="utf-8-sig"))


def _metadata_bytes(path):
    contents = path.read_bytes()
    return contents, hashlib.sha256(contents).hexdigest()


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def check_csv_header(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        header = next(csv.reader(f), [])
    if not header or len(header) != len(set(header)):
        raise ValueError("CSV 表头缺失或重名")


def csv_write(path, fields, records):
    with path.open("x", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(fields)
        w.writerows(records)


class Reader:
    def __init__(self, root):
        self.root = root
        self.audit = {}
        self.hashes = {}

    def factor(self, name, spec, start, end):
        shards = spec if isinstance(spec, list) else [spec]
        if not shards or len(shards) > 60:
            raise ValueError("因子分片须为 1–60 个文件")
        provenance, frames = [], []
        for s in shards:
            frames.append(self.panel(name, s, "value", start, end, factor=True))
            provenance.append(self.audit.pop(name))
        if len({(p["version"], p["availability"]) for p in provenance}) != 1:
            raise ValueError("同一因子的分片版本或可用性声明不一致")
        combined = pd.concat(frames, ignore_index=True)
        if combined.duplicated(KEY).any():
            raise ValueError("因子分片主键重复")
        self.audit[name] = {"version": provenance[0]["version"], "availability": provenance[0]["availability"],
                            "shards": provenance}
        return combined

    def panel(self, name, spec, value=None, start=None, end=None, factor=False):
        if not isinstance(spec, dict):
            raise ValueError("数据源需要带版本的配置对象")
        allowed = {"path", "version", "sha256", "member", "column", "code_column", "availability"}
        if set(spec) - allowed or ("availability" in spec and not factor):
            raise ValueError("数据源含不支持的字段")
        path = confined(self.root, spec["path"])
        version = label(spec["version"])
        if path not in self.hashes:
            self.hashes[path] = sha(path)
        digest = self.hashes[path]
        if "sha256" in spec and spec["sha256"] != digest:
            raise ValueError(f"{name} 数据源 SHA256 不符")
        selected = ["date"]
        code_col = spec.get("code_column", "stock_code")
        val_col = spec.get("column", value)
        avail = spec.get("availability", "observation") if factor else None
        if factor and avail not in {"observation", "available_date", "market_close"}:
            raise ValueError("不支持的因子可用性口径")
        if value:
            selected += [code_col, val_col]
        if avail == "available_date":
            selected += ["available_date"]
        if any(not isinstance(c, str) for c in selected) or len(set(selected)) != len(selected):
            raise ValueError("数据源列映射冲突")
        member = spec.get("member")
        if member is not None:
            if not isinstance(member, str) or Path(member).name != member or path.suffix.lower() != ".zip" or not member.lower().endswith((".parquet", ".pqt")):
                raise ValueError("ZIP 仅支持显式顶层 Parquet 成员")
            with zipfile.ZipFile(path) as z:
                matches = [m for m in z.infolist() if m.filename == member]
                if len(matches) != 1 or matches[0].file_size > 512_000_000:
                    raise ValueError("ZIP 成员缺失、重复或超限")
                import pyarrow.parquet as pq
                df = pq.read_table(io.BytesIO(z.read(matches[0])), columns=selected).to_pandas(ignore_metadata=True)
        elif path.suffix.lower() in {".parquet", ".pqt"}:
            import pyarrow as pa
            import pyarrow.parquet as pq
            kind = pq.ParquetFile(path).schema_arrow.field("date").type
            filt = []
            for op, val in ((">=", start), ("<=", end)):
                if val is None:
                    continue
                if pa.types.is_string(kind) or pa.types.is_large_string(kind):
                    filt.append(("date", op, val.strftime("%Y-%m-%d")))
                elif pa.types.is_timestamp(kind) and kind.tz is None:
                    filt.append(("date", op, val.to_pydatetime()))
                elif pa.types.is_date(kind):
                    filt.append(("date", op, val.date()))
            # No data-set discovery or writes; date predicate pushes down to parquet row groups.
            df = pq.read_table(path, columns=selected, filters=filt or None).to_pandas(ignore_metadata=True)
        elif path.suffix.lower() == ".csv":
            check_csv_header(path)
            df = pd.read_csv(path, encoding="utf-8-sig", usecols=selected,
                             dtype={"date": str, **({code_col: str} if value else {})})
        else:
            raise ValueError("数据源仅支持 CSV、Parquet 或显式 ZIP 成员")
        df["date"] = days(df["date"])
        if start is not None:
            df = df[df.date >= start].copy()
        if end is not None:
            df = df[df.date <= end].copy()
        audit = {"version": version, "sha256": digest, "rows_read_in_window": len(df)}
        if value:
            df.rename(columns={code_col: "stock_code", val_col: value}, inplace=True)
            if not df.stock_code.astype("string").str.fullmatch(CODE, na=False).all():
                raise ValueError(f"{name} 含不规范股票代码")
        if df.duplicated(KEY if value else ["date"]).any():
            raise ValueError(f"{name} 主键重复")
        if avail == "available_date":
            raw = df["available_date"]
            converted = days(raw[raw.notna()])
            unavailable = ~df.index.isin(converted.index) | df.date.lt(converted).fillna(False)
            df.loc[unavailable, value] = np.nan
            audit["unavailable_on_observation_day"] = int(unavailable.sum())
        if avail:
            audit["availability"] = avail
        if value == "industry":
            clean = df[value].astype("string").str.strip()
            df[value] = clean.where(clean.notna() & ~clean.isin(["", "0", "0.0"]))
        elif value:
            converted = pd.to_numeric(df[value], errors="coerce")
            if (df[value].notna() & converted.isna()).any():
                raise ValueError(f"{name} 含非数值记录")
            if value == "member" and not converted.dropna().isin([0, 1]).all():
                raise ValueError("成员列只能是 0/1/缺失")
            df[value] = converted.where(np.isfinite(converted))
        if value:
            audit["missing_rows_in_window"] = int(df[value].isna().sum())
        self.audit[name] = audit
        return df


def panel_wide(df, value, dates, codes):
    return df.pivot(index="date", columns="stock_code", values=value).reindex(index=dates, columns=codes)


def _safe_report_rule(value, depth=0):
    """Carry structured rules, not arbitrary metadata, paths, URLs or free text."""
    if depth > 8:
        raise ValueError("规则结构过深")
    if isinstance(value, dict) and len(value) <= 100:
        if not all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+-]{0,79}", k) for k in value):
            raise ValueError("规则字段不适合公开显示")
        return {k: _safe_report_rule(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list) and len(value) <= 100:
        return [_safe_report_rule(v, depth + 1) for v in value]
    if value is None or type(value) is bool or (type(value) in {float, int} and math.isfinite(value)):
        return value
    if isinstance(value, str) and re.fullmatch(r"(?:[A-Za-z0-9_][A-Za-z0-9_.+-]{0,79}|>=?|<=?|[!=]=|%)", value):
        return value
    raise ValueError("规则含非结构化内容")


def signal_stage(meta, source, digest=None):
    rule = meta.get("rules")
    safe = None
    if isinstance(rule, (dict, list)) and rule and rule != {"source": "validated_daily_candidate_input"}:
        try:
            candidate = _safe_report_rule(rule)
            if len(json.dumps(candidate, ensure_ascii=False)) <= 24_000:
                safe = candidate
        except (ValueError, TypeError, OverflowError):
            pass
    target = meta.get("target_code")
    original = meta.get("original_pool", {})
    details = {k: v for k, v in original.items() if k in {"kind", "type", "id", "index", "index_code", "authorization"}
               and isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+-]{0,79}", v)} if isinstance(original, dict) else {}
    definitions = {}
    if source == "factor-change" and isinstance(safe, list):
        lookup = meta.get("factor_definitions") or {}
        for term in safe:
            factor = term.get("factor") if isinstance(term, dict) else None
            definition = lookup.get(factor) if isinstance(lookup, dict) else None
            if isinstance(factor, str) and isinstance(definition, dict):
                try:
                    definitions[factor] = _safe_report_rule({k: v for k, v in definition.items() if k in {"unit", "raw_scale", "trailing", "direction"}})
                except (ValueError, TypeError, OverflowError):
                    pass
    scope = meta.get("security_scope") or {}
    date_axis = meta.get("date_axis") or []  # Validated by the candidate reader for upstream stages.
    return {"source": source, "version": label(meta["version"]) if "version" in meta else None,
            "metadata_sha256": digest, "status": "reported" if safe is not None else "unknown",
            "rules": safe, "factor_definitions": definitions, "original_pool": details or None,
            "date_coverage": {"start": date_axis[0], "end": date_axis[-1], "sessions": len(date_axis), "as_of": meta["as_of"]} if date_axis else None,
            "security_scope": {"id": scope["id"], "rule_version": scope["rule_version"]} if scope else None,
            "target_code": target if isinstance(target, str) and re.fullmatch(CODE, target) else None}


def _check_audit_rules(stage, meta, source):
    original = meta.get("original_pool", meta.get("pool", {}))
    if stage["skill"] != source or (original and stage["pool_kind"] != pool_kind(original)):
        raise ValueError("脱敏摘要的步骤或研究池与已校验元数据冲突")
    scope = meta.get("security_scope")
    if scope and stage["security_scope"] != scope_view(scope):
        raise ValueError("脱敏摘要的证券范围与已校验元数据冲突")
    declared, authoritative = stage["rules"], meta.get("rules")
    if source == "stock-similarity" and isinstance(authoritative, dict) and {"weights", "conditions"} <= authoritative.keys():
        names = factor_labels([*authoritative["weights"], *(v["factor"] for v in authoritative["conditions"])])
        expected = {**authoritative, "weights": {names[k]: v for k, v in authoritative["weights"].items()},
                    "conditions": [{**v, "factor": names[v["factor"]]} for v in authoritative["conditions"]]}
        if declared != expected:
            raise ValueError("脱敏摘要的相似规则与已校验元数据冲突")
    if source == "factor-change" and isinstance(authoritative, list) and authoritative:
        defs = meta.get("factor_definitions") or {}
        names = factor_labels(defs or [v["factor"] for v in authoritative])
        clauses = [{**{k: v for k, v in r.items() if k != "id"}, "factor": names[r["factor"]], "ordinal": i}
                   for i, r in enumerate(authoritative, 1)]
        expected_defs = {names[f]: {**spec, "unit": spec["unit"] if spec["unit"] in
                          (None, "%", "bps", "ratio", "percent", "yuan", "shares", "score") else "declared_unit_redacted"}
                         for f, spec in defs.items()}
        if declared != {"clauses": clauses, "factors": expected_defs}:
            raise ValueError("脱敏摘要的因子条件与已校验元数据冲突")


def _summarize_audit_stage(stage):
    days_ = stage["days"]
    result = {"source": stage["skill"], "dates": len(days_), "basis": "cross_checked_candidate_evidence"}
    for key in ("evaluated_n", "selected_n", "unknown_condition_n", "condition_input_n", "condition_pass_n",
                "condition_fail_n", "condition_missing_n", "filter_selected_n", "filter_outside_original_n"):
        if days_ and all(type(row.get(key)) is int and row[key] >= 0 for row in days_):
            result[key] = sum(row[key] for row in days_)
    fit = [r.get("fit_rows_n") for r in days_]
    if fit and all(type(n) is int and n >= 0 for n in fit):
        result["reference_fit_n_range"] = [min(fit), max(fit)]
    if result.get("condition_input_n", 0) and "condition_pass_n" in result:
        for row in days_:
            total = row["condition_input_n"]
            passed = row["condition_pass_n"]
            if passed > total or ("no_filter_effect" in row and row["no_filter_effect"] is not (total > 0 and passed == total)):
                raise ValueError("脱敏摘要的条件通过计数相互冲突")
        result["condition_all_passed"] = result["condition_pass_n"] == result["condition_input_n"]
    return result


def import_candidates(root, spec, axis, as_of, pool, scope=DEFAULT, explicit_scope=False):
    if not isinstance(spec, dict) or not {"path", "source", "version"} <= spec.keys() or set(spec) - {"path", "source", "version", "filter_metadata"}:
        raise ValueError("候选输入须声明 path/source/version")
    directory = confined(root, spec["path"])
    direct_file = directory.is_file() and directory.name in {"metadata.json", "ranking.jsonl"}
    parent = directory.parent if direct_file else directory
    meta_path = confined(root, str(parent.relative_to(root) / "metadata.json"))
    meta_bytes, source_hash = _metadata_bytes(meta_path)
    meta = _json_object(meta_bytes.decode("utf-8-sig"))
    if meta.get("schema") == COMBINED_RANKING_SCHEMA:
        raise ValueError("组合观察排名不能直接作条件收益输入。请提供校验过的逐日候选目录，或重新定义独立事件规则。")
    if direct_file:
        raise ValueError("请提供逐日候选目录，包含元数据和候选文件。")
    scope_check = check_upstream(meta, scope, explicit_scope)
    if meta.get("mode") != "daily":
        raise ValueError("只接收逐日候选历史；拒绝当前名单回填")
    source = meta.get("source", meta.get("skill"))
    if (source not in {"factor-change", "stock-similarity", "conditional-return"} or meta.get("skill", source) != source
            or source != label(spec["source"]) or meta["version"] != label(spec["version"])):
        raise ValueError("候选来源或版本与显式声明不符")
    original = meta.get("original_pool", meta.get("pool", {}))
    if (not isinstance(original, dict) or not original or original.get("private")
            or original.get("kind", original.get("type")) in {"watchlist", "private"}
            or meta.get("visibility") == "private-local" or original.get("visibility", "public") != "public"
            or (original.get("id") is not None and original["id"] != pool["id"])):
        raise ValueError("拒绝私有候选池或不匹配的原池")
    upstream_index = original.get("index_code", original.get("index"))
    if (upstream_index != pool.get("index_code") or (upstream_index is not None and
            original.get("version") != pool.get("membership", {}).get("version"))):
        raise ValueError("候选指数池或历史成分版本不同")
    observation_bundle(meta, True)  # The customer entry requires explicit observation before reaching this reader.
    path = lambda name: confined(root, (directory.relative_to(root) / name).as_posix())
    axis_text = list(axis.strftime("%Y-%m-%d"))
    full_axis = validate_dates(meta)
    if (iso(meta["as_of"]) > as_of or [d for d in full_axis if axis_text[0] <= d <= axis_text[-1]] != axis_text
            or not isinstance(meta.get("missing", meta.get("missing_statistics")), dict)):
        raise ValueError("候选日期轴、截止日或元数据不匹配")
    try:
        text = verified_text(meta, "candidates.csv", path)
    except ValueError as exc:
        raise ValueError("候选文件哈希不匹配") from exc
    if text is None:
        raise ValueError("候选文件哈希缺失")
    declared = meta["files"]["candidates.csv"]
    digest = declared.get("sha256") if isinstance(declared, dict) else declared
    try:
        rows = candidate_matrix(text, set(full_axis), lambda c: re.fullmatch(CODE, c) and contains(c, scope))
    except ValueError as exc:
        raise ValueError("候选文件含重复键、证券范围外代码、日期越界或非法字段") from exc
    active = set(axis_text)
    df = pd.DataFrame([(d,c,bool(s),r) for (d,c),(s,r) in rows.items() if d in active],
                      columns=[*KEY,"selected","reason"])
    df.date = days(df.date)
    df.selected = df.selected.astype(bool)
    unknown = {"unknown_condition", "condition_missing", "low_coverage", "target_missing", "missing_factor_day",
               "no_usable_features", "insufficient_covariance_rows", "singular_covariance", "invalid_geometry",
               "zero_target_vector", "zero_stock_vector"}
    df["known"] = ~df["reason"].isin(unknown) if "reason" in df else True
    if (df.selected & ~df.known).any():
        raise ValueError("上游同时标记入选与未判定")
    audit = read_candidate_audit(meta, axis_text)
    verified, rules_verified = checked_evidence(meta, source, scope, rows, path, axis_text)
    upstream_filter = meta.get("filter_pool")
    pointer = upstream_filter or meta.get("prior_candidates") or {}
    if not isinstance(pointer, dict):
        raise ValueError("前序候选链接格式无效")
    prior_source = pointer.get("source")
    if audit is not None:
        earlier = audit["stages"][:-1]
        if (any(s["security_scope"].get("id") != scope or s["security_scope"].get("rule_version") != RULE_VERSION for s in earlier)
                or (earlier and (not pointer or (prior_source is not None and earlier[-1]["skill"] != prior_source)))):
            raise ValueError("脱敏摘要的前序步骤与候选链接或证券范围冲突")
    stages, auxiliary = [], []
    if "filter_metadata" in spec:
        if source != "factor-change" or not isinstance(upstream_filter, dict) or prior_source != "stock-similarity":
            raise ValueError("仅可核验因子变化包声明的相似候选前序元数据")
        filter_path = confined(root, spec["filter_metadata"])
        if filter_path.name != "metadata.json":
            raise ValueError("前序规则路径须指向相似候选的 metadata.json")
        filter_bytes, filter_hash = _metadata_bytes(filter_path)
        if filter_hash != upstream_filter.get("metadata_sha256"):
            raise ValueError("前序信号规则元数据 SHA256 不符")
        linked = _json_object(filter_bytes.decode("utf-8-sig"))
        linked_source = linked.get("source", linked.get("skill"))
        if (linked_source != prior_source or linked.get("skill", linked_source) != linked_source
                or label(linked.get("version")) != upstream_filter.get("version")):
            raise ValueError("前序信号规则来源或版本不符")
        check_upstream(linked, scope, explicit_scope)
        observation_bundle(linked, True)
        if ('point_in_time' in upstream_filter and 'point_in_time' in linked
                and upstream_filter['point_in_time'] is not linked['point_in_time']):
            raise ValueError("前序过滤池与已绑定元数据时点标识冲突")
        linked_pool = linked.get("original_pool", {})
        if (not isinstance(linked_pool, dict) or linked_pool.get("private") or linked_pool.get("kind", linked_pool.get("type")) in {"watchlist", "private"}
                or linked_pool.get("visibility", "public") != "public" or linked.get("visibility") == "private-local"):
            raise ValueError("拒绝私有前序信号规则")
        linked_days = validate_dates(linked)
        if (linked.get("mode") != "daily" or not set(axis_text) <= set(linked_days)
                or iso(linked["as_of"]) > iso(meta["as_of"])):
            raise ValueError("前序信号规则日期轴或截止日与已校验候选不符")
        linked_audit = read_candidate_audit(linked, axis_text)
        if linked_audit is not None:
            _check_audit_rules(linked_audit["stages"][-1], linked, linked_source)
        inherited = audit["stages"][:-1] if audit else []
        if inherited and (not linked_audit or inherited[-1] != linked_audit["stages"][-1]):
            raise ValueError("脱敏摘要的前序步骤与已校验规则元数据冲突")
        link_path = lambda n: confined(root, (filter_path.parent.relative_to(root) / n).as_posix())
        linked_text = verified_text(linked, "candidates.csv", link_path)
        linked_rules_verified = False
        if linked_text is not None:
            link_rec = linked["files"]["candidates.csv"]
            link_digest = link_rec.get("sha256") if isinstance(link_rec, dict) else link_rec
            if upstream_filter.get("candidates_sha256",link_digest) != link_digest:
                raise ValueError("前序候选 CSV SHA256 与过滤链接冲突")
            link_rows = candidate_matrix(linked_text, set(linked_days), lambda c: re.fullmatch(CODE, c) and contains(c,scope))
            chosen = {key for key, (flag,_) in link_rows.items() if flag}
            if not rows.keys() <= chosen:
                raise ValueError("实际评估的候选不在前序已入选键内")
            if verified is not None:
                counts = Counter(d for d,_ in chosen)
                for day in verified["stages"][-1]["days"]:
                    n, dropped = day["filter_selected_n"],day["filter_outside_original_n"]
                    if n != counts[day["date"]] or not 0 <= dropped <= n or n - dropped != day["evaluated_n"]:
                        raise ValueError("前序入选数与因子变化过滤池分母冲突")
            linked_verified, linked_rules_verified = checked_evidence(linked, linked_source, scope, link_rows, link_path, axis_text)
            if linked_verified is not None:
                auxiliary.append(_summarize_audit_stage(linked_verified["stages"][-1]))
        if linked.get("prior_candidates"):
            stages.append(signal_stage({}, "earlier-filter"))
        bound = linked if linked_rules_verified else {**linked, "rules": None, "target_code": None}
        stages.append(signal_stage(bound, linked_source, filter_hash))
    elif pointer:
        stages.append(signal_stage({}, prior_source if prior_source in ("stock-similarity", "factor-change", "conditional-return") else "earlier-filter"))
    bound = meta if rules_verified else {**meta, "rules": None, "target_code": None}
    stages.append(signal_stage(bound, source, source_hash))
    if verified is not None:
        auxiliary.append(_summarize_audit_stage(verified["stages"][-1]))
    return df, {"source": source, "sha256": digest, "metadata_sha256": source_hash, "version": meta["version"],
                "mode": "daily", "external_availability_unverified": True, "scope_validation": scope_check, "signal_stages": stages, "candidate_audit_summary": auxiliary}
