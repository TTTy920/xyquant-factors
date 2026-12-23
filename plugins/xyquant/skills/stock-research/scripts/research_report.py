"""Publishers for stock-research V1: Chinese summary, Markdown, offline SVG HTML, Excel, CSVs and metadata."""

import csv
from html import escape
from pathlib import Path
import shutil
import tempfile
from uuid import uuid4

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

from diagnosis import DIAGNOSIS_BOUNDARY_NOTE, FACTORS as DIAGNOSIS_FACTORS
from diagnosis_report import (
    BANDS as DIAG_BANDS,
    DECISIONS as DIAG_DECISIONS,
    HOLDINGS as DIAG_HOLDINGS,
    NEWS_COVERAGE as DIAG_NEWS_COVERAGE,
    factor_summary as diag_factor_summary,
    factor_table as diag_factor_table,
    holdings_table as diag_holdings_table,
    plain as diag_plain,
    snapshot as diag_snapshot,
    source_link as diag_source_link,
)
from research_engine import DIMENSIONS, canonical_digest, stable_json
from research_io import RESULTS, data_path


SEVERITY_CN = {"high": "高", "medium": "中", "info": "提示"}
STATUS_CN = {
    "success": "完成",
    "partial_success": "部分完成（存在缺数或待核查限制）",
    "no_result": "无可用量化结果",
}
FACTOR_STATUS_CN = {
    "scored": "已打分",
    "insufficient_peers": "同行有效不足20只，不打分",
    "insufficient_sample": "有效样本不足，不打分",
    "direction_unspecified": "目录方向未明确，不打分",
    "target_missing": "标的缺失",
    "missing_export": "缺少同日导出",
    "industry_disabled": "未启用行业",
    "industry_unknown": "行业未知，不打分",
    "no_valid_data": "截面无有效数据",
}


def safe_csv_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
        return "'" + value
    return value


def _md_cell(value):
    if value is None:
        return "—"
    return str(value).replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _fmt_num(value, digits=6):
    if value is None:
        return "—"
    if isinstance(value, int):
        return str(value)
    if value == 0:
        return "0"
    if abs(value) >= 1e-6:
        text = f"{value:.{digits}f}".rstrip("0").rstrip(".")
        return "0" if text in ("", "-0") else text
    return f"{value:.10f}".rstrip("0").rstrip(".")


def _fmt_factor_val(row):
    if row["value"] is None:
        return "—"
    if row.get("is_anomaly"):
        return repr(row["value"])
    return _fmt_num(row["value"])


def _industry_scheme(report_data):
    ind = report_data.get("industry_meta") or {}
    t = report_data.get("target") or {}
    return ind.get("classification") or t.get("industry_classification") or "申万一级"


def _target_industry(report_data):
    t = report_data.get("target") or {}
    return t.get("industry") or t.get("industry_sw1") or "未知"


def _factor_unit_and_anomaly_note(row):
    parts = []
    if row.get("is_anomaly"):
        parts.append(row.get("scale_anomaly_note") or "异常原值需核源（已原样保留，勿擅自缩放）")
    elif not row["unit_confirmed"]:
        parts.append("目录未明确单位/缩放（已原样保留原值，不猜测换算）")
    if row.get("is_statistical_extreme") and not row.get("is_anomaly"):
        parts.append("统计极值（超出全市场 P1–P99 / 5×IQR，非核源异常）")
    return "；".join(dict.fromkeys(parts))


def _format_filter_conditions(trace):
    rules = trace.get("filter_rules") or []
    observed = trace.get("conditions") or []
    items = []
    if rules:
        for idx, rule in enumerate(rules):
            kind_cn = "原始分位" if rule.get("kind") == "percentile" else "原值"
            text = f"{rule.get('id', '因子')} {kind_cn} {rule.get('op', '')} {rule.get('value', '')}".strip()
            if idx < len(observed) and isinstance(observed[idx], dict):
                obs = observed[idx]
                obs_parts = []
                if obs.get("value") is not None:
                    obs_parts.append(f"实测原值 {_fmt_num(obs['value'])}")
                if obs.get("percentile") is not None:
                    obs_parts.append(f"分位 {obs['percentile']:.2f}%")
                if obs_parts:
                    text += f"（{'，'.join(obs_parts)}）"
            items.append(text)
    elif observed:
        for idx, obs in enumerate(observed, 1):
            if isinstance(obs, dict):
                obs_parts = []
                if obs.get("value") is not None:
                    obs_parts.append(f"原值 {_fmt_num(obs['value'])}")
                if obs.get("percentile") is not None:
                    obs_parts.append(f"分位 {obs['percentile']:.2f}%")
                items.append(f"条件{idx}（{'，'.join(obs_parts)}）")
    return items


def _fmt_pct(value, suffix=""):
    if value is None:
        return "—"
    return f"{value:.2f}{suffix}"


def _fmt_rank(block):
    if block["status"] != "scored":
        return FACTOR_STATUS_CN.get(block["status"], block["status"])
    text = f"{block['rank']}/{block['valid_count']}"
    if (block.get("tie_count") or 0) > 1:
        text += f"（{block['tie_count']}只并列）"
    return text


def build_chinese_summary(report_data):
    """Concise, ready-to-display Chinese summary without unified buy/sell score or fabricated causality."""
    t = report_data["target"]
    cov = report_data["coverage_summary"]
    fin = report_data["financing"]
    trace = report_data["screening_trace"]
    rc = report_data["risk_counts"]
    ind_scheme = _industry_scheme(report_data)
    ind_label = _target_industry(report_data)

    mode_label = "选股结果追溯" if report_data["mode"] == "screening_trace" else "直接个股画像"
    lines = [
        f"【个股深度研究 V1 · {mode_label}】{t['name']}（{t['code']}）｜研究日 {report_data['research_day']}"
        f"（基准日 {report_data['as_of']}，滞后 {report_data['lag_days']} 天）｜{ind_scheme}：{ind_label}"
        f"（快照 {report_data['industry_meta'].get('date') or '无'}）。",
        f"状态：{STATUS_CN.get(report_data['status'], report_data['status'])}；"
        f"因子有效 {cov['valid_factors']}/{cov['requested_factors']} 项，"
        f"全市场可打分 {cov['market_scored_factors']} 项，{ind_scheme}同行可打分 {cov['peer_scored_factors']} 项"
        + (f"（{cov['peer_withheld_lt20_factors']} 项因同行有效不足 20 只按规则不打分）" if cov["peer_withheld_lt20_factors"] else "")
        + "。",
    ]
    if trace:
        bucket_cn = "边界同分待定" if trace["origin_bucket"] == "boundary" else "确定入选"
        tie = trace["tie_info"]
        cond_items = _format_filter_conditions(trace)
        cond_txt = "；原榜过滤条件：" + "、".join(cond_items) if cond_items else "；原榜过滤条件：无"
        lines.append(
            f"原选股榜冻结（SHA-256 已校验）：原榜日 {trace['screen_day']}，状态「{bucket_cn}」，"
            f"原榜名次 第 {trace['rank']} 名（总分 {trace['score']:.4f}，打分分母 {trace['denominator_common']} 只），"
            f"同分 {tie['same_score_count']} 只"
            + (f"，跨界待定组 {tie['boundary_group_count']} 只，剩余名额 {tie['remaining_slots']}" if tie["is_boundary_tie"] else "")
            + cond_txt
            + "。"
        )
    if fin["status"] == "available":
        change_txt = ""
        if fin["change_yuan_text"] is not None:
            change_txt = f"，区间（{fin['window_start']}→{fin['window_end']}）变动 {fin['change_yuan_text']} 元"
            if fin["change_pct"] is not None:
                change_txt += f"（{fin['change_pct']:+.2f}%）"
        lines.append(
            f"个股融资余额（独立标日 {fin['independent_date']}）：{fin['balance_yuan_text']} 元"
            f"（约 {fin['balance_yi']:.2f} 亿元{change_txt}）；{fin['float_cap_ratio_note']}。"
        )
    else:
        lines.append(f"个股融资余额：{fin['note']}。")

    anomalies = [r for r in report_data["factors"] if r.get("is_anomaly")]
    if anomalies:
        items_txt = "；".join(f"{r['id']}={repr(r['value'])}" for r in anomalies)
        lines.append(
            f"异常原值与未知量纲核源提示：{items_txt}。已原样保留存储值，请核对原始数据源与财报，"
            "切勿擅自缩放或据此断言实际营收/指标涨跌幅，不可编造原因。"
        )

    key_div = [c["summary"] for c in report_data["divergence"] if c["severity"] in ("high", "medium")]
    if key_div:
        lines.append("现金流与盈利质量重点观测：" + " ".join(key_div[:2]))
    elif report_data["divergence"]:
        lines.append("现金流与盈利质量观测：未触发高/中级别现金流或扣非背离告警，详见报告对照表。")
    else:
        lines.append("现金流与盈利质量观测：本次请求因子子集未包含现金流/扣非/存货对照所需因子，未触发对照检查。")

    if report_data["alerts"]:
        lines.append("时效与关键告警：" + " ".join(a["message"] for a in report_data["alerts"]))
    diag = report_data.get("diagnosis")
    if diag:
        verdict = diag["holding_decision"]
        hs = diag["holdings_summary"]
        ns = diag["news"]["status"]
        lines.append(
            f"【独立持仓诊断参考（规则 {verdict['policy']}，不影响上方画像结论）】"
            f"四因子判断：{DIAG_DECISIONS[verdict['status']]}（{diag_factor_summary(verdict)}）；"
            f"策略持仓：{hs['two_verified_snapshots']} 个策略可比两期，{hs['unknown_holding_state']} 个策略未知；"
            f"公开事件状态：{ns}。"
        )
    lines.append(
        f"待核查风险共 {rc['total']} 项（高 {rc['high']} / 中 {rc['medium']} / 提示 {rc['info']}）。"
        "本报告仅作多维度客观量化呈现与风险核查提示，不合成统一买卖评分，不虚构因果，不构成投资建议。"
    )
    return "\n".join(lines)


def render_markdown(report_data, summary_text):
    t = report_data["target"]
    fin = report_data["financing"]
    trace = report_data["screening_trace"]
    ind = report_data["industry_meta"]
    dis = report_data["disambiguation"]
    ind_scheme = _industry_scheme(report_data)
    ind_label = _target_industry(report_data)

    lines = [
        f"# 个股深度研究报告（V1）：{_md_cell(t['name'])}（{t['code']}）",
        "",
        "## 中文核心摘要",
        "",
        summary_text,
        "",
        "## 1. 标的消歧与数据口径",
        "",
        f"- **研究模式**：{'上游 factor-screening 追溯' if report_data['mode'] == 'screening_trace' else '直接画像'}",
        f"- **标的身份**：{_md_cell(t['name'])}（`{t['code']}`），消歧方式：`{dis['method']}`",
        f"- **研究截面日**：`{report_data['research_day']}`（日期模式：`{report_data['date_mode']}`；固定日不回退）",
        f"- **运行基准日 / 滞后**：`{report_data['as_of']}` / 滞后 **{report_data['lag_days']}** 个自然日"
        + ("（**触发 > 7 天滞后告警**）" if report_data["lag_days"] > 7 else ""),
        f"- **{ind_scheme}行业**：{_md_cell(ind_label)}（来源：{_md_cell(ind.get('source'))}，快照日：`{ind.get('date') or '无'}`，行业有效同行池：{t['peer_universe_count']} 只，同行打分硬门槛：≥ {report_data['policy']['peer_min_stocks']} 只）",
        f"- **隐私与取数边界**：默认不上传私有名单；因子截面与行业快照均采用无代码筛选（`codes=[]`）的授权全截面。",
        f"- **研究方法边界**：不合成统一买卖评分，不虚构经营因果；所有原值单位严格按 MCP 目录核对，未明确单位绝不猜测换算。",
        "",
    ]

    if trace:
        tie = trace["tie_info"]
        bucket_cn = "边界同分待定" if trace["origin_bucket"] == "boundary" else "确定入选"
        cond_items = _format_filter_conditions(trace)
        cond_line = "；".join(cond_items) if cond_items else "无前置过滤条件"
        lines += [
            "## 2. 上游选股榜冻结追溯（已校验 SHA-256）",
            "",
            f"- **原榜版本与摘要**：`{trace['screen_version']}` / `{trace['screen_sha256']}`（规范化摘要校验通过，原榜指标已冻结，未重算覆盖）",
            f"- **原榜日期 / 基准日**：`{trace['screen_day']}` / `{trace['screen_as_of']}`（滞后 {trace['screen_lag_days']} 天）",
            f"- **原榜池与分母**：池类型 `{trace['pool_type']}`"
            + (f"（{_md_cell(trace['pool_name'])}）" if trace.get("pool_name") else "")
            + f"，池总数 {trace['universe_count']} 只，**打分共同分母 {trace['denominator_common']} 只**，Top {trace['top']}",
            f"- **原榜过滤条件**：{_md_cell(cond_line)}"
            + (f"（过滤后通过 {trace['filtered']} 只）" if trace.get("filtered") is not None else ""),
            f"- **原榜结果归属**：**{bucket_cn}**，竞争名次 **第 {trace['rank']} 名**，冻结总分 **{trace['score']:.6f}**，原榜行业标签：{_md_cell(trace['industry_in_screen'])}",
            f"- **同分与边界记录**：同分组共 {tie['same_score_count']} 只（{', '.join(tie['same_score_codes'])}）；"
            + (
                f"跨界待定组并列第 {tie['boundary_group_rank']} 名，共 {tie['boundary_group_count']} 只待定，剩余名额 {tie['remaining_slots']}。"
                if tie["is_boundary_tie"]
                else f"未处于跨界同分待定组（原榜剩余名额 {tie['remaining_slots']}）。"
            ),
            "",
            "| 原榜打分因子 | 原值 | 方向分（0–100） | 加权贡献 | 原榜分母 |",
            "|---|---:|---:|---:|---:|",
        ]
        for fname, contrib in trace["contributions"].items():
            lines.append(
                f"| {_md_cell(fname)} | {_fmt_num(contrib.get('value'))} | "
                f"{_fmt_num(contrib.get('points'), 4)} | {_fmt_num(contrib.get('contribution'), 4)} | "
                f"{contrib.get('denominator', trace['denominator_common'])} |"
            )
        lines.append("")

    sec_idx = 3 if trace else 2
    lines += [
        f"## {sec_idx}. 双口径因子画像（同日授权全市场 vs {ind_scheme}同行）",
        "",
        f"说明：方向分位范围 0–100（100 表示该方向最优，0 表示最弱，采用平均并列秩）；"
        f"靠前位置% = 100 − 方向分位（越小越靠前）。{ind_scheme}同行有效样本不足 20 只时按硬规则不打分。",
        "",
        f"| 维度 | 因子 ID | 名称 | 目录单位 | 优先方向 | 原值 | 全市场名次/分母 | 全市场方向分位 | {ind_scheme}同行名次/分母 | 同行方向分位 | 备注 |",
        "|---|---|---|---|---|---:|---|---:|---|---:|---|",
    ]
    for r in report_data["factors"]:
        dir_cn = {"descending": "大值优先", "ascending": "小值优先"}.get(r["direction"], "未明确")
        notes = []
        hint = _factor_unit_and_anomaly_note(r)
        if hint:
            notes.append(hint)
        if r["market"]["note"]:
            notes.append(r["market"]["note"])
        if r["peer"]["note"]:
            notes.append(r["peer"]["note"])
        val_disp = _fmt_factor_val(r)
        lines.append(
            f"| {_md_cell(r['dimension_label'])} | `{r['id']}` | {_md_cell(r['name'])} | {_md_cell(r['unit_display'])} | "
            f"{dir_cn} | {val_disp} | {_md_cell(_fmt_rank(r['market']))} | "
            f"{_fmt_pct(r['market']['score_pct'])} | {_md_cell(_fmt_rank(r['peer']))} | "
            f"{_fmt_pct(r['peer']['score_pct'])} | {_md_cell('；'.join(dict.fromkeys(notes)) or '正常')} |"
        )

    anomalies = [r for r in report_data["factors"] if r.get("is_anomaly")]
    if anomalies:
        lines += [
            "",
            "> **异常原值与未知量纲核源提示**：以下因子触发公式域或量纲核源异常，表中均已按原始数值原样保留，未作任何缩放换算，请核查原始数据源与财报附注，严禁据此直接断言实际涨跌幅或编造原因：",
        ]
        for r in anomalies:
            lines.append(
                f"> - `{r['id']}`：原值 `{repr(r['value'])}`（目录单位：{_md_cell(r['unit_display'])}；"
                f"原因：{_md_cell('，'.join(r.get('anomaly_reasons') or []))}）。"
            )

    sec_idx += 1
    lines += [
        "",
        f"## {sec_idx}. 现金流背离与盈利/估值质量对照",
        "",
        "以下仅基于已验证的量化原值与截面位置作事实对照，不虚构任何未查证的业务或经营因果：",
        "",
    ]
    if report_data["divergence"]:
        for check in report_data["divergence"]:
            lines.append(f"### {check['title']}（级别：{SEVERITY_CN[check['severity']]}）")
            lines.append("")
            lines.append(f"- **量化观测**：{check['summary']}")
            lines.append("- **建议核查项**：" + "；".join(check["verification_items"]) + "。")
            lines.append("")
    else:
        lines.append("- 本次请求因子子集未包含现金流、扣非或存货对照所需因子，未触发对照检查。")
        lines.append("")

    sec_idx += 1
    lines += [
        f"## {sec_idx}. 个股融资余额（独立标日）",
        "",
        f"- **数据来源**：`query_market_observation(dataset=\"stock_financing\", metric=\"balance_yuan\")`"
        + (f"（版本 `{fin['data_version']}`）" if fin.get("data_version") else ""),
        f"- **状态**：`{fin['status']}` — {fin['note']}",
    ]
    if fin["status"] == "available":
        lines += [
            f"- **独立标日**：`{fin['independent_date']}`（相对研究日滞后 {fin['lag_from_research_day']} 天，相对基准日滞后 {fin['lag_from_as_of']} 天）",
            f"- **最新融资余额**：**{fin['balance_yuan_text']} 元**（约 **{fin['balance_yi']:.4f} 亿元**）",
            f"- **区间变动**：{fin['window_start']} 至 {fin['window_end']}，变动 "
            + (
                f"{fin['change_yuan_text']} 元（{fin['change_pct']:+.2f}%）"
                if fin["change_yuan_text"] is not None
                else "单点观测，无区间变化"
            ),
            f"- **与流通市值对比**："
            + (
                f"约占 FloatCap 的 {fin['float_cap_ratio_pct']:.2f}%（{fin['float_cap_ratio_note']}）"
                if fin["float_cap_ratio_pct"] is not None
                else fin["float_cap_ratio_note"]
            ),
            "",
            "| 独立观察日 | 融资余额（元，精确文本） | 融资余额（亿元） |",
            "|---|---:|---:|",
        ]
        for pt in fin["series"]:
            yi = f"{pt['balance_yuan'] / 1e8:.4f}" if pt["balance_yuan"] is not None else "—"
            lines.append(f"| {pt['date']} | {pt['balance_yuan_text'] or '缺失'} | {yi} |")
    lines.append("")

    sec_idx += 1
    lines += [
        f"## {sec_idx}. 待核查风险清单",
        "",
        "| 编号 | 类别 | 级别 | 风险项 | 量化/口径依据 | 建议核查动作 |",
        "|---|---|---|---|---|---|",
    ]
    for rk in report_data["risks"]:
        lines.append(
            f"| {rk['risk_id']} | {_md_cell(rk['category'])} | {SEVERITY_CN[rk['severity']]} | "
            f"{_md_cell(rk['title'])} | {_md_cell(rk['evidence'])} | {_md_cell(rk['verification_action'])} |"
        )

    diag = report_data.get("diagnosis")
    if diag:
        sec_idx += 1
        verdict = diag["holding_decision"]
        news = diag["news"]
        lines += [
            "",
            f"## {sec_idx}. 持仓诊断参考（规则 `{verdict['policy']}` · 独立分区）",
            "",
            f"> **独立边界声明**：{diag.get('boundary_note') or DIAGNOSIS_BOUNDARY_NOTE}",
            "",
            f"- **四因子机械判断**：**{DIAG_DECISIONS[verdict['status']]}**。{diag_factor_summary(verdict)}截面日期：`{diag['factor_date'] or '未知'}`。",
            "- **独立性声明**：`holdings_used=false`，`backtest_verified=false`，不影响上方深度研究画像与风险清单。",
            "",
            "### 四因子 30% 分档表现",
            "",
            *diag_factor_table(diag, DIAGNOSIS_FACTORS),
            "",
            "### 预置策略两期持仓变化（历史参考）",
            "",
            *diag_holdings_table(diag),
            "",
            "### 公司公告与新闻核验",
            "",
        ]
        for window, heading in (("recent", "近 7 日新进展"), ("ongoing", "近 30 日仍在影响的重大事项")):
            start, end = news["windows"][window]
            lines.extend([f"#### {heading}（{start} 至 {end}）", ""])
            selected = [item for item in news["items"] if item["window"] == window]
            window_state = news.get("window_status", {}).get(window, news["status"])
            if window_state in DIAG_NEWS_COVERAGE:
                lines.extend([DIAG_NEWS_COVERAGE[window_state] + diag_plain(news["coverage_note"] or ""), ""])
            elif not selected:
                lines.extend(["该窗口未查到可核实的公司重大进展。", ""])
            for item in selected:
                lines.extend([
                    f"**{item['published']} · {diag_plain(item['title'])}**",
                    "",
                    f"- 已核实事实：{diag_plain(item['summary'])} {diag_source_link(item)}",
                ])
                if "background" in item:
                    earlier = item["background"]
                    lines.append(
                        f"- 此前进展（{earlier['published']}）：{diag_plain(earlier['summary'])} {diag_source_link(earlier)}"
                    )
                lines.append(f"- 可能影响：{diag_plain(item['impact'])}")
                if window == "ongoing":
                    lines.append(f"- 持续影响依据：{diag_plain(item['ongoing_basis'])}")
                lines.extend([f"- 下一项可观察进展：{diag_plain(item['watch'])}", ""])

    sec_idx += 1
    lines += [
        "",
        f"## {sec_idx}. 方法限制与合规边界",
        "",
        "- **无统一买卖评分**：本报告不将多维度研究指标加权合并为综合买卖评分，不输出买入/持有/卖出评级。",
        "- **不虚构因果**：现金流背离、扣非差额、存货周转及融资变化均仅陈述数据观测并提示财报核查方向，未验证具体经营原因。",
        f"- **口径与时效约束**：授权导出不代表完整全 A；固定研究日不因休市或缺数自动回退；{ind_scheme}同行有效不足 20 只不打分；目录未明确单位不猜测换算。",
        "- **未核实事项**：未自动核查停复牌、ST、涨跌停、流动性、质押/减持、诉讼及最新公司临时公告。",
    ]
    return "\n".join(lines) + "\n"


def _svg_dual_percentile_chart(factors, industry_scheme="申万一级"):
    """Offline inline SVG chart comparing authorized market vs peer direction-aligned percentiles (0-100)."""
    row_h = 46
    top_pad = 52
    bottom_pad = 34
    height = top_pad + max(1, len(factors)) * row_h + bottom_pad
    width = 960
    left = 290
    chart_w = 520

    parts = [
        f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="双口径方向分位对照图">',
        '<rect x="0" y="0" width="100%" height="100%" fill="#ffffff" rx="8"/>',
        '<text x="20" y="26" font-size="15" font-weight="700" fill="#16324f">因子双口径方向分位对照（0–100，越大越靠前）</text>',
        '<rect x="520" y="13" width="14" height="10" rx="2" fill="#1d5b82"/>'
        '<text x="540" y="22" font-size="12" fill="#334e68">全市场授权截面</text>',
        '<rect x="655" y="13" width="14" height="10" rx="2" fill="#d97706"/>'
        f'<text x="675" y="22" font-size="12" fill="#334e68">{escape(industry_scheme)}同行（≥20只）</text>',
    ]
    for tick in (0, 25, 50, 75, 100):
        x = left + chart_w * tick / 100
        parts.append(f'<line x1="{x:.1f}" y1="{top_pad - 8}" x2="{x:.1f}" y2="{height - bottom_pad}" stroke="#e2e8f0" stroke-dasharray="3,3"/>')
        parts.append(f'<text x="{x:.1f}" y="{height - 12}" text-anchor="middle" font-size="11" fill="#64748b">{tick}</text>')

    for idx, r in enumerate(factors):
        y = top_pad + idx * row_h
        is_anom = bool(r.get("is_anomaly"))
        bg = "#fef2f2" if is_anom else ("#f8fafc" if idx % 2 == 0 else "#ffffff")
        parts.append(f'<rect x="12" y="{y - 4}" width="{width - 24}" height="{row_h - 4}" fill="{bg}" rx="4"/>')
        val_txt = _fmt_factor_val(r)
        if is_anom:
            label_txt = escape(f"{r['id']} [需核源·勿缩放]")
            sub_txt = escape(f"原值 {val_txt} · 核对原始数据源")
            parts.append(f'<text x="20" y="{y + 13}" font-size="12" font-weight="700" fill="#b91c1c">{label_txt}</text>')
            parts.append(f'<text x="20" y="{y + 29}" font-size="10" fill="#991b1b">{sub_txt}</text>')
        else:
            label_txt = escape(f"{r['id']}")
            sub_txt = escape(f"{r['dimension_label']} · 原值 {val_txt}")
            parts.append(f'<text x="20" y="{y + 13}" font-size="12.5" font-weight="600" fill="#1e293b">{label_txt}</text>')
            parts.append(f'<text x="20" y="{y + 29}" font-size="10.5" fill="#64748b">{sub_txt}</text>')

        m_pct = r["market"]["score_pct"]
        p_pct = r["peer"]["score_pct"]

        if m_pct is not None:
            mw = max(2.0, chart_w * m_pct / 100.0)
            parts.append(f'<rect x="{left}" y="{y + 3}" width="{mw:.1f}" height="12" rx="3" fill="#1d5b82"/>')
            parts.append(f'<text x="{left + mw + 6:.1f}" y="{y + 13}" font-size="11" fill="#1d5b82">{m_pct:.1f} ({r["market"]["rank"]}/{r["market"]["valid_count"]})</text>')
        else:
            note = escape(FACTOR_STATUS_CN.get(r["market"]["status"], "未打分"))
            parts.append(f'<text x="{left + 4}" y="{y + 13}" font-size="11" fill="#94a3b8">全市场：{note}</text>')

        if p_pct is not None:
            pw = max(2.0, chart_w * p_pct / 100.0)
            parts.append(f'<rect x="{left}" y="{y + 19}" width="{pw:.1f}" height="12" rx="3" fill="#d97706"/>')
            parts.append(f'<text x="{left + pw + 6:.1f}" y="{y + 29}" font-size="11" fill="#b45309">{p_pct:.1f} ({r["peer"]["rank"]}/{r["peer"]["valid_count"]})</text>')
        else:
            p_note = escape(
                f"同行有效 {r['peer']['valid_count']} 只（<20 不打分）"
                if r["peer"]["status"] == "insufficient_peers"
                else FACTOR_STATUS_CN.get(r["peer"]["status"], "未打分")
            )
            parts.append(f'<text x="{left + 4}" y="{y + 29}" font-size="11" fill="#b91c1c">{p_note}</text>')

    parts.append("</svg>")
    return "".join(parts)


def _svg_financing_chart(financing):
    """Offline inline SVG chart for stock_financing balance_yuan series."""
    valid = [p for p in financing.get("series", []) if p.get("balance_yuan") is not None]
    if not valid:
        return ""
    width, height = 920, 230
    left, right, top, bottom = 95, 45, 48, 42
    plot_w = width - left - right
    plot_h = height - top - bottom
    vals_yi = [p["balance_yuan"] / 1e8 for p in valid]
    lo, hi = min(vals_yi), max(vals_yi)
    pad = max((hi - lo) * 0.2, lo * 0.02, 0.05)
    lo, hi = max(0.0, lo - pad), hi + pad
    span = hi - lo or 1.0

    def xy(idx, val):
        x = left + (plot_w * idx / max(1, len(valid) - 1)) if len(valid) > 1 else left + plot_w / 2
        y = top + plot_h * (1 - (val - lo) / span)
        return x, y

    parts = [
        f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="个股融资余额独立标日走势">',
        '<rect x="0" y="0" width="100%" height="100%" fill="#ffffff" rx="8"/>',
        f'<text x="20" y="26" font-size="15" font-weight="700" fill="#16324f">个股融资余额（亿元，独立标日截至 {escape(financing["independent_date"])}）</text>',
    ]
    for step in range(4):
        v = lo + span * step / 3
        _, y = xy(0, v)
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" stroke="#e2e8f0"/>')
        parts.append(f'<text x="{left - 10}" y="{y + 4:.1f}" text-anchor="end" font-size="11" fill="#64748b">{v:.2f}亿</text>')

    coords = [xy(i, v) for i, v in enumerate(vals_yi)]
    if len(coords) > 1:
        pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
        parts.append(f'<polyline points="{pts}" fill="none" stroke="#0f766e" stroke-width="2.5"/>')
    for (x, y), pt, v_yi in zip(coords, valid, vals_yi):
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4.5" fill="#0f766e"/>')
        parts.append(f'<text x="{x:.1f}" y="{y - 10:.1f}" text-anchor="middle" font-size="11" font-weight="600" fill="#0f766e">{v_yi:.2f}亿</text>')
        parts.append(f'<text x="{x:.1f}" y="{height - 16}" text-anchor="middle" font-size="11" fill="#475569">{escape(pt["date"])}</text>')
    parts.append("</svg>")
    return "".join(parts)


def _svg_screening_chart(trace):
    """Offline inline SVG chart for frozen upstream factor-screening contributions."""
    if not trace or not trace.get("contributions"):
        return ""
    items = list(trace["contributions"].items())
    row_h = 34
    top_pad, bottom_pad = 48, 24
    width = 920
    height = top_pad + len(items) * row_h + bottom_pad
    left, chart_w = 210, 520
    max_contrib = max((abs(v.get("contribution") or 0.0) for _, v in items), default=1.0) or 1.0
    parts = [
        f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="原选股榜冻结分项贡献">',
        '<rect x="0" y="0" width="100%" height="100%" fill="#ffffff" rx="8"/>',
        f'<text x="20" y="26" font-size="15" font-weight="700" fill="#16324f">上游选股榜冻结分项贡献（原榜日 {escape(trace["screen_day"])} · 总分 {trace["score"]:.4f}）</text>',
    ]
    for idx, (fname, item) in enumerate(items):
        y = top_pad + idx * row_h
        contrib = item.get("contribution") or 0.0
        w = max(2.0, chart_w * abs(contrib) / max_contrib)
        parts.append(f'<text x="20" y="{y + 18}" font-size="12" font-weight="600" fill="#1e293b">{escape(fname)}</text>')
        parts.append(f'<rect x="{left}" y="{y + 5}" width="{w:.1f}" height="18" rx="3" fill="#4f46e5"/>')
        info = f"贡献 {contrib:.4f}｜方向分 {item.get('points', 0):.2f}｜原值 {_fmt_num(item.get('value'))}"
        parts.append(f'<text x="{left + w + 8:.1f}" y="{y + 18}" font-size="11.5" fill="#312e81">{escape(info)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def render_html(report_data, summary_text):
    """Render 100% offline self-contained HTML report with inline SVG charts and zero external resources."""
    t = report_data["target"]
    cov = report_data["coverage_summary"]
    fin = report_data["financing"]
    trace = report_data["screening_trace"]
    ind = report_data["industry_meta"]
    rc = report_data["risk_counts"]

    ind_scheme = _industry_scheme(report_data)
    ind_label = _target_industry(report_data)

    cards = [
        ("研究标的", f"{t['name']} ({t['code']})", f"{ind_scheme}：{ind_label}（快照 {ind.get('date') or '无'}）"),
        ("研究截面日", report_data["research_day"], f"基准日 {report_data['as_of']} · 滞后 {report_data['lag_days']} 天"),
        ("因子覆盖", f"{cov['valid_factors']} / {cov['requested_factors']}", f"全市场打分 {cov['market_scored_factors']} · 同行打分 {cov['peer_scored_factors']}"),
        (
            "融资余额（独立标日）",
            f"{fin['balance_yi']:.2f} 亿元" if fin["status"] == "available" else "不可用",
            f"标日 {fin['independent_date']}" if fin["status"] == "available" else fin["note"],
        ),
        ("待核查风险", f"{rc['total']} 项", f"高 {rc['high']} · 中 {rc['medium']} · 提示 {rc['info']}"),
        ("评分与合规边界", "无统一买卖分", "不虚构因果 · 固定日不回退"),
    ]
    cards_html = "".join(
        f'<div class="card"><div class="k">{escape(k)}</div><div class="v">{escape(str(v))}</div>'
        f'<div class="s">{escape(str(s))}</div></div>'
        for k, v, s in cards
    )

    alert_html = ""
    if report_data["alerts"]:
        items = "".join(f"<li>{escape(a['message'])}</li>" for a in report_data["alerts"])
        alert_html = f'<div class="alert"><strong>时效/关键告警</strong><ul>{items}</ul></div>'

    trace_html = ""
    if trace:
        tie = trace["tie_info"]
        bucket = "边界同分待定" if trace["origin_bucket"] == "boundary" else "确定入选"
        cond_items = _format_filter_conditions(trace)
        cond_desc = "；".join(cond_items) if cond_items else "无前置过滤条件"
        if trace.get("filtered") is not None:
            cond_desc += f"（过滤后通过 {trace['filtered']} 只）"
        trace_html = (
            '<section class="box"><h2>上游选股榜冻结追溯（SHA-256 已校验）</h2>'
            f'<p>原榜日 <strong>{escape(trace["screen_day"])}</strong> · 归属 <strong>{bucket}</strong> · '
            f'名次 <strong>第 {trace["rank"]} 名</strong> · 总分 <strong>{trace["score"]:.6f}</strong> · '
            f'原榜打分分母 <strong>{trace["denominator_common"]} 只</strong> · '
            f'同分 {tie["same_score_count"]} 只'
            + (f'（跨界待定组 {tie["boundary_group_count"]} 只，剩余名额 {tie["remaining_slots"]}）' if tie["is_boundary_tie"] else '')
            + f'</p><p><strong>原榜过滤条件：</strong>{escape(cond_desc)}</p>'
            + f'<p class="mono">原榜摘要：{escape(trace["screen_sha256"])}</p>'
            + _svg_screening_chart(trace)
            + "</section>"
        )

    factor_trs = []
    for r in report_data["factors"]:
        dir_cn = {"descending": "大值优先", "ascending": "小值优先"}.get(r["direction"], "未明确")
        peer_cls = "warn" if r["peer"]["status"] == "insufficient_peers" else ""
        val_txt = _fmt_factor_val(r)
        badges = []
        if r.get("is_anomaly"):
            badges.append('<span class="badge sev-high">需核源·勿缩放</span>')
        elif not r["unit_confirmed"]:
            badges.append('<span class="badge sev-medium">单位未明</span>')
        if r.get("is_statistical_extreme") and not r.get("is_anomaly"):
            badges.append('<span class="badge sev-info">统计极值</span>')
        anom_badge = " ".join(badges) if badges else '<span class="badge">正常</span>'
        factor_trs.append(
            "<tr>"
            f"<td>{escape(r['dimension_label'])}</td>"
            f"<td class='mono'>{escape(r['id'])}</td>"
            f"<td>{escape(r['name'])}</td>"
            f"<td>{escape(r['unit_display'])}</td>"
            f"<td>{escape(dir_cn)}</td>"
            f"<td class='num mono'>{escape(val_txt)}</td>"
            f"<td>{escape(_fmt_rank(r['market']))}</td>"
            f"<td class='num'>{escape(_fmt_pct(r['market']['score_pct']))}</td>"
            f"<td class='{peer_cls}'>{escape(_fmt_rank(r['peer']))}</td>"
            f"<td class='num'>{escape(_fmt_pct(r['peer']['score_pct']))}</td>"
            f"<td>{anom_badge}</td>"
            "</tr>"
        )

    anomaly_html = ""
    anomalies = [r for r in report_data["factors"] if r.get("is_anomaly")]
    if anomalies:
        anom_items = "".join(
            f"<li><strong class='mono'>{escape(r['id'])}</strong>：原值 <span class='mono'>{escape(repr(r['value']))}</span>"
            f"（{escape('，'.join(r.get('anomaly_reasons') or []))}）。{escape(r.get('scale_anomaly_note') or '')}</li>"
            for r in anomalies
        )
        anomaly_html = f'<div class="alert"><strong>异常原值与未知量纲核源提示（已原样保留，禁止擅自缩放或编造原因）</strong><ul>{anom_items}</ul></div>'

    if report_data["divergence"]:
        div_html = "".join(
            f'<div class="div-item sev-{escape(c["severity"])}">'
            f'<div class="div-title">{escape(c["title"])} <span class="badge">{SEVERITY_CN[c["severity"]]}</span></div>'
            f'<p>{escape(c["summary"])}</p>'
            f'<p class="muted">建议核查：{escape("；".join(c["verification_items"]))}</p></div>'
            for c in report_data["divergence"]
        )
    else:
        div_html = '<p class="muted">本次请求因子子集未包含现金流、扣非或存货对照所需因子，未触发对照检查。</p>'

    risk_trs = "".join(
        f"<tr><td class='mono'>{escape(rk['risk_id'])}</td><td>{escape(rk['category'])}</td>"
        f"<td><span class='badge sev-{escape(rk['severity'])}'>{SEVERITY_CN[rk['severity']]}</span></td>"
        f"<td>{escape(rk['title'])}</td><td>{escape(rk['evidence'])}</td><td>{escape(rk['verification_action'])}</td></tr>"
        for rk in report_data["risks"]
    )

    fin_chart = _svg_financing_chart(fin)
    fin_section = (
        '<section class="box"><h2>个股融资余额（stock_financing · balance_yuan · 独立标日）</h2>'
        f'<p>{escape(fin["note"])}</p>'
        + (
            f'<p>精确余额：<strong>{escape(fin["balance_yuan_text"])} 元</strong>（约 {fin["balance_yi"]:.4f} 亿元）'
            + (f' · 区间变动 {escape(fin["change_yuan_text"])} 元（{fin["change_pct"]:+.2f}%）' if fin["change_yuan_text"] is not None else '')
            + f' · {escape(fin["float_cap_ratio_note"])}</p>'
            if fin["status"] == "available"
            else ""
        )
        + fin_chart
        + "</section>"
    )

    diag_section = ""
    diag = report_data.get("diagnosis")
    if diag:
        verdict = diag["holding_decision"]
        news = diag["news"]
        d_factor_trs = []
        for fname, direction in DIAGNOSIS_FACTORS.items():
            row = diag["ranks"].get(fname, {})
            rank, total, val = row.get("rank"), row.get("valid_count"), row.get("value")
            rank_txt = "—" if total is None else f"{rank or '—'}/{total}"
            if (row.get("tie_count") or 0) > 1:
                rank_txt += f"（{row['tie_count']}只并列）"
            pos = row.get("top_position_pct")
            missing = {"not_in_export": "导出无此股票", "no_finite_value": "因子值缺失",
                       "valid": "有效样本不足 2 只"}.get(row.get("status"), "缺少已校验截面")
            band_txt = DIAG_BANDS.get(row.get("band"), missing)
            d_factor_trs.append(
                "<tr>"
                f"<td class='mono'>{escape(fname)}</td>"
                f"<td class='num mono'>{escape(format(val, '.10g') if val is not None else '—')}</td>"
                f"<td>{'大值优先' if direction == 'descending' else '小值优先'}</td>"
                f"<td>{escape(rank_txt)}</td>"
                f"<td class='num'>{escape(format(pos, '.4f') + '%' if pos is not None else '—')}</td>"
                f"<td>{escape(band_txt)}</td>"
                "</tr>"
            )
        d_hold_trs = []
        for sname, srow in diag["holdings"].items():
            chg = srow["change_pp"]
            state = DIAG_HOLDINGS[srow["change"] or srow["status"]]
            d_hold_trs.append(
                "<tr>"
                f"<td>{escape(sname)}</td>"
                f"<td>{escape(diag_snapshot(srow['previous']))}</td>"
                f"<td>{escape(diag_snapshot(srow['current']))}</td>"
                f"<td class='num'>{escape(format(chg, '+.5g') if chg is not None else '—')}</td>"
                f"<td>{escape(state)}</td>"
                "</tr>"
            )
        news_blocks = []
        for window, heading in (("recent", "近 7 日新进展"), ("ongoing", "近 30 日仍在影响的重大事项")):
            start, end = news["windows"][window]
            selected = [item for item in news["items"] if item["window"] == window]
            w_state = news.get("window_status", {}).get(window, news["status"])
            if w_state in DIAG_NEWS_COVERAGE:
                body = f"<p class='muted'>{escape(DIAG_NEWS_COVERAGE[w_state] + (news['coverage_note'] or ''))}</p>"
            elif not selected:
                body = "<p class='muted'>该窗口未查到可核实的公司重大进展。</p>"
            else:
                items_html = "".join(
                    f"<li><strong>{escape(it['published'])} · {escape(it['title'])}</strong>："
                    f"{escape(it['summary'])}（来源：{escape(it['source'])}）<br>"
                    f"<span class='muted'>可能影响：{escape(it['impact'])}｜后续观察：{escape(it['watch'])}</span></li>"
                    for it in selected
                )
                body = f"<ul>{items_html}</ul>"
            news_blocks.append(f"<h3>{escape(heading)}（{escape(start)} 至 {escape(end)}）</h3>{body}")
        diag_section = (
            '<section class="box diagnosis-box">'
            f'<h2>持仓诊断参考（规则 {escape(verdict["policy"])} · 独立分区）</h2>'
            f'<div class="div-item sev-medium"><strong>独立边界声明：</strong>{escape(diag.get("boundary_note") or DIAGNOSIS_BOUNDARY_NOTE)}</div>'
            f'<p><strong>四因子机械判断：</strong>{escape(DIAG_DECISIONS[verdict["status"]])}。'
            f'{escape(diag_factor_summary(verdict))}截面日期：{escape(diag["factor_date"] or "未知")}。</p>'
            '<h3>四因子 30% 分档表现</h3>'
            '<table><thead><tr><th>因子</th><th class="num">原值</th><th>优先方向</th><th>名次/有效样本</th>'
            '<th class="num">相对位置</th><th>分档</th></tr></thead>'
            f'<tbody>{"".join(d_factor_trs)}</tbody></table>'
            '<h3>预置策略两期持仓变化（历史参考）</h3>'
            '<table><thead><tr><th>策略</th><th>上期日期及占比</th><th>最近一期日期及占比</th>'
            '<th class="num">变化(百分点)</th><th>状态</th></tr></thead>'
            f'<tbody>{"".join(d_hold_trs)}</tbody></table>'
            + "".join(news_blocks)
            + "</section>"
        )

    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>个股深度研究 V1 · {escape(t["name"])}（{escape(t["code"])}）</title>'
        '<style>'
        'body{font:14px/1.6 system-ui,-apple-system,"Microsoft YaHei",sans-serif;color:#1e293b;background:#f1f5f9;margin:0;padding:24px}'
        '.wrap{max-width:1040px;margin:0 auto}'
        'header{background:#16324f;color:#fff;padding:22px 26px;border-radius:10px;margin-bottom:18px}'
        'header h1{margin:0 0 6px;font-size:22px}header p{margin:0;color:#cbd5e1;font-size:13px}'
        '.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin-bottom:18px}'
        '.card{background:#fff;border-radius:8px;padding:12px 14px;border:1px solid #e2e8f0}'
        '.card .k{font-size:12px;color:#64748b}.card .v{font-size:18px;font-weight:700;color:#0f172a;margin:4px 0}'
        '.card .s{font-size:11.5px;color:#475569}'
        '.box{background:#fff;border-radius:10px;padding:18px 20px;margin-bottom:16px;border:1px solid #e2e8f0}'
        '.box h2{margin:0 0 12px;font-size:16px;color:#16324f;border-bottom:1px solid #e2e8f0;padding-bottom:6px}'
        '.summary{white-space:pre-line;background:#f8fafc;border-left:4px solid #1d5b82;padding:12px 14px;border-radius:4px}'
        '.alert{background:#fef2f2;border:1px solid #fecaca;color:#991b1b;padding:12px 16px;border-radius:8px;margin-bottom:16px}'
        '.alert ul{margin:6px 0 0;padding-left:18px}'
        'svg{width:100%;height:auto;display:block;margin-top:8px}'
        'table{width:100%;border-collapse:collapse;font-size:12.5px;margin-top:8px}'
        'th,td{padding:8px 8px;border-bottom:1px solid #e2e8f0;text-align:left;vertical-align:top}'
        'th{background:#f8fafc;color:#334e68;font-weight:600}.num{text-align:right;font-variant-numeric:tabular-nums}'
        '.mono{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12px}'
        '.warn{color:#b91c1c;font-weight:600}.muted{color:#64748b;font-size:12.5px}'
        '.div-item{padding:10px 14px;border-radius:6px;margin-bottom:10px;border-left:4px solid #cbd5e1;background:#f8fafc}'
        '.div-item.sev-high{border-left-color:#dc2626;background:#fef2f2}'
        '.div-item.sev-medium{border-left-color:#d97706;background:#fffbeb}'
        '.div-item.sev-info{border-left-color:#0f766e;background:#f0fdfa}'
        '.div-title{font-weight:700;margin-bottom:4px}'
        '.badge{display:inline-block;padding:1px 7px;border-radius:99px;font-size:11px;font-weight:600;background:#e2e8f0;color:#334155}'
        '.badge.sev-high{background:#fee2e2;color:#991b1b}.badge.sev-medium{background:#fef3c7;color:#92400e}'
        '.badge.sev-info{background:#e0f2fe;color:#075985}'
        '.links a{color:#1d5b82;margin-right:14px;text-decoration:none;font-weight:600}'
        'footer{font-size:12px;color:#64748b;margin-top:16px;text-align:center}'
        '</style></head><body><div class="wrap">'
        f'<header><h1>个股深度研究报告（V1）：{escape(t["name"])}（{escape(t["code"])}）</h1>'
        f'<p>研究日 {escape(report_data["research_day"])} ｜ 基准日 {escape(report_data["as_of"])} ｜ '
        f'{escape(ind_scheme)} {escape(ind_label)} ｜ 离线自包含报告（无外部脚本与网络依赖）</p></header>'
        f'{alert_html}<div class="cards">{cards_html}</div>'
        f'<section class="box"><h2>中文核心摘要</h2><div class="summary">{escape(summary_text)}</div></section>'
        f'{trace_html}'
        f'<section class="box"><h2>双口径截面图表与明细</h2>{anomaly_html}{_svg_dual_percentile_chart(report_data["factors"], industry_scheme=ind_scheme)}'
        '<table><thead><tr><th>维度</th><th>因子 ID</th><th>名称</th><th>目录单位</th><th>方向</th>'
        '<th class="num">原值</th><th>全市场名次/分母</th><th class="num">全市场分位</th>'
        f'<th>{escape(ind_scheme)}同行</th><th class="num">同行分位</th><th>口径/核源</th></tr></thead>'
        f'<tbody>{"".join(factor_trs)}</tbody></table></section>'
        f'<section class="box"><h2>现金流背离与盈利/估值质量对照</h2>{div_html}</section>'
        f'{fin_section}'
        '<section class="box"><h2>待核查风险清单</h2>'
        '<table><thead><tr><th>编号</th><th>类别</th><th>级别</th><th>风险项</th><th>依据</th><th>核查建议</th></tr></thead>'
        f'<tbody>{risk_trs}</tbody></table></section>'
        f'{diag_section}'
        '<section class="box links"><h2>交付文件</h2>'
        '<a href="report.md">Markdown 报告</a><a href="research.xlsx">Excel 工作簿</a>'
        '<a href="factors.csv">factors.csv</a><a href="risks.csv">risks.csv</a>'
        '<a href="metadata.json">metadata.json</a></section>'
        '<footer>免责声明：本报告仅做多维度客观量化呈现与待核查风险提示，不合成统一买卖评分，不虚构因果，不构成投资建议。</footer>'
        '</div></body></html>'
    )


def write_factors_csv(path, report_data):
    ind_scheme = _industry_scheme(report_data)
    headers = [
        "dimension", "dimension_label", "factor_id", "factor_name", "unit", "unit_confirmed",
        "catalog_direction", "direction", "value", "value_status",
        "market_status", "market_rank", "market_valid_count", "market_tie_count",
        "market_score_pct", "market_top_position_pct", "market_median",
        "peer_industry_classification", "peer_industry", "peer_universe_count", "peer_status", "peer_rank",
        "peer_valid_count", "peer_tie_count", "peer_score_pct", "peer_top_position_pct", "peer_median",
        "is_anomaly", "is_statistical_extreme", "scale_anomaly_note", "excluded_non_a", "missing_count", "note",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        for r in report_data["factors"]:
            m, p = r["market"], r["peer"]
            hint = _factor_unit_and_anomaly_note(r)
            notes = "；".join(dict.fromkeys(x for x in (hint, m.get("note"), p.get("note")) if x))
            row = [
                r["dimension"], r["dimension_label"], r["id"], r["name"], r["unit_display"], r["unit_confirmed"],
                r["catalog_direction"], r["direction"], r["value"], r["value_status"],
                m["status"], m["rank"], m["valid_count"], m["tie_count"],
                m["score_pct"], m["top_position_pct"], m["median"],
                p.get("classification") or ind_scheme, p["industry"] or "未知", p["peer_universe_count"], p["status"], p["rank"],
                p["valid_count"], p["tie_count"], p["score_pct"], p["top_position_pct"], p["median"],
                bool(r.get("is_anomaly")), bool(r.get("is_statistical_extreme")), hint,
                r["excluded_non_a"], r["missing_count"], notes,
            ]
            writer.writerow([safe_csv_cell(v) for v in row])


def write_risks_csv(path, report_data):
    headers = ["risk_id", "code", "category", "severity", "severity_cn", "title", "evidence", "verification_action", "causality_note"]
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        for rk in report_data["risks"]:
            row = [
                rk["risk_id"], rk["code"], rk["category"], rk["severity"], SEVERITY_CN[rk["severity"]],
                rk["title"], rk["evidence"], rk["verification_action"], rk["causality_note"],
            ]
            writer.writerow([safe_csv_cell(v) for v in row])


def _xlsx_cell(sheet, row, col, value):
    cell = sheet.cell(row, col, value)
    if isinstance(value, str):
        cell.data_type = "s"
    return cell


def _style_sheet(sheet, widths):
    sheet.freeze_panes = "A2"
    if sheet.max_row >= 1 and sheet.max_column >= 1:
        sheet.auto_filter.ref = sheet.dimensions
    sheet.row_dimensions[1].height = 24
    header_fill = PatternFill("solid", fgColor="16324F")
    header_font = Font(name="Arial", bold=True, size=10.5, color="FFFFFF")
    body_font = Font(name="Arial", size=10.5, color="1E293B")
    for row in sheet.iter_rows():
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            if cell.row == 1:
                cell.font = header_font
                cell.fill = header_fill
            else:
                cell.font = body_font
    for idx, width in enumerate(widths, 1):
        sheet.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = width


def write_excel(path, report_data, summary_text):
    wb = openpyxl.Workbook()
    t = report_data["target"]
    fin = report_data["financing"]
    trace = report_data["screening_trace"]
    ind = report_data["industry_meta"]
    cov = report_data["coverage_summary"]

    ind_scheme = _industry_scheme(report_data)
    ind_label = _target_industry(report_data)

    # 1. Summary sheet
    ws = wb.active
    ws.title = "研究摘要"
    _xlsx_cell(ws, 1, 1, "项目")
    _xlsx_cell(ws, 1, 2, "内容")
    summary_rows = [
        ("版本", report_data["version"]),
        ("研究模式", "上游选股追溯" if report_data["mode"] == "screening_trace" else "直接个股画像"),
        ("状态", STATUS_CN.get(report_data["status"], report_data["status"])),
        ("股票代码", t["code"]),
        ("证券名称", t["name"]),
        ("消歧方式", report_data["disambiguation"]["method"]),
        ("研究截面日", report_data["research_day"]),
        ("运行基准日", report_data["as_of"]),
        ("滞后天数（自然日）", report_data["lag_days"]),
        (f"{ind_scheme}行业", ind_label),
        ("行业快照来源与日期", f"{ind.get('source', '未知')} / {ind.get('date') or '无'}"),
        (f"{ind_scheme}同行打分门槛", f">= {report_data['policy']['peer_min_stocks']} 只（不足不打分）"),
        ("因子有效覆盖", f"{cov['valid_factors']}/{cov['requested_factors']}（全市场打分 {cov['market_scored_factors']}，同行打分 {cov['peer_scored_factors']}）"),
        ("融资余额独立标日", fin["independent_date"] or "不可用"),
        ("融资余额（元）", fin["balance_yuan_text"] or "不可用"),
        ("融资与流通市值对比口径", fin["float_cap_ratio_note"]),
        ("统一买卖评分政策", "不设统一买卖评分，不虚构因果，不构成投资建议"),
        ("中文核心摘要", summary_text),
    ]
    for r_idx, (k, v) in enumerate(summary_rows, 2):
        _xlsx_cell(ws, r_idx, 1, k)
        _xlsx_cell(ws, r_idx, 2, v)
    _style_sheet(ws, [26, 88])

    # 2. Factors sheet
    ws_f = wb.create_sheet("因子双口径明细")
    f_headers = [
        "维度", "因子ID", "名称", "目录单位", "单位已确认", "优先方向", "原值", "值状态",
        "全市场状态", "全市场名次", "全市场有效分母", "全市场并列数", "全市场方向分位", "全市场中位数",
        f"{ind_scheme}行业", "同行状态", "同行名次", "同行有效分母", "同行并列数", "同行方向分位", "同行中位数",
        "异常/需核源", "统计极值", "量纲与核源提示",
    ]
    for c_idx, h in enumerate(f_headers, 1):
        _xlsx_cell(ws_f, 1, c_idx, h)
    for r_idx, r in enumerate(report_data["factors"], 2):
        m, p = r["market"], r["peer"]
        hint = _factor_unit_and_anomaly_note(r)
        vals = [
            r["dimension_label"], r["id"], r["name"], r["unit_display"], "是" if r["unit_confirmed"] else "否",
            r["direction"], r["value"], r["value_status"],
            FACTOR_STATUS_CN.get(m["status"], m["status"]), m["rank"], m["valid_count"], m["tie_count"], m["score_pct"], m["median"],
            p["industry"] or "未知", FACTOR_STATUS_CN.get(p["status"], p["status"]), p["rank"], p["valid_count"], p["tie_count"], p["score_pct"], p["median"],
            "是（原样保留，勿缩放）" if r.get("is_anomaly") else "否",
            "是" if r.get("is_statistical_extreme") else "否",
            hint,
        ]
        for c_idx, v in enumerate(vals, 1):
            _xlsx_cell(ws_f, r_idx, c_idx, v)
    _style_sheet(ws_f, [18, 22, 22, 18, 12, 12, 16, 14, 18, 12, 14, 12, 14, 14, 16, 22, 12, 14, 12, 14, 14, 20, 12, 48])

    # 3. Cashflow & Quality sheet
    ws_q = wb.create_sheet("现金流与质量对照")
    q_headers = ["检查项", "状态", "级别", "量化观测摘要", "建议核查项"]
    for c_idx, h in enumerate(q_headers, 1):
        _xlsx_cell(ws_q, 1, c_idx, h)
    if report_data["divergence"]:
        for r_idx, c in enumerate(report_data["divergence"], 2):
            vals = [c["title"], c["status"], SEVERITY_CN[c["severity"]], c["summary"], "；".join(c["verification_items"])]
            for c_idx, v in enumerate(vals, 1):
                _xlsx_cell(ws_q, r_idx, c_idx, v)
    else:
        _xlsx_cell(ws_q, 2, 1, "说明")
        _xlsx_cell(ws_q, 2, 4, "本次请求因子子集未包含现金流、扣非或存货对照所需因子，未触发对照检查。")
    _style_sheet(ws_q, [34, 24, 10, 56, 52])

    # 4. Risks sheet
    ws_r = wb.create_sheet("待核查风险")
    r_headers = ["编号", "代码", "类别", "级别", "风险项", "量化/口径依据", "建议核查动作", "因果边界"]
    for c_idx, h in enumerate(r_headers, 1):
        _xlsx_cell(ws_r, 1, c_idx, h)
    for r_idx, rk in enumerate(report_data["risks"], 2):
        vals = [
            rk["risk_id"], rk["code"], rk["category"], SEVERITY_CN[rk["severity"]],
            rk["title"], rk["evidence"], rk["verification_action"], rk["causality_note"],
        ]
        for c_idx, v in enumerate(vals, 1):
            _xlsx_cell(ws_r, r_idx, c_idx, v)
    _style_sheet(ws_r, [10, 22, 16, 10, 30, 48, 48, 34])

    # 5. Financing sheet
    ws_fin = wb.create_sheet("个股融资余额")
    fin_headers = ["独立观察日", "融资余额（元，精确文本）", "融资余额（数值）", "融资余额（亿元）", "说明"]
    for c_idx, h in enumerate(fin_headers, 1):
        _xlsx_cell(ws_fin, 1, c_idx, h)
    if fin["series"]:
        for r_idx, pt in enumerate(fin["series"], 2):
            yi = round(pt["balance_yuan"] / 1e8, 4) if pt["balance_yuan"] is not None else None
            note_cell = f"{fin['note']}；{fin['float_cap_ratio_note']}" if pt["date"] == fin["independent_date"] else ""
            vals = [pt["date"], pt["balance_yuan_text"] or "缺失", pt["balance_yuan"], yi, note_cell]
            for c_idx, v in enumerate(vals, 1):
                _xlsx_cell(ws_fin, r_idx, c_idx, v)
    else:
        _xlsx_cell(ws_fin, 2, 1, "无")
        _xlsx_cell(ws_fin, 2, 5, fin["note"])
    _style_sheet(ws_fin, [16, 26, 20, 18, 48])

    # 6. Screening trace sheet
    ws_s = wb.create_sheet("原榜冻结追溯")
    s_headers = ["字段 / 因子", "原榜冻结值", "方向分", "加权贡献", "原榜分母"]
    for c_idx, h in enumerate(s_headers, 1):
        _xlsx_cell(ws_s, 1, c_idx, h)
    if trace:
        tie = trace["tie_info"]
        cond_items = _format_filter_conditions(trace)
        cond_text = "；".join(cond_items) if cond_items else "无前置过滤条件"
        meta_rows = [
            ("原榜版本", trace["screen_version"], "", "", ""),
            ("原榜 SHA-256（已校验）", trace["screen_sha256"], "", "", ""),
            ("原榜日期", trace["screen_day"], "", "", ""),
            ("原榜过滤条件", cond_text, "", "", trace.get("filtered") if trace.get("filtered") is not None else ""),
            ("原榜结果归属", "边界同分待定" if trace["origin_bucket"] == "boundary" else "确定入选", "", "", ""),
            ("原榜竞争名次", trace["rank"], "", "", trace["denominator_common"]),
            ("原榜冻结总分", trace["score"], "", "", trace["denominator_common"]),
            ("同分组股票", ", ".join(tie["same_score_codes"]), "", "", tie["same_score_count"]),
            ("跨界待定组与剩余名额", ", ".join(tie["boundary_group_codes"]) or "无", "", "", tie["remaining_slots"]),
        ]
        row_cursor = 2
        for vals in meta_rows:
            for c_idx, v in enumerate(vals, 1):
                _xlsx_cell(ws_s, row_cursor, c_idx, v)
            row_cursor += 1
        for fname, item in trace["contributions"].items():
            vals = [fname, item.get("value"), item.get("points"), item.get("contribution"), item.get("denominator")]
            for c_idx, v in enumerate(vals, 1):
                _xlsx_cell(ws_s, row_cursor, c_idx, v)
            row_cursor += 1
    else:
        _xlsx_cell(ws_s, 2, 1, "说明")
        _xlsx_cell(ws_s, 2, 2, "直接个股画像模式，无上游 factor-screening 追溯。")
    _style_sheet(ws_s, [26, 48, 16, 16, 16])

    # 7. Provenance sheet
    ws_p = wb.create_sheet("数据来源与校验")
    p_headers = ["类别", "标识", "日期 / 覆盖", "SHA-256 / 版本", "备注"]
    for c_idx, h in enumerate(p_headers, 1):
        _xlsx_cell(ws_p, 1, c_idx, h)
    r_idx = 2
    for pin in report_data.get("factor_pins", []):
        vals = ["MCP 因子导出", pin["job_id"], pin["date"], pin["sha256"], "codes=[] 授权全截面；因子：" + ",".join(pin["factors"])]
        for c_idx, v in enumerate(vals, 1):
            _xlsx_cell(ws_p, r_idx, c_idx, v)
        r_idx += 1
    ind_vals = [f"{ind_scheme}行业", ind.get("source", "未知"), ind.get("date") or "无", ind.get("mcp_version") or ind.get("file_sha256") or "", ind.get("mode", "")]
    for c_idx, v in enumerate(ind_vals, 1):
        _xlsx_cell(ws_p, r_idx, c_idx, v)
    r_idx += 1
    fin_vals = ["个股融资余额", "stock_financing.balance_yuan", fin.get("independent_date") or "无", fin.get("data_version") or "", fin["note"]]
    for c_idx, v in enumerate(fin_vals, 1):
        _xlsx_cell(ws_p, r_idx, c_idx, v)
    _style_sheet(ws_p, [18, 34, 18, 48, 44])

    diag = report_data.get("diagnosis")
    if diag:
        verdict = diag["holding_decision"]
        # 8. Holding diagnosis reference sheet (isolated)
        ws_d = wb.create_sheet("持仓诊断参考")
        d_headers = ["项目 / 因子", "值 / 原值", "优先方向 / 状态", "名次 / 有效样本", "相对位置%", "分档 / 说明"]
        for c_idx, h in enumerate(d_headers, 1):
            _xlsx_cell(ws_d, 1, c_idx, h)
        d_meta_rows = [
            ("独立边界声明", diag.get("boundary_note") or DIAGNOSIS_BOUNDARY_NOTE, "", "", "", ""),
            ("规则版本", verdict["policy"], "holdings_used=false", "backtest_verified=false", "", "独立于画像结论"),
            ("四因子机械判断", DIAG_DECISIONS[verdict["status"]], verdict["status"], verdict["reason"], "", diag_factor_summary(verdict)),
            ("四因子截面日期", diag["factor_date"] or "未知", f"距基准日 {verdict['factor_age_days']} 天" if verdict["factor_age_days"] is not None else "", "", "", ""),
        ]
        row_cur = 2
        for vals in d_meta_rows:
            for c_idx, v in enumerate(vals, 1):
                _xlsx_cell(ws_d, row_cur, c_idx, v)
            row_cur += 1
        for fname, direction in DIAGNOSIS_FACTORS.items():
            row = diag["ranks"].get(fname, {})
            rank, total, val = row.get("rank"), row.get("valid_count"), row.get("value")
            rank_txt = "—" if total is None else f"{rank or '—'}/{total}"
            if (row.get("tie_count") or 0) > 1:
                rank_txt += f"（{row['tie_count']}只并列）"
            missing = {"not_in_export": "导出无此股票", "no_finite_value": "因子值缺失",
                       "valid": "有效样本不足 2 只"}.get(row.get("status"), "缺少已校验截面")
            vals = [
                fname, val, "大值优先" if direction == "descending" else "小值优先",
                rank_txt, row.get("top_position_pct"), DIAG_BANDS.get(row.get("band"), missing),
            ]
            for c_idx, v in enumerate(vals, 1):
                _xlsx_cell(ws_d, row_cur, c_idx, v)
            row_cur += 1
        _style_sheet(ws_d, [24, 36, 20, 20, 14, 42])

        # 9. Strategy holdings sheet
        ws_h = wb.create_sheet("策略持仓变化")
        h_headers = ["策略", "上期日期及占比", "最近一期日期及占比", "变化（百分点）", "状态", "备注"]
        for c_idx, h in enumerate(h_headers, 1):
            _xlsx_cell(ws_h, 1, c_idx, h)
        row_cur = 2
        for sname, srow in diag["holdings"].items():
            notes = []
            if srow["skipped_snapshot_dates"]:
                notes.append("跳过不完整快照：" + "、".join(srow["skipped_snapshot_dates"]))
            for obs in srow["reported_observations"]:
                notes.append(f"{obs['date']} 原始记录 {obs['reported_raw_weight']:.10g}（未确认完整）")
            cov_h = srow.get("catalog_coverage")
            if cov_h and srow["current"] is None:
                notes.append(f"目录覆盖：{cov_h['first_date'] or '未知'} 至 {cov_h['latest_date'] or '截止日前末期未知'}")
            vals = [
                sname, diag_snapshot(srow["previous"]), diag_snapshot(srow["current"]),
                srow["change_pp"], DIAG_HOLDINGS[srow["change"] or srow["status"]], "；".join(notes),
            ]
            for c_idx, v in enumerate(vals, 1):
                _xlsx_cell(ws_h, row_cur, c_idx, v)
            row_cur += 1
        _style_sheet(ws_h, [18, 24, 24, 16, 24, 52])

        # 10. News sheet
        ws_n = wb.create_sheet("公司新闻与影响")
        n_headers = ["窗口", "首次公开日", "标题", "来源", "重大风险", "已核实事实", "可能影响", "下一项可观察进展", "原文链接"]
        for c_idx, h in enumerate(n_headers, 1):
            _xlsx_cell(ws_n, 1, c_idx, h)
        news = diag["news"]
        if news["items"]:
            for r_idx_n, it in enumerate(news["items"], 2):
                vals = [
                    "近 7 日" if it["window"] == "recent" else "近 30 日持续",
                    it["published"], it["title"], it["source"], "是" if it["material_risk"] else "否",
                    it["summary"], it["impact"], it["watch"], it["url"],
                ]
                for c_idx, v in enumerate(vals, 1):
                    _xlsx_cell(ws_n, r_idx_n, c_idx, v)
        else:
            _xlsx_cell(ws_n, 2, 1, news["status"])
            _xlsx_cell(ws_n, 2, 6, DIAG_NEWS_COVERAGE.get(news["status"], "两个窗口均未查到可核实的公司重大进展。") + (news["coverage_note"] or ""))
        _style_sheet(ws_n, [14, 14, 28, 18, 10, 40, 34, 30, 42])

    wb.save(path)
    wb.close()


def publish_bundle(project, report_data):
    """Atomically publish all stock-research V1 deliverables inside <project>/xyquant-data/results/stock-research/<UUID>/."""
    summary_text = build_chinese_summary(report_data)
    meta = dict(report_data, summary=summary_text)
    meta["sha256"] = canonical_digest(meta)

    root = data_path(project, RESULTS, create=True)
    target = root / str(uuid4())
    staging = Path(tempfile.mkdtemp(prefix=".research-", dir=root))
    try:
        (staging / "report.md").write_text(render_markdown(meta, summary_text), encoding="utf-8")
        (staging / "report.html").write_text(render_html(meta, summary_text), encoding="utf-8")
        write_factors_csv(staging / "factors.csv", meta)
        write_risks_csv(staging / "risks.csv", meta)
        write_excel(staging / "research.xlsx", meta, summary_text)
        (staging / "metadata.json").write_text(stable_json(meta) + "\n", encoding="utf-8")
        staging.rename(target)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return target, meta, summary_text
