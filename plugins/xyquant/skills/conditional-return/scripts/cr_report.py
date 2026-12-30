from __future__ import annotations

from html import escape
from itertools import islice
import json

from openpyxl import Workbook

from cr_io import csv_write, dump, sha

EVENT_FIELDS = "date stock_code session horizon entry_date exit_date status split return_value entry_price exit_price unconditional_pool_n unconditional_valid_n unconditional_mean matched_pool_n matched_valid_n matched_mean industry_available unconditional_excess matched_excess".split()
PATH_FIELDS = "session_after_entry group events valid mean p10 median p90".split()
DAY_FIELDS = "date pool_n known_n selected_n rule_missing_n membership_unknown_n".split()
CI_METHOD = {"estimator": "nonoverlapping_trading_session_block_percentile_bootstrap", "resamples": 1200,
             "level": 0.95, "minimum_nonempty_blocks": 8, "block_length": "max(configured_block, holding_sessions + entry_lag + 1)"}
CI_NOTE = ("95% 百分位区块自助法，按完整连续交易日块重抽样 1200 次，保持同日横截面；块长为设定值与持有期加进场延迟加 1 的较大者。"
           "报告含有效事件的非重叠日期块数，不是已证实的独立样本数；少于 8 个时不报告区间。未校正跨区块依赖、多重试验或反复试参。")
MATURITY_NOTE = "各组贡献 = 组收益和／后评价有效总数；各组贡献之和等于后期均值。后成熟组只计较早截止未成熟、较晚截止有效的同键事件。"
LIMITS = ("仅为已选样本的描述性历史观察，不说明因果、可成交性或未来收益。两级相似和因子条件并不意味着同业、同主题或基本面改善。"
          "截尾改变有效样本构成；后成熟组贡献是加权算术分解，不表示信号效果。零涨跌不保证可成交。")
ALIAS = {"label":"固定口径", "cutoff":"评价截止", "price_covered_through":"有效行情截至", "horizon":"持有交易日",
         "events":"事件总数", "stocks":"股票数", "repeat_rate":"超出每股首次的比例", "repeat_within_5_rate":"距上次触发≤5日比例",
         "suppressed_events":"相对原始事件排除数", "valid":"有效分母", "valid_stocks":"有效股数", "immature_entry":"未到入场",
         "immature_exit":"未到退出", "missing_entry":"入场缺价", "missing_exit":"退出缺价", "mean":"事件均值", "median":"中位数",
         "up_frequency":"上涨频率", "date_block_sessions":"块长", "effective_date_blocks":"有效日期块", "mean_ci_low":"均值区间下端",
         "mean_ci_high":"均值区间上端", "up_ci_low":"上涨率区间下端", "up_ci_high":"上涨率区间上端", "ci_status":"区间状态",
         "from_cutoff":"初始截止", "to_cutoff":"后评价截止", "already_valid_n":"初次已有效数", "already_valid_mean":"初次已有效组均值",
         "already_valid_contribution":"初次已有效组贡献", "newly_matured_n":"后成熟数", "newly_matured_mean":"后成熟组均值",
         "newly_matured_contribution":"后成熟组贡献", "other_new_valid_n":"其它新增有效数", "other_new_valid_mean":"其它新增组均值",
         "other_new_valid_contribution":"其它新增组贡献", "later_valid":"后期有效总数", "later_mean":"后期总均值",
         "still_immature":"仍未到期", "later_missing":"后期缺价"}
PCT = {"repeat_rate", "repeat_within_5_rate", "mean", "median", "up_frequency", "mean_ci_low", "mean_ci_high", "up_ci_low", "up_ci_high",
       "already_valid_mean", "already_valid_contribution", "newly_matured_mean", "newly_matured_contribution", "later_mean",
       "other_new_valid_mean", "other_new_valid_contribution"}
SENS_DISPLAY = "cutoff label horizon events stocks repeat_rate repeat_within_5_rate suppressed_events valid valid_stocks immature_entry immature_exit missing_entry missing_exit mean median up_frequency date_block_sessions effective_date_blocks mean_ci_low mean_ci_high up_ci_low up_ci_high ci_status".split()
MATURE_DISPLAY = "from_cutoff to_cutoff label horizon already_valid_n already_valid_mean already_valid_contribution newly_matured_n newly_matured_mean newly_matured_contribution other_new_valid_n other_new_valid_mean other_new_valid_contribution later_valid later_mean still_immature later_missing".split()


def _sheet(book, name, fields, rows):
    iterator = iter(rows)
    ws = book.create_sheet(name)
    ws.append(fields)
    for row in islice(iterator, 1_048_575):
        ws.append(["'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@")) else v for v in row])
    return next(iterator, None) is not None


def _json(v):
    return json.dumps(v, ensure_ascii=False, separators=(", ", ": "))


def _text(key, value):
    if value is None:
        return "—"
    if key == "ci_status":
        return "已报告" if value == "reported" else "不报：有效块<8"
    if key in PCT:
        return f"{value:.2%}"
    return f"{value:.6g}" if isinstance(value, float) else str(value)


def _html_table(fields, rows, display=False):
    lines = ["<table><thead><tr>", *(f"<th>{escape(ALIAS.get(k,k) if display else k)}</th>" for k in fields), "</tr></thead><tbody>"]
    for r in rows:
        lines.extend(["<tr>", *(f"<td>{escape(_text(k if display else '', r.get(k)))}</td>" for k in fields), "</tr>"])
    lines.append("</tbody></table>")
    return "".join(lines)


def _rule_text(stage):
    if stage["status"] != "reported":
        return "未知：没有收到可核验的上游结构化规则；不从候选名单推断。"
    rules = stage["rules"]
    hints = []
    if stage["source"] == "factor-change" and isinstance(rules, list):
        for term in rules:
            if isinstance(term, dict) and term.get("metric") == "delta" and term.get("window") == "trading":
                hints.append(f'{term.get("factor", "未知")}（当日原值 − 恰好 {term.get("periods", "未知")} 个交易日前原值）'
                             f' {term.get("op", "未知")} {term.get("value", "未知")}；不是连续多日上涨。')
    if stage["source"] == "stock-similarity" and isinstance(rules, dict) and rules.get("method") == "percentile":
        timing = {"after_top_k": "取最近候选后", "before_top_k": "排名前"}.get(rules.get("condition_stage"), "阶段未知")
        weights = rules.get("weights")
        fields = ('、'.join(f'{k}（权重 {v}）' for k, v in weights.items()) if isinstance(weights, dict) else '') or "未知因子"
        hints.append(f'按 {fields} 的分位加权欧氏距离排序，最多取 {rules.get("top_k", "未知")} 只。')
        if rules.get("percentile_convention") == "endpoint_rank_pct" and rules.get("reference_target") is True:
            hints.append("参考池内用（平均名次−1）／（有效数−1），包含目标。")
        conditions = rules.get("conditions")
        if isinstance(conditions, list) and conditions and all(isinstance(t, dict) for t in conditions):
            ops = {"gt": ">", "ge": "≥", "lt": "<", "le": "≤"}
            terms = []
            for term in conditions:
                factor = term.get("factor", "未知")
                rhs = "目标的同一因子原值" if term.get("rhs") == "target" else term.get("value", "未知")
                terms.append(f'{factor} 原值 {ops.get(str(term.get("op")), "未知比较")} {rhs}')
            hints.append(f'{timing}判定附加条件：' + ' 且 '.join(terms) + '。')
    if stage["source"] == "factor-change" and isinstance(rules, list) and any(
        isinstance(term, dict) and term.get("factor") == "EP_TTM" for term in rules
    ):
        hints.append("EP_TTM 升高不等于盈利改善，也可能由价格下降造成。")
    return " ".join(hints) + (" " if hints else "") + _json(rules)


def _stage_evidence(stage, counts):
    coverage = stage["date_coverage"]
    parts = [f'元数据 SHA256：{stage["metadata_sha256"] or "无"}；版本：{stage["version"] or "未知"}。',
             '上游研究池：' + (_json(stage["original_pool"]) if stage["original_pool"] else "未知") + '。',
             '上游证券范围：' + (_json(stage["security_scope"]) if stage["security_scope"] else "未知") + '。',
             (f'上游覆盖 {coverage["start"]} 至 {coverage["end"]}（{coverage["sessions"]} 个交易日），截止 {coverage["as_of"]}。'
              if coverage else "上游日期范围未知。")]
    if stage["source"] == "factor-change":
        parts.append("因子声明（null 表示未知）：" + (_json(stage["factor_definitions"]) if stage["factor_definitions"] else "未知") + "。")
    if counts is None:
        parts.append("脱敏计数证据未知；不由入选名单反推上游参考池或条件通过率。")
    else:
        names = {"evaluated_n": "评估行", "selected_n": "入选行", "unknown_condition_n": "条件未判定行",
                 "filter_selected_n": "前序入选行", "filter_outside_original_n": "前序入选但不在原池行",
                 "condition_input_n": "附加条件输入行", "condition_pass_n": "通过", "condition_fail_n": "未通过", "condition_missing_n": "未判定"}
        evidence = [f"{name} {counts[key]}" for key, name in names.items() if key in counts]
        if "reference_fit_n_range" in counts:
            lo, hi = counts["reference_fit_n_range"]
            evidence.append(f"每日拟合参考池 {lo}–{hi} 行")
        parts.append(f'上游脱敏计数摘要（本次日期窗 {counts["dates"]} 个交易日，仅证据，不替代规则）：' + "；".join(evidence) + "。")
        if counts.get("condition_all_passed"):
            parts.append("附加条件在这段日期对已送入的候选全部通过，没有缩小该候选集；不能外推。")
    return " ".join(parts)


def _study_rows(meta):
    study, scope = meta["study"], meta["security_scope"]
    pool = meta["pool"]
    baseline = ("上游当日实际评估的候选名单，不是全市场指数；含事件股本身。"
                if pool["kind"] == "upstream_evaluated" else "同信号日配置原池的有效收益，含事件股；不是市场指数。")
    info = [
        ("信号日期", f'{meta["start"]} – {meta["end"]}（{len(meta["date_axis"])} 个交易日）'),
        ("证券范围", f'{scope["id"]} ({scope["rule_version"]})；{scope["code_rule"]}；{scope["coverage_limit"]}'),
        ("研究池", f'{pool["id"]} / {pool["kind"]}；独立历史上市筛选：{"是" if study["historical_listing_filter"] else "否"}'),
        ("主报告触发规则", f'trigger={study["trigger"]}；cooldown={study["cooldown"]} 交易日；overlap={study["overlap"]}。'
                             'first 每股仅首个；edge 仅每轮连续命中的首日；every 审查每个日期／代码；drop 禁止同股最长持有期重叠。'),
        ("固定敏感性", '同一原始日期／代码事件并排展示：每次触发、每股首次、距上次接纳信号≤5交易日不再接纳。三列均允许收益重叠，不按结果择优。'),
        ("重复率", '超出每股首次的事件数／该口径接纳事件；距同股上次接纳触发≤5交易日的事件数／该口径接纳事件。'),
        ("入场和持有", f'信号收盘后观察，第 {study["entry_lag"]} 个交易日收盘入场；入场后第 {", ".join(map(str, study["horizons"]))} 个交易日收盘退出，复权价比值减一。'),
        ("评价截止", ', '.join(study["evaluation_cutoffs"]) or "仅当日名单，不评价历史收益"),
        ("各截止的有效行情", '；'.join(f'{row["cutoff"]} → {row["price_covered_through"] or "无"}' for row in study["cutoff_price_coverage"]) or "无"),
        ("缺价与截尾", '未到入场、未到退出、已到期但入场缺价、已到期但退出缺价分别计数；均不填零，也不进入有效收益分母。'),
        ("无条件对照", baseline),
        ("同行业对照", '信号日前最近整张分类快照，同日原池中同业且确认未命中，事件自身收益有效才做配对。'),
        ("区间", CI_NOTE),
        ("推断限制", LIMITS + (' 因子观测日不是发布／修订时点，不能宣称严格 PIT。' if meta["availability_status"] == "observation_only" else ' 未独立核验源端修订历史。')),
    ]
    if meta["mode"] != "daily":
        info[3:7] = [("模式", "仅当日名单，以下不做历史入场、持有或政策对比。")]
    if study["oos_start"]:
        info.append(("样本外", f'起始 {study["oos_start"]}；{ "用户声明先冻结，未经独立验证" if study["oos_rule_frozen_user_declaration"] else "时间切片，未声明先冻结，不是独立样本外验证" }。'))
    # Only an authoritative stage with its own verified metadata may be paired with counts.
    definition = meta["signal_definition"]
    for i, stage in enumerate(definition["levels"], 1):
        info.append((f'信号步骤 {i} / {stage["source"]}',
                     (f'目标 {stage["target_code"]}；' if stage["target_code"] else '') + _rule_text(stage)))
        if stage["source"] != "conditional-return" or stage["metadata_sha256"]:
            counts = next((s for s in definition["stage_count_evidence"] if s["source"] == stage["source"]), None) if stage["metadata_sha256"] else None
            info.append((f'步骤 {i} 范围与证据', _stage_evidence(stage, counts)))
    if meta["no_result_reason"]:
        reasons = {"no_evaluable_pool": "全期无可评估股票", "no_known_decisions": "全期无法判定条件",
                   "no_selected_signals": "有已知条件结果，但没有入选信号"}
        info.append(("无结果", reasons[meta["no_result_reason"]] + "；保留日期轴和计数，不计算收益，也不填零。"))
    elif len(study["evaluation_cutoffs"]) > 1:
        info.append(("后成熟贡献", MATURITY_NOTE))
    return info


def _markdown_table(fields, rows):
    header = [ALIAS.get(k, k) for k in fields]
    output = ["| " + " | ".join(header) + " |", "|" + "---|" * len(fields)]
    output.extend("| " + " | ".join(_text(k, r.get(k)) for k in fields) + " |" for r in rows)
    return "\n".join(output)


def _dialogue(out, info, cases, maturity):
    text = "# 条件收益｜客户可读摘要\n\n" + "\n".join(f"- **{k}：** {v}" for k, v in info)
    if cases:
        fields = "cutoff label horizon events stocks repeat_rate repeat_within_5_rate valid immature_entry immature_exit missing_entry missing_exit mean median up_frequency effective_date_blocks mean_ci_low mean_ci_high ci_status".split()
        text += "\n\n## 固定敏感性（不可择优）\n\n" + _markdown_table(fields, cases)
    if maturity:
        fields = "from_cutoff to_cutoff label horizon already_valid_n already_valid_mean newly_matured_n newly_matured_mean newly_matured_contribution other_new_valid_n other_new_valid_contribution later_valid later_mean".split()
        text += "\n\n## 后成熟贡献（早段、后段来自同一信号和事件指纹）\n\n" + _markdown_table(fields, maturity)
    text += "\n\n更详见 report.xlsx、report.json 和 events.csv。\n"
    with (out / "dialogue.md").open("x", encoding="utf-8", newline="\n") as f:
        f.write(text)


def write_report(out, meta, days, events, stats, path_rows, status, cases, maturity):
    summary_fields = list(stats[0]) if stats else ["pool", "horizon", "group", "measure", "events", "valid"]
    tables = [("daily", DAY_FIELDS, days), ("events", EVENT_FIELDS, events), ("summary", summary_fields, stats), ("path", PATH_FIELDS, path_rows)]
    if cases:
        tables.append(("sensitivity", list(cases[0]), cases))
    if maturity:
        tables.append(("maturity_contribution", list(maturity[0]), maturity))
    info = _study_rows(meta)
    primary = meta["primary_event_sample"]
    if primary is not None:
        info.append(("主报告事件", f'原始触发 {meta["event_counts"].get("raw_triggers", 0)} 次，接纳 {primary["events"]} 个事件、{primary["stocks"]} 只股票；'
                                  f'超出每股首次 {_text("repeat_rate", primary["repeat_rate"])}，距上次触发≤5日 {_text("repeat_within_5_rate", primary["repeat_within_5_rate"])}。'))
    book = Workbook(write_only=True)
    _sheet(book, "规则与口径", ["项目", "说明"], info)
    truncated = []
    for name, fields, data in tables:
        csv_write(out / f"{name}.csv", fields, ([r.get(k) for k in fields] for r in data))
        headers = [ALIAS.get(k, k) for k in fields] if name in {"sensitivity", "maturity_contribution"} else fields
        if _sheet(book, name, headers, ([r.get(k) for k in fields] for r in data)):
            truncated.append(name)
    book.save(out / "report.xlsx")
    dump(out / "report.json", {"status": status, "research_only": True, "metadata": "metadata.json", "events": meta["event_counts"],
                                "signal_definition": meta["signal_definition"], "range": {"start": meta["start"], "end": meta["end"], "as_of": meta["as_of"]},
                                "security_scope": meta["security_scope"], "pool": meta["pool"], "study": meta["study"], "primary_event_sample": primary,
                                "availability_status": meta["availability_status"], "point_in_time": meta["point_in_time"], "missing": meta["missing"],
                                "no_result_reason": meta["no_result_reason"],
                                "context": [{"label": k, "text": v} for k,v in info], "ci_method": CI_METHOD, "non_causal": True,
                                "sensitivity": cases, "maturity_contribution": maturity, "xlsx_truncated_sheets": truncated,
                                "summary": stats, "path": path_rows})
    _dialogue(out, info, cases, maturity)
    methodology = "<dl>" + "".join(f"<dt>{escape(k)}</dt><dd>{escape(v)}</dd>" for k, v in info) + "</dl>"
    sens_table = ('<h2>固定三口径：同一原始事件</h2><div class="scroll">' + _html_table(SENS_DISPLAY, cases, True) + '</div>') if cases else ""
    maturity_table = ('<h2>不同截止：后成熟事件的算术贡献</h2><p>' + escape(MATURITY_NOTE) + '</p>'
                      '<div class="scroll">' + _html_table(MATURE_DISPLAY, maturity, True) + '</div>') if maturity else ""
    report = (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        '<title>条件收益研究</title><style>body{font:16px system-ui;max-width:1160px;margin:2em auto;padding:0 1em}'
        'table{border-collapse:collapse;margin:1em 0;font-size:13px}th,td{border:1px solid #ccc;padding:.35em;text-align:right}'
        'thead{background:#edf3f9}dt{font-weight:bold}dd{margin:0 0 .65rem;overflow-wrap:anywhere}a{margin-right:1em}.scroll{overflow:auto}</style>'
        '<h1>条件收益研究</h1><p>授权范围内的历史统计，并非未来承诺。</p>'
        '<p><a href="report.xlsx">Excel</a><a href="dialogue.md">对话摘要</a><a href="candidates.csv">候选名单</a><a href="events.csv">事件明细</a>'
        '<a href="summary.csv">分层与对照</a><a href="path.csv">收益路径 CSV</a><a href="daily.csv">日期与覆盖</a>'
        '<a href="metadata.json">元数据与 SHA256</a><a href="report.json">结果 JSON</a></p>'
        '<h2>信号、范围与收益规则</h2>' + methodology + sens_table + maturity_table +
        '<h2>主报告：全样本、逐年及样本外</h2><div class="scroll">' + _html_table(summary_fields, stats) + '</div>'
        '<h2>逐交易日收益路径</h2><p>各步分母会变化，不是组合净值。</p><div class="scroll">' + _html_table(PATH_FIELDS, path_rows) + '</div></html>'
    )
    with (out / "report.html").open("x", encoding="utf-8", newline="\n") as f:
        f.write(report)
    meta["files"] = {p.name: {"sha256": sha(p)} for p in sorted(out.iterdir()) if p.is_file()}
    dump(out / "metadata.json", meta)
