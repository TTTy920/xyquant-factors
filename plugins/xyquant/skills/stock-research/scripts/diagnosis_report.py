"""Render the customer-facing Markdown directly from the calculated diagnosis."""
from html import escape
import re


DECISIONS = {
    "supports_holding": "支持继续持有", "does_not_support_holding": "不支持继续持有",
    "review": "观望复核", "insufficient_data": "数据不足",
}
BANDS = {"top": "前 30%", "middle": "中档", "bottom": "后 30%"}
HOLDINGS = {
    "entered": "新进", "exited": "退出", "increased": "占比上升", "decreased": "占比下降",
    "unchanged": "占比持平", "not_held_both": "两期均未持有",
    "no_comparable_previous": "仅一期完整", "reported_only": "仅有原始记录，持仓未知",
    "catalog_only": "仅有目录，持仓未知", "no_verified_snapshot": "缺完整快照，持仓未知",
    "not_available": "持仓未知",
}
NEWS_COVERAGE = {
    "unavailable": "无法联网或核验原文。", "not_searched": "本次未执行新闻检索。",
    "invalid_input": "新闻输入未通过校验。", "partial": "仅完成部分核验。",
}


def plain(value):
    """Display host-provided text as literal Markdown, including inside table cells."""
    return re.sub(r"([\\\x60*_\[\]|~#!])", r"\\\1", escape(" ".join(value.split()), quote=False))


def source_link(item):
    return f"[{plain(item['source'])}](<{item['url']}>)"


def factor_summary(verdict):
    counts = verdict["bands"]
    if verdict["reason"] == "no_common_factor_date":
        return "缺少可核验的共同截面。"
    if verdict["reason"] == "stale_factor_date":
        return f"截面距截止日 {verdict['factor_age_days']} 个自然日，超过 7 日。"
    return (f"可分档 {verdict['rankable_factors']} 项，前档 {counts['top']} 项、"
            f"中档 {counts['middle']} 项、后档 {counts['bottom']} 项。")


def factor_table(data, factors):
    lines = ["| 因子 | 原值 | 优先方向 | 名次／有效样本数 | 相对位置 | 分档 |",
             "|---|---:|---|---:|---:|---|"]
    for factor, direction in factors.items():
        row = data["ranks"].get(factor, {})
        rank, total, value = row.get("rank"), row.get("valid_count"), row.get("value")
        rank_text = "—" if total is None else f"{rank or '—'}／{total}"
        if (row.get("tie_count") or 0) > 1:
            rank_text += f"（{row['tie_count']} 只并列）"
        position = row.get("top_position_pct")
        missing = {"not_in_export": "导出无此股票", "no_finite_value": "因子值缺失",
                   "valid": "有效样本不足 2 只"}.get(row.get("status"), "缺少已校验截面")
        lines.append(f"| {factor} | {format(value, '.10g') if value is not None else '—'} | "
                     f"{'大值优先' if direction == 'descending' else '小值优先'} | {rank_text} | "
                     f"{format(position, '.4f') + '%' if position is not None else '—'} | "
                     f"{BANDS.get(row.get('band'), missing)} |")
    lines.extend(["", "分母为各因子在授权 A 股截面的有效股票数，相对位置越小越靠前。"])
    if "factors" in data["errors"]:
        lines.append(plain(data["errors"]["factors"]) + "。")
    return lines


def snapshot(value):
    if value is None:
        return "未知"
    weight = value["weight"]
    pct = f"{100 * weight:.5g}%" if weight else "0%"
    return f"{value['date']} · {pct}"


def holdings_table(data):
    lines = ["| 策略 | 上期日期及占比 | 最近一期日期及占比 | 变化（百分点） | 状态 |",
             "|---|---|---|---:|---|"]
    notes = []
    for strategy, row in data["holdings"].items():
        change = row["change_pp"]
        state = HOLDINGS[row["change"] or row["status"]]
        lines.append(f"| {strategy} | {snapshot(row['previous'])} | {snapshot(row['current'])} | "
                     f"{format(change, '+.5g') if change is not None else '—'} | {state} |")
        if row["skipped_snapshot_dates"]:
            notes.append(f"{strategy} 跳过不完整快照：" + "、".join(row["skipped_snapshot_dates"]) + "。")
        for observed in row["reported_observations"]:
            notes.append(f"{strategy} {observed['date']} 可核对的原始值为 "
                         f"{observed['reported_raw_weight']:.10g}，该期股票持仓合计未确认。")
        coverage = row.get("catalog_coverage")
        if coverage and row["current"] is None:
            notes.append(f"{strategy} 目录覆盖：{coverage['first_date'] or '未知'} 至 "
                         f"{coverage['latest_date'] or '截止日前末期未知'}。")
    counts = data["holdings_summary"]
    lines.extend(["", f"占比以当期股票持仓合计为分母。{counts['two_verified_snapshots']} 个策略可比较两期，"
                  f"{counts['unknown_holding_state']} 个策略持仓未知。", *notes])
    return lines


def render(data, factors):
    news = data["news"]
    name = plain(news["company_name"] or "简称待核实")
    verdict = data["holding_decision"]
    items = news["items"]
    coverage = NEWS_COVERAGE.get(news["status"], "")
    if news["coverage_note"]:
        coverage += plain(news["coverage_note"])
    event = "两个窗口均未查到可核实的公司重大进展。"
    if items:
        risks = sorted((item for item in items if item["material_risk"]),
                       key=lambda item: item["published"], reverse=True)
        highlights = risks[:2] or items[:1]
        event = " ".join(f"{plain(item['title'])}：{plain(item['impact'])} {source_link(item)}"
                         for item in highlights)
        if coverage:
            event += " " + coverage
    elif coverage:
        event = coverage
    lines = [f"# {name}（{data['stock']}）持有诊断 · {data['as_of']}", "",
             "## 1. 诊断摘要", "",
             f"**因子判断**　{DECISIONS[verdict['status']]}。{factor_summary(verdict)}"
             f"截面日期：{data['factor_date'] or '未知'}。", "",
             f"**事件判断**　{event}", "", "## 2. 四因子表现", "",
             *factor_table(data, factors), "", "四因子规则尚未经过收益回测。", "",
             "## 3. 策略持仓变化", "", *holdings_table(data), "", "## 4. 公司新闻与影响", ""]
    for window, heading in (("recent", "近 7 日新进展"), ("ongoing", "近 30 日仍在影响的重大事项")):
        start, end = news["windows"][window]
        lines.extend([f"### {heading}", "", f"{start} 至 {end}", ""])
        selected = [item for item in items if item["window"] == window]
        window_state = news.get("window_status", {}).get(window, news["status"])
        if window_state in NEWS_COVERAGE:
            lines.extend([NEWS_COVERAGE[window_state] + plain(news["coverage_note"] or ""), ""])
        elif not selected:
            lines.extend(["该窗口未查到可核实的公司重大进展。", ""])
        for item in selected:
            lines.extend([f"**{item['published']} · {plain(item['title'])}**", "",
                          f"已核实事实　{plain(item['summary'])} {source_link(item)}", ""])
            if "background" in item:
                earlier = item["background"]
                lines.extend([f"此前进展（{earlier['published']}）　{plain(earlier['summary'])} {source_link(earlier)}", ""])
            lines.extend([f"可能影响　{plain(item['impact'])}", ""])
            if window == "ongoing":
                lines.extend([f"持续影响依据　{plain(item['ongoing_basis'])}", ""])
            lines.extend([f"下一项可观察进展　{plain(item['watch'])}", ""])
    return "\n".join(lines).rstrip()
