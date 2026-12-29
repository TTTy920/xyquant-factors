"""Render an extracted fund JSON into an offline HTML report and PNG charts."""
import argparse
import csv
from html import escape
import json
from pathlib import Path
from statistics import mean, median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.ticker import PercentFormatter
import numpy as np

BLUE, RED, GREY, TEAL = "#1d3959", "#b54442", "#7d8997", "#36787b"
LABELS = {
    "annual": [("year","年度"),("start_date","区间起始"),("end_date","区间截止"),
        ("fund_return","基金收益"),("benchmark_return","885001 区间收益率"),("classification_date","分类期"),("category","一级分类"),
        ("sector","板块"),("style","风格"),("size","市值"),("peer_rank","排名"),
        ("peer_count","同类数"),("peer_median","同类中位数"),("outrank_rate","超越比例"),
        ("is_partial","净值区间不完整"),("nav_start_date","基准净值日"),("nav_end_date","期末净值日")],
    "rotation": [("report_date","报告期"),("top10_count","披露只数"),("top10_stock_share","前十占股票市值"),
        ("top10_nav_weight","前十占基金净值"),("mapped_weight","前十大内行业映射覆盖"),
        ("switch_rate","切换度"),("stock_score","存量"),("buy_score","增量"),("sell_score","减量"),
        ("window_start","评分窗口起始"),("window_end","评分窗口截止"),("ranked_industries","参与排名行业数")],
    "industry_allocation": [("report_date","报告期"),("industry","申万一级行业"),
        ("stock_value_share","占股票市值"),("nav_weight","占基金净值"),
        ("top10_weight","前十大内部占比"),("change_weight","较上季变动")],
    "scenario_summary":[("dimension","情景维度"),("scenario","情景"),("months","月数"),
        ("mean_excess","月均超额"),("win_rate","超额胜率"),("small_sample","少于6个月")],
    "latest_holding":[("report_date","报告期"),("holding_rank","序号"),("stock_code","代码"),
        ("stock_name","股票简称"),("industry","申万一级行业"),("nav_weight","占基金净值"),
        ("concepts","匹配的 Wind 热门概念")],
    "commentary":[("report_date","报告期"),("report_type","类型"),("managers","期末在任经理"),
        ("market_analysis","市场分析"),("market_outlook","市场展望")],
}
PCT = {"fund_return","benchmark_return","peer_median","outrank_rate","top10_stock_share","top10_nav_weight","mapped_weight",
       "switch_rate","stock_value_share","nav_weight","top10_weight","change_weight","mean_excess","win_rate"}
DIMENSIONS = ["市场","市值风格","成长价值风格","强势板块"]
REPORT_TYPES = {"Q1":"一季报","Q2":"二季报","Q3":"三季报","Q4":"四季报","H1":"中报","H2":"下半年","FY":"年报"}
INDUSTRIES = {
    "上游周期": ("交通运输","基础化工","建筑材料","建筑装饰","有色金属","石油石化","钢铁","煤炭"),
    "中游制造": ("公用事业","国防军工","机械设备","汽车","环保","电力设备"),
    "TMT": ("传媒","电子","计算机","通信"),
    "医药": ("医药生物",),
    "消费": ("农林牧渔","商贸零售","家用电器","社会服务","纺织服饰","美容护理","轻工制造","食品饮料"),
    "大金融": ("房地产","银行","非银金融"),
    "其他": ("综合","无分类"),
}


def configure_font(requested):
    for match in [requested, Path("C:/Windows/Fonts/msyh.ttc")]:
        if match and Path(match).is_file():
            font_manager.fontManager.addfont(str(match))
            plt.rcParams["font.family"] = font_manager.FontProperties(fname=str(match)).get_name()
            break
    else:
        available = {font.name for font in font_manager.fontManager.ttflist}
        for wanted in ("Noto Sans CJK SC","Source Han Sans SC","Microsoft YaHei","PingFang SC"):
            if wanted in available:
                plt.rcParams["font.family"] = wanted
                break
        else:
            raise RuntimeError("需要中文字体，请用 --font 指定字体文件。")
    plt.rcParams.update({"axes.spines.top":False,"axes.spines.right":False,"axes.titleweight":"bold",
                         "axes.unicode_minus":False,"axes.labelcolor":BLUE,"text.color":BLUE,
                         "xtick.color":BLUE,"ytick.color":BLUE})


def save(fig, out, name):
    path = out / (name + ".png")
    fig.savefig(path,dpi=155,bbox_inches="tight",facecolor="white")
    plt.close(fig)
    return path.name


def yearly(data,out):
    if not data:
        return None
    width = max(8,len(data)*.46)
    fig, axis = plt.subplots(figsize=(width,3.8),layout="constrained")
    x = np.arange(len(data))
    series = (("fund_return","基金",RED),("peer_median","同类中位数",BLUE),("benchmark_return","885001",GREY))
    for offset,(field,label,color) in zip((-.25,0,.25),series):
        values = [r[field] if r.get(field) is not None else np.nan for r in data]
        axis.bar(x+offset,values,width=.24,color=color,label=label)
    labels = [f'{r["year"]}*' if r["end_date"][5:]!="12-31" or r["start_date"][5:]!="01-01" else str(r["year"]) for r in data]
    axis.set_xticks(x,labels,rotation=45 if len(data)>14 else 0)
    axis.axhline(0,color=GREY,lw=.8)
    axis.yaxis.set_major_formatter(PercentFormatter(1))
    axis.set_title("分年度区间收益｜基金、同类中位数与 885001",pad=30)
    axis.legend(frameon=False,ncol=3,loc="lower center",bbox_to_anchor=(.5,1))
    return save(fig,out,"01-annual")


def allocation_grid(data):
    full = "full_industry_allocation" in data
    source = data.get("full_industry_allocation",data["industry_allocation"])
    field = "stock_value_share" if full else "top10_weight"
    valid_names = {name for industries in INDUSTRIES.values() for name in industries}
    periods = {}
    for item in source:
        value = item[field]
        if value is None:
            continue
        name = item["industry"] if item["industry"] in valid_names else "无分类"
        period = periods.setdefault(item["report_date"], {})
        period[name] = period.get(name,0) + value
    dates = sorted(periods)
    if full:
        columns = [date[:4]+("H1" if date[5:7]=="06" else "H2") for date in dates]
        basis = "半年报和年报完整持仓，行业权重占股票总市值"
    else:
        columns = [date[:4]+"Q"+str((int(date[5:7])+2)//3) for date in dates]
        basis = "季度前十大重仓，行业权重占前十大重仓股市值"
    rows = []
    for group,names in INDUSTRIES.items():
        for name in names:
            weights = [periods[date].get(name) for date in dates]
            average = mean(w or 0 for w in weights) if weights else None
            rows.append((group,name,weights,average))
    return columns,periods,rows,basis


def allocation_table(columns,rows,out):
    headings = ["板块","行业",*columns,"区间平均配置"]
    with (out/"industry_allocation_matrix.csv").open("w",encoding="utf-8-sig",newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headings)
        for group,name,weights,average in rows:
            writer.writerow([group,name,*weights,average])
    if not columns:
        return "<p>所选区间无可用行业配置数据。</p>"
    head = "".join(f"<th scope='col'>{escape(col)}</th>" for col in headings)
    body = []
    for group,name,weights,average in rows:
        cells = []
        for weight in weights:
            if weight is None:
                cells.append("<td class='zero' aria-label='无持仓记录'></td>")
            else:
                shade = min(0.48,0.06+0.76*weight)
                cells.append(f"<td style='background:rgba(229,115,76,{shade:.3f})'>{weight*100:.2f}</td>")
        body.append(f"<tr><th scope='row'>{group}</th><th scope='row'>{name}</th>"
                    + "".join(cells) + f"<td class='average'>{average*100:.2f}</td></tr>")
    return ("<div class='scroll industry-scroll'><table class='industry'><thead><tr>"+head+
            "</tr></thead><tbody>"+"".join(body)+"</tbody></table></div>")


def rotation(data,out):
    if not data:
        return None
    dates = [r["report_date"] for r in data]
    quarters = np.array([int(s[:4])*4+(int(s[5:7])-1)//3 for s in dates])
    fig, (a,b) = plt.subplots(2,1,figsize=(10,5.6),layout="constrained",sharex=True)
    a.plot(quarters,[r["switch_rate"] if r["switch_rate"] is not None else np.nan for r in data],
           color=BLUE,marker="o",ms=2.7,label="切换度")
    a.plot(quarters,[r["top10_stock_share"] if r["top10_stock_share"] is not None else np.nan for r in data],
           color=GREY,alpha=.8,lw=1,label="前十大占股票市值")
    a.yaxis.set_major_formatter(PercentFormatter(1))
    a.set_ylim(0,1.02)
    a.set_title("行业切换程度与重仓代表性")
    a.legend(frameon=False,ncol=2)
    for key,name,colour in [("stock_score","存量",RED),("buy_score","增量",TEAL),("sell_score","减量",BLUE)]:
        y = [r[key] if r[key] is not None else np.nan for r in data]
        b.plot(quarters,y,label=name,color=colour,marker="o",ms=2.7)
    b.axhline(15.5,color=GREY,lw=.8,ls="--")
    b.set_ylim(1,30)
    b.set_yticks([1,10,15.5,20,30])
    b.set_title("行业轮动得分")
    b.set_ylabel("1–30 分")
    b.legend(frameon=False,ncol=3)
    keep = sorted(set(np.linspace(0,len(dates)-1,min(len(dates),10)).astype(int)))
    b.set_xticks(quarters[keep],[dates[i] for i in keep],rotation=35,ha="right")
    return save(fig,out,"03-rotation")


def scenarios(data,out):
    if not data:
        return None
    fig, axes = plt.subplots(2,2,figsize=(10.7,6.6),layout="constrained")
    max_value = max(.006,max(abs(r["mean_excess"]) for r in data)*1.23)
    for name, axis in zip(DIMENSIONS,axes.flat):
        sample = sorted([r for r in data if r["dimension"] == name],key=lambda r:r["mean_excess"])
        axis.set_title(name)
        axis.set_xlim(-max_value,max_value)
        axis.xaxis.set_major_formatter(PercentFormatter(1))
        axis.axvline(0,color=GREY,lw=.8)
        if not sample:
            axis.text(.5,.5,"无可比较完整月份",transform=axis.transAxes,ha="center")
            axis.set_yticks([])
        else:
            for j,r in enumerate(sample):
                axis.barh(j,r["mean_excess"],color=RED if r["mean_excess"]>=0 else TEAL,
                          alpha=.44 if r["small_sample"] else .9,height=.64)
            axis.set_yticks(range(len(sample)),[f'{r["scenario"]}（{r["months"]}个月）' for r in sample])
    fig.suptitle("四维月度情景｜相对 885001 月均超额",fontsize=14,fontweight="bold")
    return save(fig,out,"04-scenarios")


def concept_totals(data):
    stock_concepts = {}
    for row in data:
        if row["nav_weight"] is None:
            continue
        for concept in row["concepts"]:
            cid = concept["concept_code"]
            name = concept["concept_name"]
            stock_concepts.setdefault((cid,name),{})[row["stock_code"]] = row["nav_weight"]
    return sorted([(sum(stocks.values()), key[1],len(stocks)) for key,stocks in stock_concepts.items()],
                  reverse=True)


def concepts(data,out):
    totals = concept_totals(data)[:12][::-1]
    if not totals:
        return None
    fig,axis = plt.subplots(figsize=(9,max(3,len(totals)*.32+1.25)),layout="constrained")
    axis.barh(range(len(totals)),[val for val,_,_ in totals],color=TEAL,height=.63)
    axis.set_yticks(range(len(totals)),[f"{name}（{n}只）" for _,name,n in totals])
    axis.xaxis.set_major_formatter(PercentFormatter(1))
    axis.set_title("最新前十大重仓股命中的热门概念")
    axis.set_xlabel("命中个股占基金净值合计")
    return save(fig,out,"05-concepts")


def printable(key,value):
    if value is None or value == "":
        return "—"
    if key in ("is_partial","small_sample"):
        return "是" if value else "否"
    if key in ("stock_score","buy_score","sell_score"):
        return f"{value:.2f}"
    if key in PCT:
        return f"{value:.2%}"
    if key == "concepts":
        return "、".join(c["concept_name"] for c in value) if value else "该快照无匹配"
    if key == "report_type":
        return REPORT_TYPES.get(value,value)
    return str(value)


def table(key, data, empty="该区间无可用记录。"):
    if not data:
        return "<p>" + escape(empty) + "</p>"
    labels = LABELS[key]
    headings = "".join(f"<th scope='col'>{escape(v)}</th>" for _,v in labels)
    body = []
    for row in data:
        cells = []
        for field,_ in labels:
            val = printable(field,row.get(field))
            css = " class='long'" if field in {"market_analysis","market_outlook","concepts"} else ""
            cells.append(f"<td{css}>{escape(val)}</td>")
        body.append("<tr>"+"".join(cells)+"</tr>")
    return "<div class='scroll'><table><thead><tr>"+headings+"</tr></thead><tbody>"+"".join(body)+"</tbody></table></div>"


def image(name):
    return f"<img src='{escape(name)}' alt='{escape(name)}'>" if name else ""


def factor_table(data, out):
    window = data["window"]
    path = out/"factor_scores.csv"
    rows = [r for r in data.get("factor_scores", []) if window["start"] <= r["date"] <= window["end"]]
    day = max((r["date"] for r in rows), default=None)
    rows = [r for r in rows if r["date"] == day and r["lookback"] == 3]
    if not rows:
        path.unlink(missing_ok=True)
        return ""
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["date","factor","lookback","score"])
        writer.writeheader()
        writer.writerows(rows)
    head = "".join(f"<th scope='col'>{escape(r['factor'])}</th>" for r in rows)
    cells = "".join(f"<td>{r['score']:.4f}</td>" for r in rows)
    return ("<div id='factor-scores' style='padding-top:20px'><h3>定量因子评分 "
            f"<span class='note' style='display:inline-block;font-weight:400'>回看期 3 个月 · 评分日 {escape(day)}</span></h3>"
            "<div class='scroll'><table style='font-variant-numeric:tabular-nums;white-space:nowrap'><thead><tr>"
            f"{head}</tr></thead><tbody><tr>{cells}</tr></tbody></table></div></div>")


def fallback_summaries(data, periods, allocation_rows):
    messages = {
        "annual": "所选区间缺少可比较的年度排名。表中仍保留可用的分类和收益。业绩评价需结合实际持有区间。",
        "allocation": "所选区间缺少可用的行业配置记录。固定行继续保留全部申万一级行业。此时行业偏好无法判断。",
        "rotation": "所选区间缺少可用的季度轮动指标。轮动评分依赖相邻披露和完整的行业收益窗口。可用行保留在下表。",
        "scenario": "所选区间缺少与 885001 可比的完整月份。情景判断需要可比较样本。可用的收益记录仍保留在数据中。",
        "concepts": "所选区间缺少这一快照的重仓记录。概念结论需要对应报告期的实仓数据。当前概念快照为 2026 年三季末。",
        "commentary": "所选区间缺少可用的定期报告观点。经理的投资思路仍需由有披露的报告佐证。缺失期间无法据此判断观点变化。",
    }
    ranked = [r for r in data["annual"] if r["peer_rank"] is not None]
    if ranked:
        best = max(ranked,key=lambda r:r["outrank_rate"])
        last = ranked[-1]
        messages["annual"] = (
            f"{len(ranked)} 个年度或年内区间有可比排名。{best['year']} 年的同类相对位置高于其他已排名区间，"
            f"位列 {best['peer_rank']}/{best['peer_count']}。"
            f"最新可比区间收益为 {last['fund_return']:+.2%}，同类中位数为 {last['peer_median']:+.2%}。")
    if periods:
        group,name,_,average = max(allocation_rows,key=lambda r:r[3])
        last_date = max(periods)
        last_name,last_weight = max(periods[last_date].items(),key=lambda item:item[1])
        messages["allocation"] = (
            f"统计区间共有 {len(periods)} 期行业配置。{group}板块的{name}平均配置最高，为 {average:.2%}。"
            f"最新一期配置最高的行业是{last_name}，占 {last_weight:.2%}。")
    rotations = data["rotation"]
    switches = [r["switch_rate"] for r in rotations if r["switch_rate"] is not None]
    weights = [r["top10_stock_share"] for r in rotations if r["top10_stock_share"] is not None]
    if rotations:
        switch = median(switches) if switches else None
        weight = median(weights) if weights else None
        switch_note = "区间内没有可比季度的切换度。" if switch is None else (
            f"历史切换度中位数为 {switch:.2%}，"+
            ("低于 35%，切换较少。" if switch < .35 else "高于 35%，切换较多。" if switch > .35 else "相当于 35% 的参照水平。"))
        weight_note = "前十大重仓占股票市值的中位数缺失。" if weight is None else (
            f"前十大重仓占股票市值的中位数为 {weight:.2%}，"+
            ("低于 50%，持仓较分散。" if weight < .5 else "高于 50%，重仓较集中。" if weight > .5 else "相当于 50% 的参照水平。"))
        caveat = "行业轮动得分参考价值有限。" if ((switch is not None and switch < .35) or
                                            (weight is not None and weight < .5)) else ""
        last = rotations[-1]
        score_keys = (("stock_score","存量","原有重仓行业的涨幅排名较靠前"),
                      ("buy_score","增量","新纳入或增配行业的涨幅排名较靠前"),
                      ("sell_score","减量","减仓或退出行业的涨幅排名较靠后"))
        available = [(last[key],title,meaning) for key,title,meaning in score_keys if last[key] is not None]
        if available:
            value,title,meaning = max(available,key=lambda item:item[0])
            detail = f"最新季度{title}得分为 {value:.2f} 分"+(f"，{meaning}。" if value > 15.5 else "。")
        else:
            detail = "最新季度的评分缺失。"
        messages["rotation"] = switch_note+weight_note+caveat+detail
    scenarios_available = data["scenario_summary"]
    if scenarios_available:
        sample = [r for r in scenarios_available if not r["small_sample"]] or scenarios_available
        best = max(sample,key=lambda r:r["mean_excess"])
        worst = min(sample,key=lambda r:r["mean_excess"])
        messages["scenario"] = (
            f"在{best['scenario']}情景下，月均超额为 {best['mean_excess']*100:+.2f} 个百分点，"
            f"胜率 {best['win_rate']:.1%}，有 {best['months']} 个月。"
            f"{worst['scenario']}情景的月均超额为 {worst['mean_excess']*100:+.2f} 个百分点。"
            "情景结果衡量历史相对表现，样本量随情景变化。")
    holdings = data["latest_holding"]
    if holdings:
        totals = concept_totals(holdings)
        summary = f"该期返回 {len(holdings)} 只重仓股。"
        if all(r["nav_weight"] is not None for r in holdings):
            summary += f"合计占净值 {sum(r['nav_weight'] for r in holdings):.2%}。"
        else:
            summary += "部分净值权重缺失，合计权重需结合明细解读。"
        if totals:
            weight,name,count = totals[0]
            summary += f"匹配权重最高的是{name}，命中 {count} 只股票，已披露权重合计 {weight:.2%}。"
        else:
            summary += "交接快照的热门概念清单中无可展示的匹配权重。"
        messages["concepts"] = summary
    comments = data["commentary"]
    if comments:
        last = comments[-1]
        fields = "与".join(title for field,title in (("market_analysis","市场分析"),("market_outlook","市场展望")) if last.get(field))
        messages["commentary"] = (
            f"区间内有 {len(comments)} 条定期报告观点。最新报告期为 {last['report_date']}，收录{fields or '的观点字段为空'}。"
            "报告文本可与同期持仓对照，观察经理披露的判断和执行情况。")
    return messages


def render(data,out,font=None):
    configure_font(font)
    out.mkdir(parents=True,exist_ok=True)
    fund = data["fund"]
    window = data["window"]
    charts = {"annual":yearly(data["annual"],out),"rotation":rotation(data["rotation"],out),
              "scenario":scenarios(data["scenario_summary"],out),"concepts":concepts(data["latest_holding"],out)}
    columns,periods,allocation_rows,basis = allocation_grid(data)
    industry_html = allocation_table(columns,allocation_rows,out)
    summaries = fallback_summaries(data,periods,allocation_rows)
    summaries.update(data.get("section_summaries",{}))
    def lead(key):
        return f'<p class="summary">{escape(summaries[key])}</p>'
    for key,labels in LABELS.items():
        with (out/f"{key}.csv").open("w",encoding="utf-8-sig",newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow([k for k,_ in labels])
            for row in data.get(key,[]):
                fields = [row.get(k) for k,_ in labels]
                writer.writerow([json.dumps(v,ensure_ascii=False) if isinstance(v,list) else v for v in fields])

    title = escape(f'{fund["fund_name"]}（{fund["fund_code"]}）')
    start, end = [escape(window[k]) for k in ["start","end"]]
    coverage = data["concept_coverage"]
    data_end = escape(window["performance_snapshot"])
    holdings_end = escape(window["holding_snapshot"])
    alias = data.get("requested_alias")
    alias_note = f'<p>查询份额 {escape(alias)} 已映射至分类池代表份额，以下收益采用代表份额。</p>' if alias else ""
    manager = data.get("manager_scope")
    manager_note = f"<p>{escape(manager)}管理以来</p>" if manager else ""
    page = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>{title}｜基金画像</title>
    <style>
    body{{margin:0;color:#1d3959;background:#f3f6f8;font:15px/1.65 "Microsoft YaHei",sans-serif}}
    main{{max-width:1200px;margin:auto;padding:30px 22px 60px}} header,section{{background:white;border:1px solid #dbe2e9;
    margin:0 0 18px;padding:20px 24px;border-radius:10px}} h1,h2,h3{{margin:0 0 10px}}
    p{{margin:8px 0 16px}} .summary{{color:#203b56;font-size:15px;line-height:1.85}}
    .note{{color:#506279;font-size:13px}} .scroll{{overflow:auto;max-height:590px}}
    table{{border-collapse:collapse;width:100%;font-size:13px}} th,td{{border:1px solid #dce3ea;padding:6px 9px;
    text-align:left;vertical-align:top;min-width:60px}} th{{background:#edf3f8;position:sticky;top:0}} td.long{{min-width:300px;white-space:pre-wrap;overflow-wrap:anywhere}}
    tbody tr:nth-child(even){{background:#f8fafc}} img{{max-width:100%;height:auto;display:block;margin:12px auto}}
    .industry-scroll{{max-height:none}} .industry{{min-width:100%;width:max-content;font-variant-numeric:tabular-nums}}
    .industry th,.industry td{{min-width:75px;padding:4px 9px;text-align:center;white-space:nowrap;color:#1d2736}}
    .industry tbody th{{position:static;background:#fafbfd}} .industry thead th{{position:static;background:#162955;color:white}}
    .industry td.zero{{background:#f3f6f8}} .industry td.average{{background:#fcf1ca}}
    </style><main><header><h1>{title}</h1>{manager_note}<p>查询区间为 {start} 至 {end}。业绩数据截至 {data_end}，持仓与观点快照截至 {holdings_end}。</p>{alias_note}</header>
    <section><h2>1. 年度分类与排名</h2>{lead("annual")}<p class="note">历史年度使用年末分类，2026 年使用中报分类。图中 * 表示统计区间经过截取。
    只有完整覆盖该排名区间的同类基金入榜。885001 按基金用于计算区间收益的两个净值日期取收盘点位。</p>{image(charts["annual"])}{table("annual",data["annual"])}{factor_table(data,out)}</section>
    <section><h2>2.1 行业配置情况</h2>{lead("allocation")}
    <p class="note">{basis}。表内单位为 %。区间平均采用可用报告期等权，单期未持有行业按零计入平均。</p>{industry_html}</section>
    <section><h2>2.2 行业切换与轮动能力</h2>{lead("rotation")}<p class="note">切换度基于季度前十大重仓股，可受价格波动和名单变化影响。
    三项得分使用季末前后窗口，区间中点为 15.5 分。评分因行情、映射或完整窗口缺失时留空。</p>
    {image(charts["rotation"])}{table("rotation",data["rotation"])}</section>
    <section><h2>3. 情景分析与能力圈</h2>{lead("scenario")}<p class="note">
    每月可计入两个强势板块。浅色条对应少于 6 个月，仅供方向性观察。</p>{image(charts["scenario"])}{table("scenario_summary",data["scenario_summary"])}
    </section><section><h2>4. 最新一期重仓股概念</h2>{lead("concepts")}<p class="note">持仓和概念快照日均为 {holdings_end}。
    Wind 热门概念清单中 {coverage["available_indexes"]}/{coverage["index_count"]} 个指数有成分返回。个股可归属多个概念，概念权重不可直接相加。</p>
    {image(charts["concepts"])}{table("latest_holding",data["latest_holding"],"所选区间无本次快照的前十大重仓记录。")}</section>
    <section><h2>5. 基金经理季报观点回顾</h2>{lead("commentary")}<p class="note">经理字段表示报告期末在任人员，
    多人共管时观点按基金报告展示。</p>{table("commentary",data["commentary"])}</section></main></html>"""
    path = out / "report.html"
    path.write_text(page,encoding="utf-8")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("payload",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--font",type=Path)
    args = parser.parse_args()
    data = json.loads(args.payload.read_text(encoding="utf-8-sig"))
    if data["schema_version"] != "1":
        raise ValueError("当前绘图技能接受 schema_version=1")
    print(render(data,args.output,args.font))


if __name__ == "__main__":
    main()

