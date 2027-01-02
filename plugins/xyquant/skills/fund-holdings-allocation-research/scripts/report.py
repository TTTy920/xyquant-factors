"""Produce a portable Chinese research note from the same payload as the graph."""
from decimal import Decimal, ROUND_DOWN
from html import escape
from math import isclose
import re

from index_labels import describe_issue, index_label


TITLES = dict(resolve="份额与比较基准", holdings="股票持仓明细", profile="行业配置",
              compare="行业超低配", changes="两期行业偏离变化", history="半年度行业偏离")


def clean(value):
    if value is None:
        return "—"
    s = " ".join(str(value).split())
    return re.sub(r"([\\`*_\[\]|])", r"\\\1", escape(s, quote=False))


def number(x, signed=False):
    if x is None:
        return "—"
    if abs(x) < 1e-9:
        return "0.00"
    if abs(x) < .005:
        return format(x, "+.2g" if signed else ".2g").replace("-", "−")
    return format(x, "+.2f" if signed else ".2f").replace("-", "−")


def pct(x):
    return number(x) + "%" if x is not None else "—"


def pp(x):
    return number(x, True)


def interval(row, prefix="gap", fmt=pp, unit="pp"):
    a, b = (row.get(prefix + "_" + k + "_" + unit) for k in ("lower", "upper"))
    if a is None or b is None:
        return "—"
    if isclose(a, b, abs_tol=1e-9) or fmt(a) == fmt(b):
        return fmt(a)
    return fmt(a) + " 至 " + fmt(b)


def table(headers, rows):
    def line(xs):
        return "| " + " | ".join(map(str, xs)) + " |"
    return "\n".join([line(headers), line(["---"] + ["---:"]*(len(headers)-1))] +
                     [line(row) for row in rows])


def chart_block(chart):
    return [f"![申万一级行业配置与偏离]({chart})"] if chart else []


def issue(obj, default=None):
    return clean(describe_issue(obj.get("benchmark_selection"), obj.get("reason") or default))


def basket(obj):
    sel = obj.get("benchmark_selection") or {}
    if not sel:
        raw = (obj.get("contract_context") or {}).get("raw")
        return "当期业绩比较基准原文为「" + clean(raw) + "」。" if raw else ""
    if sel.get("source") == "指定指数":
        labels = "、".join(clean(index_label(sel, code)) for code in sel["ratios"])
        return f"本次以客户指定指数{labels}为比较基准。"
    items = []
    for c in sel.get("components", []):
        label = clean(index_label(sel, c["code"]))
        weight = pct(100*c["equity_weight"])
        items.append(f"{label}占 {weight}")
    raw = ("业绩比较基准为「" + clean(sel["raw"]).replace("\\*", " × ").replace("%+", "% + ") + "」。"
           if sel.get("raw") else "")
    return raw + ("若选取其中的权益部分进行比较，" if raw else "权益组合中，") + "、".join(items) + "。"


def snapshot(obj):
    dates = (obj.get("quality") or {}).get("dates") or {}
    period = obj.get("period") or (obj.get("fund") or {}).get("period")
    sel = obj.get("benchmark_selection")
    different = [f"{clean(index_label(sel, code))}取 {clean(date)}" for code, date in dates.items() if date != period]
    return "指数权重快照中，" + "，".join(different) + "。" if different else ""


def unavailable(obj):
    q = obj.get("quality") or {}
    why = issue(obj, "当期持仓或行业分类不足以完成比较").rstrip("。")
    coverage = ""
    if q.get("coverage") is not None and q["coverage"] < 1 - 1e-9:
        coverage = f"已取得同期权重的指数占权益基准的 {pct(q['coverage']*100)}。"
    return f"**本期无法计算完整的行业偏离。** {why}。{coverage}"


def overview(f):
    count = f["stock_count"]
    if f["scope"] == "heavy":
        return _quarter_summary(f)
    else:
        text = f"完整持仓共 {count} 只股票。"
        if f.get("stock_position_pct") is not None:
            text += f"股票市值占基金净值的 {pct(f['stock_position_pct'])}。"
        if count >= 10 and f.get("concentration"):
            cr = f["concentration"]
            text += f"前五大、前十大持股分别占股票市值的 {pct(cr['cr5_pct'])} 和 {pct(cr['cr10_pct'])}。"
    top = [r for r in f.get("industries", []) if r["sector"] != "未分类"][:3]
    if top:
        text += ("按已分类股票归一化后，" if f["scope"]=="full" else "按披露权重排序，") + "、".join(
            f"{clean(r['sector'])}占 {pct(r['fund_pct'])}" for r in top) + "。"
    if f.get("unclassified_pct", 0) > 1e-9:
        text += f"未分类股票共 {f['unclassified_count']} 只，占股票市值的 {pct(f['unclassified_pct'])}。"
        if f["scope"]=="full" and top:
            text += "行业统计已剔除这些股票，原始持股明细不变。"
    return text


def distribution(f):
    if not f.get("industries"):
        return clean(f.get("reason") or "本期缺少可用的行业分布。")
    unit = "占已分类股票市值" if f.get("scope") == "full" else "占全部股票市值"
    return table(["申万一级行业", "股票数", unit],
                 ((clean(r["sector"]), r["stock_count"], pct(r["fund_pct"]))
                  for r in f.get("industries", [])))


def holdings(f):
    rows = f.get("holdings") or f.get("top_holdings") or []
    def units(n):
        return f"{n:,.2f}".removesuffix(".00") if n is not None else "—"
    return table(["证券代码", "证券名称", "申万一级", "数量（股）", "市值（元）", "占净值", "占股票市值"],
                 ((clean(x["code"]), clean(x["name"]), clean(x["sector"]), units(x["quantity"]),
                   units(x["market_value"]), pct(x["nav_pct"]), pct(x["fund_pct"])) for x in rows))


def leaders(rows):
    for label, field, sign in (("超配", "gap_lower_pp", 1), ("低配", "gap_upper_pp", -1)):
        side = [r for r in rows if r.get("direction") == label]
        if side:
            yield max(side, key=lambda x: sign*x[field])


def headline(rows):
    picks = list(leaders(rows))
    if not picks:
        return "按现有披露和可归类权重，尚无可确认的行业超配或低配。"
    pieces = []
    for r in picks:
        if r.get("gap_pp") is None:
            pieces.append(f"**{clean(r['sector'])}**{_minimum(r)}")
        else:
            pieces.append(f"**{clean(r['sector'])}**{r['direction']} {number(abs(r['gap_pp']))} 个百分点")
    return "，".join(pieces) + "。"


def _minimum(row):
    """For either direction round the guaranteed magnitude toward zero, never upward."""
    direction = row["direction"]
    if direction not in ("超配", "低配"):
        return "方向待确认" if direction == "待确认" else clean(direction)
    size = row["gap_lower_pp"] if direction == "超配" else -row["gap_upper_pp"]
    amount = Decimal(str(size)).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    return (f"至少{direction} {amount} 个百分点" if amount > 0 else f"可确认{direction}")


def _quarter_summary(f):
    holdings = f.get("top_holdings") or []
    rows = [x for x in f.get("industries", []) if x["sector"] != "未分类"]
    intro = (f"本期披露的 {f['stock_count']} 条重仓证券记录合计占股票市值的 "
             f"**{pct(f['weight_sum_pct'])}**")
    if f.get("nav_weight_sum_pct") is not None:
        intro += f"，占基金净值的 {pct(f['nav_weight_sum_pct'])}"
    intro += "。"
    if rows:
        top = rows[:3]
        intro += "按重仓股占全部股票市值的比例排序，" + "、".join(
            f"{clean(x['sector'])}占 {pct(x['fund_pct'])}" for x in top)
        if len(top) > 1:
            intro += f"，合计 {pct(sum(x['fund_pct'] for x in top))}"
        intro += "。"
    if f.get("unclassified_pct", 0) > 1e-9:
        intro += f"未分类的重仓股占股票市值的 {pct(f['unclassified_pct'])}。"
    if holdings:
        labels = []
        for x in holdings[:3]:
            label = clean(x.get("name") or x["code"])
            if x.get("name"):
                label += f"（{clean(x['code'])}）"
            labels.append(f"{label}占 {pct(x['fund_pct'])}")
        intro += "按证券代码分别统计，" + "、".join(labels) + "。"
    return intro


def _quarter_comparison(r, chart):
    """Only the observed allocation and supported minimums belong in the client note."""
    f = r["fund"]
    body = [_quarter_summary(f)] + chart_block(chart)
    if r["status"] != "ok":
        return body + [distribution(f), unavailable(r), basket(r)]
    rows = sorted((x for x in r["industries"] if x["sector"] != "未分类"),
                  key=lambda x: -x["fund_pct"])
    body += ["## 与同期基准比较", basket(r), snapshot(r)]
    bench_unc = (r.get("benchmark") or {}).get("unclassified_pct", 0)
    if bench_unc > 1e-9:
        body.append(f"权益基准剔除了 {pct(bench_unc)} 的未分类权重，其余部分归一化至 100%。")
    over, under, pending = [sum(x["direction"] == k for x in rows) for k in ("超配", "低配", "待确认")]
    counts = [f"{n} 个行业{d}" for n,d in ((over,"超配"),(under,"低配")) if n]
    if counts:
        extra = "，暂无可确认低配的行业" if not under else ("，暂无可确认超配的行业" if not over else "")
        body.append(f"在 {len(rows)} 个申万一级行业中，已披露的持仓可确认 " + "、".join(counts) + extra + "。")
    for x in leaders(rows):
        sector = clean(x["sector"])
        if x["direction"] == "超配":
            body.append(f"**{sector}{_minimum(x)}。** 该行业已披露的重仓股占全部股票市值的 "
                        f"{pct(x['fund_pct'])}，高于基准的 {pct(x['index_pct'])}。")
        else:
            body.append(f"**{sector}{_minimum(x)}。** 即使把其余未披露及未分类股票都计入这个行业，"
                        f"其权重仍低于基准的 {pct(x['index_pct'])}。")
    if pending:
        message = f"还有 {pending} 个行业的偏离方向待确认。" if counts else f"共 {pending} 个行业的偏离方向待确认。"
        example = next((x for x in rows if x["direction"]=="待确认"
                        and x["fund_pct"]>0 and x["index_pct"]-x["fund_pct"]>=0.01), None)
        if example:
            message += (f"例如，{clean(example['sector'])}已披露的权重为 {pct(example['fund_pct'])}，"
                        f"基准为 {pct(example['index_pct'])}。其余持仓仍可能覆盖这部分差额，因此暂不能判断为低配。")
        body.append(message)
    else:
        body.append("全部可比行业的方向均可判断，待确认行业为 0 个。")
    body.append("测算单个行业的权重上界时，假设其余未披露或未分类的股票全部归入该行业。"
                "由于每次测算都使用同一部分股票，各行业的上界不能相加。")
    shown = [x for x in rows if x["fund_stock_count"] > 0 or x["direction"] in ("超配","低配")]
    if shown:
        body.append("## 重仓股涉及的行业及可确认的偏离")
        body.append(table(["申万一级", "已披露重仓股占全部股票市值", "基准行业权重", "偏离判断"],
                          ((clean(x["sector"]), pct(x["fund_pct"]) if x["fund_stock_count"] else "未披露",
                            pct(x["index_pct"]), _minimum(x))
                           for x in shown)))
        if counts:
            body.append("最低幅度按未舍入权重计算，向下保留两位小数。")
    return body


def comparison(r, chart):
    f = r["fund"]
    if f["scope"] == "heavy":
        return _quarter_comparison(r, chart)
    if r["status"] != "ok":
        return [unavailable(r), basket(r), overview(f)] + chart_block(chart) + [distribution(f)]
    rows = [x for x in r["industries"] if x["sector"] != "未分类"]
    qualifier = ("按双方已分类股票分别归一化后，" if f.get("unclassified_pct") or
                 (r.get("benchmark") or {}).get("unclassified_pct") else "")
    body = [qualifier + headline(rows), overview(f), basket(r), snapshot(r)]
    bench_unc = (r.get("benchmark") or {}).get("unclassified_pct", 0)
    if bench_unc > 1e-9:
        body.append(f"权益基准已剔除 {pct(bench_unc)} 的未分类权重，剩余部分归一化至 100%。")
    body.append(composition_note(r))
    body += chart_block(chart)
    if r.get("stock_contributors"):
        for x in leaders(rows):
            sector = x["sector"]
            same = [a for a in r["stock_contributors"].get(sector, []) if a["gap_pp"]*x["gap_pp"] > 0]
            if same:
                a = same[0]
                name = clean(a.get("name") or a["code"])
                body.append(f"以**{clean(sector)}**为例，{name}在基金和基准已分类股票中的权重分别为 "
                            f"{pct(a['fund_pct'])} 和 {pct(a['index_pct'])}，相差 {pp(a['gap_pp'])} 个百分点。")
    rows.sort(key=lambda x: -x["gap_pp"])
    body.append("## 行业权重对照")
    body.append(table(["申万一级", "基金行业权重", "基准行业权重",
                       "超低配（百分点）", "判断"],
                      ((clean(x["sector"]), pct(x["fund_pct"]), pct(x["index_pct"]),
                        interval(x), clean(x["direction"])) for x in rows)))
    return body

def date_of(row):
    return clean(row.get("period") or (row.get("fund") or {}).get("period"))


def movement(v):
    if abs(v) < 1e-9:
        return "持平"
    return ("上升 " if v > 0 else "下降 ") + number(abs(v)) + " 个百分点"


def composition_note(r):
    """Show the leg explaining the largest observed loss of classification coverage."""
    observations = r.get("observations") or ([r.get("before"),r.get("after")] if r.get("before") else [r])
    items = [(leg["excluded_contribution_pp"], row, code, leg)
             for row in observations if row and row.get("status")=="ok"
             for code,leg in ((row.get("quality") or {}).get("classification_by_index") or {}).items()]
    if not items:
        return ""
    _, row, code, leg = max(items, key=lambda v:v[0])
    if pct(leg["equity_pct"]) == pct(leg["share_of_classified_pct"]) or leg["excluded_contribution_pp"]<=1.e-9:
        return ""
    label = index_label(row.get("benchmark_selection"),code)
    return (f"{date_of(row)}，{label}有 {pct(leg['unclassified_within_index_pct'])} 的权重缺少同期行业分类。"
            f"该指数在合同权益基准中占 {pct(leg['equity_pct'])}，在已分类基准权重中占 "
            f"{pct(leg['share_of_classified_pct'])}。")

def change_note(r, chart):
    a, b = r.get("before") or {}, r.get("after") or {}
    if r["status"] != "ok":
        notes = [issue(r, "两期数据暂不可比。")]
        for obj in (a, b):
            if obj:
                notes.append(date_of(obj) + "　" + (issue(obj) if obj.get("reason") else
                                                     ("本期可比。" if obj.get("status") == "ok" else "本期无法完成比较。")))
        return notes
    rows = r["industries"]
    body = []
    if r["contract_changed"] or r["equity_mix_changed"]:
        effective = clean((b.get("benchmark_selection") or {}).get("effective_from"))
        what = "权益组合发生变化" if r["equity_mix_changed"] else "权益指数及归一化比例未变"
        body += [f"**本期条款自 {effective} 生效，{what}。**",
                 "上期" + basket(a), "本期" + basket(b)]
    else:
        body += [basket(b)]
    from quality_controls import coverage_notice
    body += [snapshot(a), snapshot(b)]
    if note := coverage_notice(r):
        body.append(note)
    body.append(composition_note(r))
    key = [x for x in rows if x["gap_change_direction"] in ("上升", "下降")]
    flip = [x for x in key if {x["before_direction"], x["after_direction"]} == {"超配","低配"}]
    picks = key[:1] + [x for x in flip if x not in key[:1]][:1]
    if len(picks) < 2:
        picks = key[:2]
    for x in picks:
        dirs = x["before_direction"], x["after_direction"]
        transition = ""
        if set(dirs) == {"超配","低配"}:
            transition = f"由{dirs[0]}转为{dirs[1]}，"
        elif dirs[0] == dirs[1] and dirs[0] in ("超配","低配"):
            wider = (dirs[0] == "超配") == (x["gap_change_direction"] == "上升")
            transition = dirs[0] + ("扩大，" if wider else "收窄，")
        body.append(f"**{clean(x['sector'])}**{transition}偏离从 {interval(x,'before_gap')} 变为 "
                    f"{interval(x,'after_gap')} 个百分点。基金行业权重{movement(x['fund_change_pp'])}，"
                    f"基准行业权重{movement(x['index_change_pp'])}，两者相减后，偏离变化为 "
                    f"{interval(x,'gap_change')} 个百分点。")
    if not picks:
        body.append("两期比较未发现方向明确的偏离变化。")
    body += chart_block(chart)
    body.append("## 主要行业变化")
    body.append("按偏离变化绝对值列示前八项，权重变化及偏离单位均为百分点。两期均按基金和基准各自已分类股票归一化。")
    for point in (a, b):
        uf, ub = point["fund"]["unclassified_pct"], point["benchmark"]["unclassified_pct"]
        if uf+ub > 1e-9:
            body.append(f"{date_of(point)} 基金、基准分别剔除未分类权重 {pct(uf)}、{pct(ub)}。")
    body.append(table(["行业", "基金权重（上期 → 本期）", "基准权重（上期 → 本期）",
                       "上期偏离", "本期偏离", "基金变动", "基准变动", "偏离变化", "方向"],
                      ((clean(x["sector"]), pct(x["before_fund_pct"])+" → "+pct(x["after_fund_pct"]),
                        pct(x["before_index_pct"])+" → "+pct(x["after_index_pct"]), interval(x,"before_gap"),
                        interval(x,"after_gap"), pp(x["fund_change_pp"]), pp(x["index_change_pp"]),
                        interval(x,"gap_change"), x["gap_change_direction"]) for x in rows[:8])))
    body.append("偏离变化反映两期相对权重的差异。仅凭披露快照，无法区分交易调整和价格变化的影响。")
    return body


def historical(r, chart):
    obs = r.get("observations") or []
    valid = [o for o in obs if o["status"] == "ok"]
    if not obs:
        return [unavailable(r)]
    body = [f"区间内共 {len(obs)} 个半年末，其中 **{len(valid)} 期可比**。按半年报和年报的完整股票持仓逐期计算。"]
    from quality_controls import coverage_notice
    if note := coverage_notice(r):
        body.append("行业偏离按已分类股票分别归一化后计算。" + note)
    body.append(composition_note(r))
    missing = [o for o in obs if o["status"] != "ok"]
    if missing:
        body.append("以下报告期保留空缺，不计入超低配次数。")
        body.append(table(["报告期", "缺口"], ((date_of(o), issue(o)) for o in missing)))
    if not valid:
        return body
    latest = valid[-1]
    body += ["最近可比期为 " + date_of(latest) + "。" + headline(latest["industries"]),
             basket(latest) if r.get("benchmark_override") else "最近可比期" + basket(latest), snapshot(latest)]
    for sw in r.get("benchmark_switches") or []:
        older, newer = [next(o for o in obs if o["period"] == sw[k]) for k in ("from_period", "to_period")]
        kind = "权益组合发生变化" if sw["equity_mix_changed"] else "条款变更，权益组合未变"
        date = clean(newer["benchmark_selection"].get("effective_from"))
        body.append(f"**{date} 起{kind}。** " + date_of(older) + " 的" + basket(older) +
                    ("" if newer == latest else date_of(newer) + " 的" + basket(newer)))
    body += chart_block(chart)
    summary = {x["sector"]: x for x in r["sector_summary"]}
    selected = [x["sector"] for x in leaders(latest["industries"])]
    for side in ("over", "under"):
        candidates = [x for x in summary.values() if x[side] and x["sector"] not in selected]
        if candidates:
            selected.append(max(candidates, key=lambda x: x[side])["sector"])
    if not selected:
        return body + ["在最近可比期没有方向明确的偏离。"]
    matrix = {o["period"]: {x["sector"]:x for x in o["industries"]} for o in valid}
    rows = []
    body.append("## 重点行业回看")
    body.append("偏离为归一化后的基金行业权重减去基准行业权重，单位为百分点。缺失报告期不参与统计。")
    for sector in selected:
        series = [(d, xs[sector]) for d, xs in matrix.items() if sector in xs]
        lo, hi = (fn(series, key=lambda t: t[1]["gap_pp"]) for fn in (min, max))
        v = summary[sector]
        def extreme(pair):
            return clean(pair[0][:7])+"（"+pp(pair[1]["gap_pp"])+"）"
        last = matrix[latest["period"]].get(sector)
        rows.append((clean(sector), v["observed"], v["over"], v["under"], v["flat"],
                     extreme(lo), extreme(hi), pp(last["gap_pp"]) if last else "—"))
    body.append(table(["行业","可比期数","超配","低配","持平","最低值所在期","最高值所在期","最近一期偏离"],rows))
    for x in leaders(latest["industries"]):
        sec = x["sector"]
        msg = (f"**{clean(sec)}**在 {summary[sec]['observed']} 个可比期中有 "
               f"{summary[sec]['over' if x['direction']=='超配' else 'under']} 期确认{x['direction']}。"
               f"最近一期基金和基准的行业权重分别为 {pct(x['fund_pct'])} 和 {pct(x['index_pct'])}，"
               f"偏离为 {interval(x)} 个百分点。")
        idx = obs.index(latest)
        if idx and sec in matrix.get(obs[idx-1]["period"], {}):
            prev = matrix[obs[idx-1]["period"]][sec]
            bounds = {"gap_lower_pp":x["gap_lower_pp"]-prev["gap_upper_pp"],
                      "gap_upper_pp":x["gap_upper_pp"]-prev["gap_lower_pp"]}
            msg += f"与上个半年末相比，偏离变化为 {interval(bounds)} 个百分点。"
        body.append(msg)
    return body


def build_note(r, chart=None):
    from product_scope import guard_report
    r = guard_report(r)
    action, identity = r["action"], r.get("fund_identity") or {}
    direct = bool(r.get("scope_note")) and action != "resolve"
    f = r.get("fund") or {}
    name = clean(identity.get("requested_name") or identity.get("initial_name") or "基金")
    code = clean(identity.get("requested_code") or identity.get("initial_code"))
    title = TITLES[action]
    if action == "compare" and r["status"] != "ok":
        title = "行业配置与基准覆盖情况"
    if action == "compare" and f.get("scope") == "heavy":
        title = "季报重仓股及行业配置"
    if action == "history" and r.get("periods"):
        period = clean(r["periods"][0]) + " 至 " + clean(r["periods"][-1])
    elif action == "changes" and r.get("before"):
        period = date_of(r["before"]) + " 至 " + date_of(r["after"])
    else:
        period = date_of(r)
    if r.get("status") == "lookthrough_required" and r.get("start"):
        period = clean(r["start"]) + " 至 " + (period if period != "—" else "最近一期")
    subtitle = f"{code}　·　{period}" if period != "—" else code
    if direct:
        title = "直接持股与分析范围" if action != "profile" else "直接持股的行业分布"
        if f:
            subtitle += "　·　" + ("已披露的重仓股" if f.get("scope") == "heavy" else "直接持有的全部股票")
    elif action != "resolve":
        subtitle += "　·　" + ("披露重仓股" if f.get("scope") == "heavy" else "完整股票持仓")
    if f.get("release_date"):
        subtitle += "　·　披露于 " + clean(f["release_date"])
    body = [f"# {name}｜{title}",subtitle]
    if identity.get("requested_code") != identity.get("initial_code"):
        body.append(f"所查询份额对应初始份额 {clean(identity.get('initial_name'))}（{clean(identity.get('initial_code'))}），"
                    "持仓按初始份额披露。")
    elif re.fullmatch(r"[0-9]{6}\.(SZ|SH)", str(identity.get("user_query", "")).upper()):
        body.append("交易代码为 " + clean(identity["user_query"]) + "，持仓披露代码为 " + code + "。")
    if r["status"] == "lookthrough_required":
        return "\n\n".join(body + [r["reason"]]) + "\n"
    if direct:
        body.append(r["scope_note"])
    if not identity and r.get("reason"):
        return "# " + title + "\n\n" + issue(r) + "\n"
    if action == "resolve":
        if r.get("reason"):
            body.append(issue(r))
        body.append(basket(r))
        sel = r.get("benchmark_selection") or r.get("contract_context") or {}
        if sel.get("effective_from"):
            body.append(f"该条款自 {clean(sel['effective_from'])} 生效。" +
                        (f"本段有效期截至 {clean(sel['effective_to'])}。" if sel.get("effective_to") else ""))
    elif action == "history":
        body.extend(historical(r, chart))
    elif action == "changes":
        body.extend(change_note(r, chart))
    elif not f:
        body.append(clean(r.get("reason") or "该期暂无可用持仓。"))
    elif action == "compare":
        body.extend(comparison(r, chart))
    else:
        description = overview(f)
        if direct:
            description = (description.replace("完整持仓共", "直接持股共").replace("股票市值占基金净值", "直接持股市值占基金净值")
                           .replace("全部股票市值", "直接持股市值"))
        body += [description] + chart_block(chart)
        body.append(holdings(f) if action=="holdings" else distribution(f))
    return "\n\n".join(part for part in body if part) + "\n"
