"""生成可离线阅读的市场复盘 HTML。日期专属资料只在对应期使用。"""
import argparse
from datetime import date, datetime, timedelta
from html import escape
from itertools import combinations
from pathlib import Path
from statistics import median
from 行情与快讯 import BROAD, MEGA, OTHERS, SH, collect, importance, industries, market, news
from 生成复盘 import daily_moves, rolling_correlations, volatility_percentile

ROOT=Path(__file__).resolve().parent
GLOBAL={"^N225":"日经225","^HSI":"恒生指数","^STOXX50E":"欧洲斯托克50","^FTSE":"富时100"}
ASSETS={"sh000300":"沪深300","Au99.99":"上金所 Au99.99","CN10":"中国10年期国债利率","US10":"美国10年期国债利率","^GSPC":"标普500","^IXIC":"纳综指","SCHD":"美国红利 ETF · SCHD"}
RATES={"CN10","US10"}

def link(url,label):
    return f'<a href="{escape(url,quote=True)}" target="_blank" rel="noopener">{escape(label)}</a>'

def fmt(v,unit="%"):
    return f'<span class="{("up" if v>0 else "down" if v<0 else "")}">{v:+.2f}{unit}</span>'

def table(head,rows):
    labels="".join(f'<th scope="col">{h}</th>' if h=="12周走势" else f'<th scope="col"><button type="button">{h}</button></th>' for h in head)
    body="".join("<tr>"+"".join(f"<td>{cell}</td>" for cell in row)+"</tr>" for row in rows)
    return f'<div class="overflow"><table><thead><tr>{labels}</tr></thead><tbody>{body}</tbody></table></div>'

def correlation_heatmap(pairs):
    labels={"sh000300":"沪深300","Au99.99":"境内黄金","CN10":"中债利率","US10":"美债利率","^GSPC":"标普500","^IXIC":"纳综指","SCHD":"SCHD"}
    values={(a,b):r for a,b,r in pairs}
    values.update({(b,a):r for a,b,r in pairs})
    header="".join(f'<th scope="col">{labels[k]}</th>' for k in ASSETS)
    rows=[]
    for a in ASSETS:
        cells=[]
        for b in ASSETS:
            if a==b:
                cells.append('<td class="self">1.00</td>')
                continue
            r=values[a,b]
            end_color=(38,81,151) if r<0 else (170,56,44)
            rgb=[round(250+(c-250)*min(abs(r),1)) for c in end_color]
            color="#fff" if sum(v*w for v,w in zip(rgb,(.213,.715,.072)))<135 else "#192e4d"
            title=f"{ASSETS[a]} × {ASSETS[b]}　{r:+.3f}"
            cells.append(f'<td title="{title}" style="background:rgb({rgb[0]},{rgb[1]},{rgb[2]});color:{color}">{r:+.2f}</td>')
        rows.append(f'<tr><th scope="row">{labels[a]}</th>{"".join(cells)}</tr>')
    return f'<div class="overflow"><table class="heat" aria-label="7种资产最近60个配对日的相关系数"><thead><tr><th scope="col">观察标的</th>{header}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'

def build(limit, output_dir):
    q,starts,end=collect(limit)
    for k in GLOBAL:
        q[k]=market(k)
    def base_date(k,i):
        target=starts[i]
        if k not in GLOBAL or target in q[k]:
            return target
        return max(d for d in q[k] if target-timedelta(days=7)<=d<=target)
    def ret(k,i=0):
        v,b=q[k][end],q[k][base_date(k,i)]
        return (v-b)*100 if k in RATES else (v/b-1)*100
    secs=industries([end,*starts])
    sr={n:[100*(p[0]/b-1) for b in p[1:]] for n,p in secs.items()}
    names=sorted(sr,key=lambda n:-sr[n][0])
    indexes=sorted(BROAD,key=ret,reverse=True)
    best=indexes[0]
    first=starts[0]
    week=f"{first:%Y.%m.%d} — {end:%m.%d}"
    growth=ret("sz399006")-ret("sh000922")
    small=ret("sh000852")-ret("sh000300")
    lead=f"{BROAD[best]}以{ret(best):+.2f}%居宽基首位，近12周累计{ret(best,2):+.2f}%。"
    analysis=f"<p>创业板指与中证红利的周收益差为{growth:+.2f}个百分点，中证1000与沪深300的周收益差为{small:+.2f}个百分点。行业层面，{names[0]}、{names[1]}和{names[2]}位列前三。</p>"
    cash=""
    if end==date(2026,12,1):
        lead="A股普涨，成长股反弹最强。13个宽基全部收高，双创50一周涨10.71%，但近12周仍跌24.93%。"
        analysis=(
            "<p><strong>涨幅集中在11月27日。</strong>创业板指当天涨11.61%，超过整周8.34%的涨幅。到12月1日，指数回落2.88%，沪深成交额比前日少逾4,200亿元。尽管期末出现回吐，创业板指整周仍跑赢中证红利7.49个百分点，中证1000也跑赢沪深300达3.85个百分点。</p>"
            + '<div class="sources">'+link("https://www.cnfin.com/yw-lb/detail/20261127/4501205_1.html","新华财经 · 11月27日收盘")+"　"+link("https://m.cls.cn/detail/2549443","财联社 · 12月1日收盘")+'</div>'
            + "<p><strong>上涨面广，领涨力量集中在科技。</strong>31个申万行业有28个上涨，中位数为3.26%，通信和电子却分别涨了13.89%和10.53%。同周公布的11月高技术制造业PMI为50.9%，已连续22个月处于扩张区间；制造业整体PMI和新订单指数均为49.4%。从订单和生产端看，景气改善仍有行业差异。</p>"
            + '<div class="sources">'+link("https://www.stats.gov.cn/sj/sjjd/202611/t20261130_1965954.html","国家统计局 · 11月制造业景气解读")+'</div>'
        )
        cash=('<p><strong>月初资金价格回落。</strong>12月1日央行开展13,970亿元隔夜逆回购，对冲到期后单日净投放3,135亿元。DR007较前日下行4.6个基点至1.3801%。政策层面，11月27日国常会提出完善资本市场稳市机制。</p><div class="sources">'+link("https://www.cnfin.com/hb-lb/detail/20261201/4503032_1.html","新华财经 · 货币市场日报")+"　"+link("https://www.csrc.gov.cn/csrc/c100028/c7673432/content.shtml","证监会 · 国常会报道")+"</div>")
    global_up=sum(ret(k)>0 for k in GLOBAL)
    overseas=f"<p><strong>海外权益。</strong>四个亚欧代表指数中有{global_up}个上涨。纳综指与SCHD的周收益差为{ret('^IXIC')-ret('SCHD'):+.2f}个百分点，七巨头中有{sum(ret(k)>0 for k in MEGA)}只上涨。</p>" + '<div class="sources">'+link("https://finance.yahoo.com/markets/world-indices/","Yahoo Finance · 全球指数")+"</div>"
    rates_note=f"<p><strong>中美利差。</strong>美国10年期利率一周变动{ret('US10'):+.2f}个基点，中国同期限变动{ret('CN10'):+.2f}个基点，美中利差变动{ret('US10')-ret('CN10'):+.2f}个基点。人民币黄金同期{ret('Au99.99'):+.2f}%。</p>"
    def spark(k):
        dates=sorted(d for d in q[k] if starts[2]<=d<=end and (k not in BROAD or d in q["sh000300"]))
        vals=[q[k][d] for d in dates]
        low,high=min(vals),max(vals)
        points=" ".join(f"{2+112*i/max(1,len(vals)-1):.1f},{14 if high==low else 25-22*(v-low)/(high-low):.1f}" for i,v in enumerate(vals))
        name=BROAD.get(k) or ASSETS[k]
        return f'<svg class="spark" viewBox="0 0 116 28" role="img" aria-label="{name}近12周走势"><polyline points="{points}" fill="none" stroke="#365eaa" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    broad_table=table(["指数","12周走势","收盘点位","近1周","近4周","近12周"],[[f"<b>{BROAD[k]}</b><small class=code>{k[-6:]}</small>",spark(k),f"{q[k][end]:,.2f}",*[fmt(ret(k,i)) for i in range(3)]] for k in indexes])
    def price_table(mapping):
        return table(["观察标的","收盘","近1周","近4周","近12周"],[[mapping[k],f"{q[k][end]:,.2f}",*[fmt(ret(k,i)) for i in range(3)]] for k in sorted(mapping,key=ret,reverse=True)])
    breadth=sum(sr[n][0]>0 for n in names)
    subgroup=names[:5]+names[-5:]
    scale=max(abs(sr[n][0]) for n in subgroup) or 1
    bars="".join(f'<div class="barrow"><span>{names.index(n)+1:02}　{n}</span><div class="track"><i style="width:{95*abs(sr[n][0])/scale:.2f}%;background:var(--{"up" if sr[n][0]>0 else "down"})"></i></div>{fmt(sr[n][0])}</div>' for n in subgroup)
    smoves={k:daily_moves(q[k],end,k in RATES) for k in ASSETS}
    ranked=sorted([(a,b,rolling_correlations(smoves[a],smoves[b])[-1]) for a,b in combinations(ASSETS,2)],key=lambda row:-abs(row[2]))
    asset_rows=[]
    for k,name in ASSETS.items():
        digits=4 if k=="CN10" else 2
        unit="%" if k in RATES else {"Au99.99":" 元/克","SCHD":" 美元"}.get(k," 点")
        level=f"{q[k][end]:,.{digits}f}{unit}"
        pct=volatility_percentile(smoves[k])
        bar=f'<span class="vol"><i aria-hidden="true"><s style="width:{pct:.2f}%"></s></i><b>{pct:.0f}%</b></span>'
        asset_rows.append([f"<b>{name}</b>",spark(k),level,*[fmt(ret(k,i)," bp" if k in RATES else "%") for i in range(3)],bar])
    def relationship(a,b):
        z=sorted(smoves[a].keys() & smoves[b].keys())[-60:]
        up=[d for d in z if smoves[b][d]>0]
        rho=rolling_correlations(smoves[a],smoves[b])[-1]
        return f"{ASSETS[a]}与{ASSETS[b]}为 {rho:+.2f}。60个配对日中，利率上行{len(up)}天，其中指数上涨{sum(smoves[a][d]>0 for d in up)}天。"
    articles=[]
    for item in sorted(news(end),key=lambda n:-sum(importance(n[2],n[3]))):
        pub,day,title,summary,url=item
        scores=importance(title,summary)
        articles.append(f'<div class="story"><b>{sum(scores)}<small> / 5</small></b><div><h3>{link(url,title)}</h3><p>{escape(summary)}</p><small>{escape(pub)} · {escape(day)}　 范围 {scores[0]}　关联 {scores[1]}　增量 {scores[2]}　持续 {scores[3]}</small></div></div>')
    days=sorted(d for d in q["sh000300"] if first<=d<=end)
    curves=[]
    for k,color in [(best,"#bc4149"),("sh000300","#4078ce")]:
        vals=[(q[k][d]/q[k][first]-1)*100 for d in days]
        curves.append((BROAD[k],color,vals))
    lo=min(v for _,_,vs in curves for v in vs)-1
    hi=max(v for _,_,vs in curves for v in vs)+1
    y=lambda v: 142-(v-lo)*112/(hi-lo)
    chart=f'<svg viewBox="0 0 480 170" role="img" aria-label="周内累计涨跌幅，{BROAD[best]}与沪深300对比">'
    for v in [0,max(v for _,_,vs in curves for v in vs)]:
        chart+=f'<line x1="47" x2="465" y1="{y(v)}" y2="{y(v)}" stroke="#dadee7"/><text x="0" y="{y(v)+4}">{v:.1f}%</text>'
    for name,color,vs in curves:
        pts=" ".join(f"{47+418*i/(len(vs)-1):.1f},{y(v):.1f}" for i,v in enumerate(vs))
        chart+=f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="3.2"/>'
    chart+=f'<text x="46" y="165">{first:%m/%d}</text><text x="435" y="165">{end:%m/%d}</text></svg>'
    mapping={
        "DATE":end.isoformat(),"WEEK":week,"TOP":BROAD[best],"RETURN":f"{ret(best):+.2f}%","BREADTH":f"{breadth} / {len(sr)}",
        "HEADLINE":f"{BROAD[best]}领跑，{names[0]}居行业首位","CHART":chart,"LEAD":lead,"NOTES":analysis,"CASH":cash+rates_note,"OVERSEAS":overseas,
        "INDEX":broad_table,"BARS":bars,
        "SECTORS":table(["申万一级行业","近1周","近4周","近12周"],[[n,*[fmt(v) for v in sr[n]]] for n in names]),
        "SECTOR_NOTE":f"行业周收益中位数为 {median(v[0] for v in sr.values()):+.2f}%，{sum(v[0]>ret('sh000300') for v in sr.values())} 个行业跑赢沪深300。近12周累计上涨的行业有 {sum(v[2]>0 for v in sr.values())} 个。",
        "STYLE":price_table({"sz399006":"创业板指 · 成长","sh000922":"中证红利 · 价值","sh000852":"中证1000 · 小盘","sh000300":"沪深300 · 大盘"}),
        "ASSETS":table(["观察标的","12周走势","最新水平","近1周","近4周","近12周","20日波动分位"],asset_rows),
        "HEATMAP":correlation_heatmap(ranked),
        "GLOBAL":price_table(GLOBAL)+"".join(f"<small>{GLOBAL[k]}：近{w}周基日逢休市，采用{base_date(k,i):%m月%d日}收盘。</small>" for k in GLOBAL for i,w in enumerate([1,4,12]) if base_date(k,i)!=starts[i]),"STOCKS":price_table({k:f"{n} · {k}" for k,n in (MEGA|OTHERS).items()}),
        "CORR":table(["60日相关强度前六","相关系数"],[[f"{ASSETS[a]} × {ASSETS[b]}",f"{v:+.2f}"] for a,b,v in ranked[:6]]),
        "CORR_NOTE":relationship("sh000300","US10")+" "+relationship("^IXIC","US10"),"NEWS":"".join(articles),
        "BASES":"、".join(d.strftime("%m/%d") for d in starts)}
    page=(ROOT.parent/"assets"/"网页版模板.html").read_text(encoding="utf-8")
    for k,v in mapping.items():
        page=page.replace("{{"+k+"}}",v)
    output=output_dir/f"市场复盘_{end}.html"
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(page,encoding="utf-8")
    print(output)

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--as-of",type=date.fromisoformat)
    parser.add_argument("--output-dir",type=Path,default=Path.cwd()/"output",help="报告输出目录")
    args=parser.parse_args()
    yesterday=datetime.now(SH).date()-timedelta(days=1)
    build(min(args.as_of or yesterday,yesterday),args.output_dir)
