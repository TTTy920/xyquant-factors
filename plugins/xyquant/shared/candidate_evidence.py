"""Local evidence checks for the observation-only candidate interchange.

Hashes bind read bytes; they are not authenticated source timing or vintage proof.
This distribution has no independent provider trust root or attested archive.
"""
from collections import Counter, defaultdict
import csv
from datetime import date
import hashlib
from io import StringIO
import json
from math import isfinite

from .candidate_audit import read_candidate_audit, verify_audit_metadata, verify_stage_selection

COMBINED_RANKING_SCHEMA = "stock-selection-combine-v1"
OBSERVATION = {
    "basis": "observational", "allows_historical_chain": False,
    "historical_chain_policy": "descriptive_only", "revision_history_independently_verified": False,
    "cutoff": "observation_date_end_of_day", "source_timing_evidence": "independent_proof_unavailable",
}


def object_json(text):
    def unique(items):
        result = dict(items)
        if len(items) != len(result):
            raise ValueError("证据 JSON 含重复键")
        return result
    return json.loads(text, object_pairs_hook=unique)


def observation_bundle(meta, allowed):
    """Reject conflicts; coherent self-claims are still observation-only."""
    claims = []
    section = meta.get("availability", {})
    if not isinstance(section, dict):
        raise ValueError("候选可得性合同不合法")
    for mapping, key in ((meta, "point_in_time"), (section, "allows_historical_chain")):
        if key in mapping:
            v = mapping[key]
            if type(v) is not bool:
                raise ValueError("候选可得性标志须为布尔值")
            claims.append(v)
    statuses = {"historical_observation_only": False, "observation_only": False, "declared_point_in_time": True,
                "descriptive_only": False, "consumer_must_verify_point_in_time_provenance": True, "observational": False}
    for token in (meta.get("data_status"), meta.get("availability_status"), section.get("basis"), section.get("historical_chain_policy")):
        if isinstance(token, str) and token in statuses:
            claims.append(statuses[token])
    if len(set(claims)) > 1:
        raise ValueError("候选时点声明与可得性合同冲突")
    if claims and claims[0]:
        parent_sources = [meta.get(k) for k in ("original_pool", "industry", "filter_pool", "prior_candidates")]
        for k in ("factor_sources",):
            parent_sources.extend(meta.get(k) or [])
        provenance = meta.get("input_provenance") or {}
        parent_sources.extend(provenance.get("factor_sources") or [])
        if any(isinstance(p, dict) and (p.get("point_in_time") is False or p.get("basis") == "observational"
                or p.get("availability") == "source_snapshot_date_only") for p in parent_sources):
            raise ValueError("候选时点声明与原始源或前序候选冲突")
    if not allowed:
        raise ValueError("未有独立证据认证原始数据发布时间、修订和输入绑定；仅可显式观察")
    return False


def validate_dates(meta):
    def iso(value):
        if type(value) is not str or date.fromisoformat(value).isoformat() != value:
            raise ValueError("候选日期格式无效")
        return value
    axis = [iso(d) for d in meta["date_axis"]]
    bounds = meta.get("date_range", {})
    first, last = iso(meta.get("start", bounds.get("start"))), iso(meta.get("end", bounds.get("end")))
    if (not axis or axis != sorted(set(axis)) or not first <= axis[0] <= axis[-1] <= last <= iso(meta["as_of"])
            or (bounds and (first,last) != (bounds.get("start"),bounds.get("end")))):
        raise ValueError("候选日期范围、日期轴或截止日冲突")
    return axis


def verified_text(meta, member, path):
    """Read each companion once and compare its digest to exactly the consumed bytes."""
    rec = meta.get("files", {}).get(member)
    if rec is None:
        return None
    declared = rec.get("sha256") if isinstance(rec, dict) else rec
    data = path(member).read_bytes()
    if hashlib.sha256(data).hexdigest() != declared:
        raise ValueError("候选伴随证据 SHA256 无效")
    return data.decode("utf-8-sig")


def csv_rows(text, fields):
    reader = csv.DictReader(StringIO(text, newline="") if isinstance(text, str) else text)
    head = reader.fieldnames or []
    if not set(fields) <= set(head) or len(head) != len(set(head)):
        raise ValueError("候选伴随证据缺字段或含重复列")
    for row in reader:
        if None in row or None in row.values():
            raise ValueError("候选伴随证据列数不符")
        yield row


def candidate_matrix(text, axis, contains_code):
    rows = {}
    for row in csv_rows(text, ("date", "stock_code", "selected")):
        key = row["date"], row["stock_code"]
        if key in rows or key[0] not in axis or not contains_code(key[1]) or row["selected"] not in ("0", "1"):
            raise ValueError("候选 CSV 含无效键、证券范围或入选标志")
        rows[key] = int(row["selected"]), row.get("reason")
    return rows


def _daily_similarity(meta, days, rows, path):
    forensic = verified_text(meta, "audit.csv", path)
    diagnostics = verified_text(meta, "diagnostics.json", path)
    if forensic is None or diagnostics is None:
        return False
    keys_seen, counter = set(), defaultdict(Counter)
    rules = meta["rules"]
    for r in csv_rows(forensic, ("date", "stock_code", "selected", "reason", "distance", "shortlisted", "condition_result")):
        key = r["date"], r["stock_code"]
        if (key in keys_seen or key not in rows or (int(r["selected"]), r["reason"]) != rows[key]
                or r["shortlisted"] not in ("0", "1")):
            raise ValueError("相似度候选与逐行筛选证据冲突")
        keys_seen.add(key)
        counts = counter[key[0]]
        dist = float(r["distance"]) if r["distance"] else None
        if dist is not None and (not isfinite(dist) or dist < 0):
            raise ValueError("相似距离无效")
        eligible = dist is not None and (rules["max_distance"] is None or dist <= rules["max_distance"])
        short = r["shortlisted"] == "1"
        outcome = r["condition_result"]
        if (short and not eligible) or (r["selected"] == "1" and (not short or outcome != "pass")):
            raise ValueError("相似候选入选与距离或条件证据冲突")
        counts["distance_eligible_n"] += int(eligible)
        counts["shortlisted_n"] += int(short)
        if rules["conditions"] and eligible and (rules["condition_stage"] == "before_top_k" or short):
            if outcome not in ("pass", "fail", "missing"):
                raise ValueError("相似度逐行条件结果不合法")
            counts["condition_input_n"] += 1
            counts[f"condition_{outcome}_n"] += 1
    if keys_seen != rows.keys():
        raise ValueError("相似度逐行筛选证据未覆盖候选")
    raw_days = object_json(diagnostics)["dates"]
    if [d["date"] for d in raw_days] != [d["date"] for d in days]:
        raise ValueError("相似度伴随诊断日期轴冲突")
    from .candidate_audit import factor_labels
    labels = factor_labels([*rules["weights"], *(c["factor"] for c in rules["conditions"])])
    total_rows = Counter(d for d, _ in rows)
    for a, b in zip(days, raw_days):
        counts = counter[a["date"]]
        fields = ("distance_eligible_n", "shortlisted_n", "condition_input_n", "condition_pass_n", "condition_fail_n", "condition_missing_n")
        expected = {"input_pool_n": b["pool_count_before_prior"] + b["pool_scope_excluded"], "scoped_pool_n": b["pool_count_before_prior"],
                    "match_pool_n": b["pool_count"], "fit_rows_n": b["fit_count"], "shortlisted_n": b["shortlist_count"],
                    "selected_n": b["selected_count"], "condition_outcomes": b["condition_outcomes"], "no_filter_effect": b["no_filter_effect"],
                    "denominators": [{"factor": labels[k], "fit_n": v["fit_n"]} for k,v in b["features"].items()]}
        if any(a[k] != counts[k] for k in fields) or any(a[k] != v for k,v in expected.items()) or total_rows[a["date"]] > a["match_pool_n"]:
            raise ValueError("相似度脱敏计数与逐行证据或诊断冲突")
        if any(a[k] != b[k] for k in fields if k != "shortlisted_n"):
            raise ValueError("相似度条件诊断与逐日摘要冲突")
    return True


def _daily_change(meta, days, rows, path):
    daily = verified_text(meta,"daily.csv",path)
    events = verified_text(meta,"events.csv",path)
    pools = verified_text(meta,"pools.csv",path)
    evaluated = Counter(d for d,_ in rows)
    unknown_min = Counter(d for (d,_),(_,why) in rows.items() if why == "unknown_condition")
    for line in days:
        d = line["date"]
        if (("evaluated_n" in line and line["evaluated_n"] != evaluated[d]) or
                ("unknown_condition_n" in line and not unknown_min[d] <= line["unknown_condition_n"] <= evaluated[d]-line["selected_n"])):
            raise ValueError("因子变化评估分母或未知数量与候选 CSV 冲突")
    if any(x is None for x in (daily,events,pools)):
        return False
    fields = ('original_pool_n','filter_selected_n','filter_outside_original_n','evaluated_n','selected_n','unknown_condition_n')
    decoded = [{"date": r["date"], **{k: int(r[k]) if r[k] else None for k in fields}} for r in csv_rows(daily,('date',*fields))]
    if meta.get("daily") != decoded or decoded != [{k: r[k] for k in ('date',*fields)} for r in days]:
        raise ValueError("因子变化逐日计数摘要与 daily.csv 冲突")
    rules = {r["id"]: r for r in meta["rules"]}
    by_key, by_day = defaultdict(dict), Counter()
    for r in csv_rows(events,('date','stock_code','rule_id','outcome','factor','window','periods','metric','op','threshold')):
        key = r["date"],r["stock_code"]
        rid, decision = r["rule_id"], r["outcome"]
        rule = rules.get(rid)
        if (key not in rows or rule is None or rid in by_key[key] or decision not in ('pass','fail','unknown')
                or any(r[k] != rule[k] for k in ('factor','window','metric','op'))
                or int(r['periods']) != rule['periods'] or float(r['threshold']) != rule['value']):
            raise ValueError("因子变化条件事件与候选或规则冲突")
        by_key[key][rid] = decision
        by_day[key[0],rid,decision] += 1
    unknown = Counter()
    for key, (flag, reason) in rows.items():
        decisions = by_key.get(key,{})
        vals = decisions.values()
        why = 'condition_failed' if 'fail' in vals else 'unknown_condition' if 'unknown' in vals else 'all_conditions_pass'
        if decisions.keys() != rules.keys() or flag != int(why == 'all_conditions_pass') or reason != why:
            raise ValueError("因子变化逐行入选与条件事件冲突")
        unknown[key[0]] += int('unknown' in vals)
    from .candidate_audit import factor_labels
    labels = factor_labels(meta["factor_definitions"])
    denom_fields = ('previous_date','window','periods','current_pool_n','previous_pool_n','fixed_pool_n','current_missing_original_pool','current_unknown_industry')
    denom = defaultdict(list)
    for r in csv_rows(pools,('date','factor',*denom_fields)):
        denom[r['date']].append({"factor": labels[r['factor']], **{k: (None if not r[k] else r[k] if k in ('previous_date','window') else int(r[k])) for k in denom_fields}})
    if set(denom) - {r['date'] for r in days}:
        raise ValueError("因子分母含日期轴外记录")
    for r in days:
        day = r['date']
        counts = []
        for i,rid in enumerate(rules,1):
            a,b,c = (by_day[day,rid,x] for x in ('pass','fail','unknown'))
            counts.append(dict(ordinal=i,rule_known_n=a+b,rule_pass_n=a,rule_fail_n=b,rule_unknown_n=c))
        if r['unknown_condition_n'] != unknown[day] or r['condition_outcomes'] != counts or r['denominators'] != denom[day]:
            raise ValueError("因子变化逐日评估分母或条件计数冲突")
    return True


def checked_evidence(meta, source, scope, rows, path, dates=None):
    from .candidate_rule_evidence import verify_rules
    axis = validate_dates(meta)
    expected = dict.fromkeys(axis, 0)
    for (day,_),(selected,_) in rows.items():
        expected[day] += selected
    if 'selected_count' in meta and (type(meta['selected_count']) is not int or meta['selected_count'] != sum(expected.values())):
        raise ValueError("候选顶层入选计数与 CSV 冲突")
    rules_verified = verify_rules(meta, source, rows, path)
    if meta.get('visibility') == 'private-local' or meta.get('original_pool',{}).get('private') is True:
        return None, False
    audit = read_candidate_audit(meta)
    if audit is None:
        return None, rules_verified
    verify_stage_selection(audit,source,scope,expected)
    companions = ('audit.csv','diagnostics.json') if source == 'stock-similarity' else ('daily.csv','events.csv','pools.csv')
    verify_audit_metadata(audit,meta,source,check_counts=all(name in meta.get('files',{}) for name in companions))
    latest = audit['stages'][-1]['days']
    verified = (_daily_similarity if source == 'stock-similarity' else _daily_change)(meta,latest,rows,path)
    return (read_candidate_audit(meta,dates) if verified and rules_verified else None), rules_verified
