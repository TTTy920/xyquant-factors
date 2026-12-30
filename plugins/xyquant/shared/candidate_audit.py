"""Path- and security-free rule/count audit for chaining already verified candidate bundles."""
from __future__ import annotations

from datetime import date
from html import escape
import json
from math import isfinite
import re

SCHEMA = "xyquant-candidate-audit-v1"
EP_NOTE = "EP 原值较前期升高不等于盈利改善；比值也可能因价格下降而上升。滞后差值不是连续逐日上涨。"
SIMILARITY_NOTE = "相似度仅指所列特征在指定参考池内的距离，不代表同业、同主题或投资建议。"
PUBLIC_FACTORS = frozenset("ROE_TTM EP_TTM CFROE_TTM OCF2OperProfit_TTM EP_TTM_Deducted Amount_20D_Avg CloseTrend_240D_Reg FloatCap InventoryTurnover Revenue_TTM_YoY".split())
POOL_KINDS = frozenset("authorized index industry peers watchlist supplied observed daily private sector static".split())
COUNT_KEYS = frozenset("factor_rows pool_keys industry_keys original_pool_n filter_selected_n filter_outside_original_n evaluated_n selected_n unknown_condition_n rule_known_n rule_pass_n rule_fail_n rule_unknown_n current_pool_n previous_pool_n fixed_pool_n current_missing_original_pool current_unknown_industry fit_n input_pool_n scoped_pool_n match_pool_n fit_rows_n distance_eligible_n shortlisted_n condition_input_n condition_pass_n condition_fail_n condition_missing_n pass fail missing".split())
_RULE_KEYS = frozenset("method weights conditions op rhs value factor min_reference min_match_features min_coverage correlation_threshold max_distance ridge condition_stage reference_complete reference_target percentile_convention distance_scale matching_mode top_k window periods metric ordinal direction trailing unit raw_scale factors clauses".split())
_KEYS = COUNT_KEYS | _RULE_KEYS | frozenset("schema stages skill date previous_date security_scope id rule_version source excluded_rows pool_kind rules days denominators condition_outcomes no_filter_effect".split())
_TOKENS = PUBLIC_FACTORS | POOL_KINDS | frozenset(("stock-similarity factor-change ordinary_a authorized_a_cdr cn-a-code-scope-v1 explicit_config compatibility_default "
    "unknown percentile zscore mahalanobis cosine gt ge lt le target constant before_top_k after_top_k mid_ecdf average_rank_pct endpoint_rank_pct "
    "normalized_weights raw_weights partial complete trading month_end higher lower as_reported declared_unit_redacted % bps ratio percent yuan shares score "
    "delta directed_delta change_rate directed_change_rate acceleration streak breakout anomaly_z rank_delta rank_pct_delta fixed_rank_pct_delta pool_residual "
    "industry_rank_delta industry_rank_pct_delta fixed_industry_rank_pct_delta industry_pool_residual > >= < <= == !=").split()) | {SCHEMA}
_ALIAS = re.compile(r"factor_(?:[1-9]|[1-3][0-9]|40)")
_ISO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_PUBLIC_UNITS = (None, "%", "bps", "ratio", "percent", "yuan", "shares", "score")


def factor_labels(ids):
    return {key: key if key in PUBLIC_FACTORS else f"factor_{i}" for i, key in enumerate(dict.fromkeys(ids), 1)}


def similarity_rules_view(rules, labels=None):
    if labels is None:
        labels = factor_labels([*rules["weights"], *(c["factor"] for c in rules["conditions"])])
    return {**rules, "weights": {labels[f]: v for f, v in rules["weights"].items()},
            "conditions": [{**c, "factor": labels[c["factor"]]} for c in rules["conditions"]]}


def factor_change_rules_view(rules, definitions, labels=None):
    if labels is None:
        labels = factor_labels(definitions)
    return {"clauses": [{**{k: v for k, v in rule.items() if k != "id"}, "factor": labels[rule["factor"]], "ordinal": i}
                        for i, rule in enumerate(rules, 1)],
            "factors": {labels[f]: {**spec, "unit": spec["unit"] if spec["unit"] in _PUBLIC_UNITS else "declared_unit_redacted"}
                        for f, spec in definitions.items()}}


def scope_view(scope):
    return {"id": scope["id"], "rule_version": scope["rule_version"], "source": scope["source"],
            "excluded_rows": {k: int(v) for k, v in scope["excluded_rows"].items() if k in COUNT_KEYS}}


def pool_kind(pool):
    kind = pool.get("kind", pool.get("type"))
    return kind if kind in POOL_KINDS else "unknown"


def _verify(value, depth=0):
    if depth > 10:
        raise ValueError("候选审计嵌套过深")
    if value is None or type(value) in (bool, int):
        return
    if type(value) is float and isfinite(value):
        return
    if isinstance(value, str):
        if value in _TOKENS or _ALIAS.fullmatch(value):
            return
        if _ISO.fullmatch(value) and date.fromisoformat(value).isoformat() == value:
            return
    elif isinstance(value, list) and len(value) <= 3000:
        for item in value:
            _verify(item, depth + 1)
        return
    elif isinstance(value, dict) and len(value) <= 64:
        for key, item in value.items():
            if key not in _KEYS and key not in PUBLIC_FACTORS and not _ALIAS.fullmatch(key):
                raise ValueError("候选审计含不受支持的键")
            _verify(item, depth + 1)
        return
    raise ValueError("候选审计含不受支持的值")


def read_candidate_audit(meta, dates=None):
    """Validate the fixed wire format; absence means legacy, never fabricated metrics."""
    if "candidate_audit" not in meta:
        return None
    audit = meta["candidate_audit"]
    _verify(audit)
    if (not isinstance(audit, dict) or set(audit) != {"schema", "stages"} or audit["schema"] != SCHEMA
            or not isinstance(audit["stages"], list) or not 1 <= len(audit["stages"]) <= 16):
        raise ValueError("候选审计格式或阶段数无效")
    filter_dates = None if dates is None else set(dates)
    stages = []
    for stage in audit["stages"]:
        if (not isinstance(stage, dict) or set(stage) != {"skill", "security_scope", "pool_kind", "rules", "days"}
                or stage["skill"] not in ("stock-similarity", "factor-change") or not isinstance(stage["days"], list)
                or not isinstance(stage["rules"], dict) or not isinstance(stage["security_scope"], dict)
                or stage["security_scope"].get("id") not in ("ordinary_a", "authorized_a_cdr")):
            raise ValueError("候选审计阶段格式无效")
        days = stage["days"]
        if not all(isinstance(row, dict) and isinstance(row.get("date"), str) and _ISO.fullmatch(row["date"]) for row in days):
            raise ValueError("候选审计日期无效")
        axis = [row["date"] for row in days]
        if axis != sorted(set(axis)) or set(axis) - set(meta.get("date_axis", axis)):
            raise ValueError("候选审计日期超出上游日期轴或无序")
        stages.append({**stage, "days": [row for row in days if filter_dates is None or row["date"] in filter_dates]})
    return {"schema": SCHEMA, "stages": stages}


def verify_stage_selection(audit, source, security, selected_counts):
    if audit is None:
        return
    last = audit["stages"][-1]
    observed = {item["date"]: item.get("selected_n") for item in last["days"]}
    if (last["skill"] != source or last["security_scope"]["id"] != security
            or any(type(n) is not int for n in observed.values()) or observed != selected_counts):
        raise ValueError("候选审计与已校验候选的来源、证券范围或逐日入选计数不一致")


def verify_audit_metadata(audit, meta, source, *, check_counts=True):
    """The summary may describe verified metadata, never override it."""
    if audit is None:
        return
    last = audit["stages"][-1]
    original = meta.get("original_pool", meta.get("pool", {}))
    try:
        if source == "stock-similarity":
            expected = similarity_rules_view(meta["rules"])
        elif source == "factor-change":
            expected = factor_change_rules_view(meta["rules"], meta["factor_definitions"])
        else:
            raise ValueError("不支持此来源的候选审计")
        security = scope_view(meta["security_scope"])
    except (AttributeError, KeyError, TypeError) as exc:
        raise ValueError("无法核对脱敏摘要所对应的规则元数据") from exc
    if (last["skill"] != source or last["rules"] != expected or last["pool_kind"] != pool_kind(original)
            or last["security_scope"] != security):
        raise ValueError("候选脱敏摘要与规则、原池或证券范围元数据冲突")
    if source != "stock-similarity" or not check_counts:
        return
    for row in last["days"]:
        outcomes = row.get("condition_outcomes")
        count = row.get("condition_input_n")
        totals = [row.get(f"condition_{key}_n") for key in ("pass", "fail", "missing")]
        if (type(count) is not int or count < 0 or not all(type(n) is int and n >= 0 for n in totals)
                or sum(totals) != count or row.get("no_filter_effect") is not (count > 0 and totals[0] == count)
                or not isinstance(outcomes, list) or len(outcomes) != len(expected["conditions"])
                or (not outcomes and count) or (outcomes and row["selected_n"] > totals[0])):
            raise ValueError("候选脱敏摘要中二次条件计数不一致")
        for i, outcome in enumerate(outcomes, 1):
            if (not isinstance(outcome, dict) or set(outcome) != {"ordinal", "pass", "fail", "missing"}
                    or type(outcome["ordinal"]) is not int or outcome["ordinal"] != i):
                raise ValueError("候选脱敏摘要中二次条件顺序不一致")
            values = [outcome[k] for k in ("pass", "fail", "missing")]
            if (any(type(n) is not int or n < 0 for n in values) or sum(values) != count
                    or values[0] < totals[0] or values[2] > totals[2] or (len(outcomes) == 1 and values != totals)):
                raise ValueError("候选脱敏摘要中逐条二次条件计数不一致")


def append_stage(prior, stage, axis):
    audit = {"schema": SCHEMA, "stages": [*(prior["stages"] if prior else []), stage]}
    return read_candidate_audit({"candidate_audit": audit, "date_axis": axis})


def render_candidate_audit(audit):
    """Render only the same path-free audit delivered to downstream consumers."""
    audit = read_candidate_audit({"candidate_audit": audit}) if audit is not None else None
    if audit is None:
        return "<p>上游未提供结构化脱敏规则与分母（旧候选包）。</p>"
    blocks = ["<h2>串联规则、筛选计数与有效分母（脱敏）</h2>"]
    for stage in audit["stages"]:
        days = stage["days"]
        blocks.append(f'<details open><summary>{escape(stage["skill"])} · {escape(stage["security_scope"]["id"])} · {escape(stage["pool_kind"])}</summary>')
        note = SIMILARITY_NOTE if stage["skill"] == "stock-similarity" else EP_NOTE
        blocks.append(f"<p>{escape(note)}</p>")
        if stage["skill"] == "stock-similarity" and any(day.get("condition_input_n", 0) for day in days):
            if all(day.get("no_filter_effect") for day in days if day.get("condition_input_n", 0)):
                count = sum(day["condition_input_n"] for day in days)
                blocks.append(f"<p>二次条件在已评估样本中 {count}/{count} 全部通过，没有额外筛选效果。</p>")
            for i, condition in enumerate(stage["rules"].get("conditions", []), 1):
                if condition.get("factor") != "CFROE_TTM":
                    continue
                outcomes = [r for day in days for r in day.get("condition_outcomes", []) if r["ordinal"] == i]
                count = sum(r["pass"] for r in outcomes)
                if count and not any(r["fail"] or r["missing"] for r in outcomes):
                    blocks.append(f"<p>CFROE_TTM 条件 #{i}：{count}/{count} 全部通过，没有额外筛选效果。</p>")
        blocks.append('<p>规则与范围（未知自定义因子名用序号代替）：</p><pre>' + escape(json.dumps(
            {"security_scope": stage["security_scope"], "rules": stage["rules"]}, ensure_ascii=False, indent=2)) + '</pre>')
        keys = list(dict.fromkeys(key for row in days for key in row))
        headers = ''.join(f'<th>{escape(k)}</th>' for k in keys)
        def cell(row, key):
            value = row.get(key)
            return escape(json.dumps(value, ensure_ascii=False, separators=(',', ':'))) if value is not None else '—'
        rows = ''.join('<tr>' + ''.join(f'<td>{cell(row, k)}</td>' for k in keys) + '</tr>' for row in days)
        blocks.append(f'<table><thead><tr>{headers}</tr></thead><tbody>{rows}</tbody></table></details>')
    return '\n'.join(blocks)
