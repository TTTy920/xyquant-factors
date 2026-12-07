"""生成最新共同收盘日的市场复盘。依赖 reportlab 与 Windows 微软雅黑。"""
import argparse
from datetime import date, datetime, timedelta
from itertools import combinations
from pathlib import Path
from statistics import correlation, median, stdev

from 行情与快讯 import BROAD, MEGA, OTHERS, SH, collect, industries, news, importance

INK, BLUE, MUTED = "#172B4D", "#345CA8", "#56667A"
UP, DOWN = "#BC303D", "#087744"


def move_color(value):
    return UP if value > 0 else DOWN if value < 0 else MUTED

GRID, PALE = "#D8DFEC", "#EFF3FB"

def daily_moves(series, end, is_yield):
    days = sorted(day for day in series if day <= end)
    return {(a,b): (series[b]-series[a])*100 if is_yield else (series[b]/series[a]-1)*100
            for a,b in zip(days,days[1:])}


def volatility_percentile(moves):
    values = list(moves.values())[-272:]
    if len(values) < 272:
        raise ValueError("20日波动分位需272个日变化值，以生成当期及此前252个窗口。")
    rolling = [stdev(values[i:i+20]) for i in range(253)]
    current = rolling[-1]
    below = sum(v < current for v in rolling[:-1])
    ties = sum(v == current for v in rolling[:-1])
    return 100*(below+ties/2)/252


def rolling_correlations(a,b):
    # 仅配对两地起止交易日均相同的日变化，避免将假期累计涨跌与单日配对。
    intervals = sorted(a.keys() & b.keys())[-80:]
    if len(intervals)<80:
        raise ValueError("绘制60日相关的最近21个窗口需要80个配对日变化。")
    result=[]
    for offset in range(21):
        sample=intervals[offset:offset+60]
        result.append(correlation([a[k] for k in sample],[b[k] for k in sample]))
    return result


def report(quotes, starts, end, output_dir):
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas
    for name, filename in (("regular", "msyh.ttc"), ("bold", "msyhbd.ttc")):
        pdfmetrics.registerFont(TTFont(name, "C:/Windows/Fonts/" + filename))
    output_dir.mkdir(parents=True,exist_ok=True)
    output = output_dir / f"市场复盘_{end}.pdf"
    width, height = A4
    c = canvas.Canvas(str(output), pagesize=A4)
    c.setTitle(f"市场复盘 | {end}")
    def txt(x, y, s, size=10, color=INK, font="regular", right=False):
        c.setFillColor(HexColor(color))
        c.setFont(font, size)
        (c.drawRightString if right else c.drawString)(x, height-y, s)
    def box(x,y,w,h,color):
        c.setFillColor(HexColor(color))
        c.rect(x,height-y-h,w,h,fill=1,stroke=0)
    def line(points, color=GRID, weight=0.6):
        c.setStrokeColor(HexColor(color))
        c.setLineWidth(weight)
        p = c.beginPath()
        p.moveTo(points[0][0], height-points[0][1])
        for x,y in points[1:]:
            p.lineTo(x,height-y)
        c.drawPath(p)
    def rule(x,y,w):
        line([(x,y),(x+w,y)])
    def delta(k, horizon=0):
        a,b=quotes[k][starts[horizon]],quotes[k][end]
        return (b-a)*100 if k in ("CN10","US10") else (b/a-1)*100

    def path(series,x,y,w,h,color=BLUE):
        days=sorted(d for d in series if starts[2]<=d<=end)
        low,high=min(series[d] for d in days),max(series[d] for d in days)
        def point(d):
            px=x+w*(d-starts[2]).days/(end-starts[2]).days
            py=y+h-h*(series[d]-low)/(high-low or 1)
            return px,py
        line([point(d) for d in days],color,1.35)
        return point

    def compare(a,b):
        v=delta(a)-delta(b)
        return ("领先" if v>=0 else "落后")+f" {abs(v):.2f} 个百分点"

    sector_prices=industries([end,*starts])
    sector_returns={name:[100*(prices[0]/base-1) for base in prices[1:]] for name,prices in sector_prices.items()}
    sectors=sorted(sector_returns,key=lambda n:-sector_returns[n][0])
    indexes=sorted(BROAD,key=delta,reverse=True)
    top,last=indexes[0],indexes[-1]
    best,worst=sectors[0],sectors[-1]
    week=lambda name: sector_returns[name][0]
    ascending=sum(week(n)>0 for n in sectors)
    index_up=sum(delta(k)>0 for k in indexes)
    def header(title,section,sub):
        box(0,0,width,99,INK)
        txt(25,22,section,9,"#BACDF5","bold")
        txt(570,22,end.strftime("%Y  /  %m  /  %d"),10,"#F1F3FA","bold",True)
        txt(24,61,title,23,"#FFFFFF","bold")
        txt(25,84,sub,10,"#D3DEF5")
    def paragraph(x,y,content,limit=540):
        current=""
        for ch in content:
            if current and pdfmetrics.stringWidth(current+ch,"regular",10)>limit:
                txt(x,y,current,10)
                y+=16
                current=""
            current+=ch
        txt(x,y,current,10)

    header("A股宽基与市场综述","市场复盘     /     CHINA EQUITIES",
           f"{starts[0]:%m月%d日}至{end:%m月%d日}，13个观察指数中有{index_up}个上涨，{BROAD[top]}近一周排名第一。")
    txt(25,132,"宽基指数表现",16,INK,"bold")
    txt(570,130,"按近1周涨跌幅排序",9,MUTED,right=True)
    box(25,145,545,22,PALE)
    txt(32,160,"指数",9,MUTED)
    txt(146,160,"12周走势",9,MUTED)
    for x,t in zip((307,390,474,563),("收盘点位","近1周","近4周","近12周")):
        txt(x,160,t,9,MUTED,right=True)
    for i,k in enumerate(indexes):
        y=188+i*25
        txt(32,y,BROAD[k],10,INK,"bold")
        txt(94,y,k[-6:],7.5,MUTED)
        path(quotes[k],146,y-9,60,12)
        txt(307,y,f"{quotes[k][end]:,.2f}",10,INK,right=True)
        for j,x in enumerate((390,474,563)):
            v=delta(k,j)
            txt(x,y,f"{v:+.2f}%",10,move_color(v),"bold",True)
        rule(25,y+8,545)
    txt(25,531,"市场整体表现特征",17,INK,"bold")
    comments=[
        ("规模与风格",f"中证1000较沪深300{compare('sh000852','sh000300')}，创业板指较中证红利{compare('sz399006','sh000922')}。本周居首的{BROAD[top]}收于{quotes[top][end]:,.2f}点，周涨跌幅{delta(top):+.2f}%，拉长至12周累计{delta(top,2):+.2f}%。"),
        ("行业分化",f"申万31个行业中有{ascending}个上涨。{best}以{week(best):+.2f}%位居首位，{sectors[1]}和{sectors[2]}分别为{week(sectors[1]):+.2f}%和{week(sectors[2]):+.2f}%；{worst}为{week(worst):+.2f}%，首尾相差{week(best)-week(worst):.2f}个百分点。"),
        ("海外与利率",f"纳综指收于{quotes['^IXIC'][end]:,.2f}点，周涨跌幅{delta('^IXIC'):+.2f}%，较标普500{compare('^IXIC','^GSPC')}。中、美10年期国债收益率分别收于{quotes['CN10'][end]:.4f}%和{quotes['US10'][end]:.2f}%，一周分别变动{delta('CN10'):+.2f}和{delta('US10'):+.2f}个基点。")]
    for i,(label,body) in enumerate(comments):
        y=559+i*72
        txt(25,y,label,11,BLUE,"bold")
        paragraph(25,y+19,body)
    txt(25,789,"双创50指中证科创创业50；科创综指覆盖科创板，科创50跟踪其中的代表性样本。走势小图纵轴各自缩放。",8,MUTED)
    txt(25,807,"数据来源   腾讯财经、中证指数、北证50新浪日线。区间均以相同起止日的收盘点位计算。",8,MUTED)
    txt(570,818,"1 / 4",8,BLUE,"bold",True)
    c.showPage()
    header("申万一级行业表现","市场复盘     /     INDUSTRIES",
           f"{best}居首（{week(best):+.2f}%），{worst}居末（{week(worst):+.2f}%），周度首尾相差{week(best)-week(worst):.2f}个百分点。")
    txt(25,131,"周度排名前五与后五",15,INK,"bold")
    scale=58/max(abs(week(n)) for n in sectors) if any(week(n) for n in sectors) else 0
    for x,group,label in ((25,sectors[:5],"前五名"),(302,sectors[-5:],"后五名")):
        box(x,144,267,132,PALE)
        txt(x+10,161,label,9,BLUE,"bold")
        line([(x+131,169),(x+131,267)],GRID)
        for j,n in enumerate(group):
            y=181+20*j
            v=week(n)
            txt(x+10,y,n,9)
            box(x+131+min(v,0)*scale,y-7,abs(v)*scale,6,move_color(v))
            txt(x+253,y,f"{v:+.2f}%",9,move_color(v),"bold",True)
    txt(25,308,"31个行业全表",15,INK,"bold")
    txt(570,308,"单位为 %，按近1周排序",8,MUTED,right=True)
    for col,group in enumerate((sectors[:16],sectors[16:])):
        x=25+col*277
        box(x,322,267,20,PALE)
        txt(x+5,336,"排名   行业",8.5,MUTED)
        for dx,t in zip((147,204,261),("近1周","近4周","近12周")):
            txt(x+dx,336,t,8,MUTED,right=True)
        for j,n in enumerate(group):
            y=360+j*22
            txt(x+6,y,str(col*16+j+1),8,MUTED)
            txt(x+29,y,n,9,INK,"bold")
            for dx,v in zip((147,204,261),sector_returns[n]):
                txt(x+dx,y,f"{v:+.2f}",9,move_color(v),right=True)
            rule(x,y+7,267)
    txt(25,730,"行业分布",11,BLUE,"bold")
    paragraph(25,752,f"31个行业的周度涨跌幅中位数为{median(map(week,sectors)):+.2f}%，其中{sum(week(n)>delta('sh000300') for n in sectors)}个行业跑赢沪深300（{delta('sh000300'):+.2f}%）。从12周看，仅{sum(sector_returns[n][2]>0 for n in sectors)}个行业累计上涨；本周排名第一的{best}同期为{sector_returns[best][2]:+.2f}%。")
    txt(25,805,"数据来源   申万宏源研究，申万一级行业价格指数。排名按未四舍五入的周度涨跌幅计算。",8,MUTED)
    txt(570,818,"2 / 4",8,BLUE,"bold",True)
    c.showPage()
    box(0,0,width,106,INK)
    txt(25,22,"市场复盘     /     CROSS-ASSET REVIEW",9,"#BACDF5","bold")
    txt(570,22,end.strftime("%Y  /  %m  /  %d"),10,"#F1F3FA","bold",True)
    us_direction="下行" if delta("US10")<0 else "上行" if delta("US10")>0 else "持平"
    leading="美股红利跑赢纳指" if delta("SCHD")>delta("^IXIC") else "纳指跑赢美股红利"
    txt(24,59,f"美债利率{us_direction}，{leading}",25,"#FFFFFF","bold")
    cn_desc="近乎持平" if abs(delta("CN10"))<1 else ("上行" if delta("CN10")>0 else "下行")
    txt(25,82,f"近一周，美国10年期国债收益率{us_direction} {abs(delta('US10')):.1f} bp，中国同期限收益率{cn_desc}（{delta('CN10'):+.2f} bp）。",10,"#F1F3FA")
    txt(25,97,f"境内黄金 {delta('Au99.99'):+.2f}%，沪深300 {delta('sh000300'):+.2f}%。",9,"#D3DEF5")

    txt(25,134,"大类资产",17,INK,"bold")
    txt(570,132,"红涨绿跌   /   利率变化以 bp 计",8,MUTED,right=True)
    box(25,145,545,20,PALE)
    txt(32,159,"观察标的",8.5,MUTED)
    txt(148,159,"12周走势",8.5,MUTED)
    for x,label in zip((281,347,412,476,562),("最新水平","近1周","近4周","近12周","20日波动分位")):
        txt(x,159,label,8.5,MUTED,right=True)
    rows=[("sh000300","沪深300","点"),("Au99.99","上金所 Au99.99","元/克"),
          ("CN10","中国10年期国债收益率","%"),("US10","美国10年期国债收益率","%"),
          ("^GSPC","标普500指数","点"),("^IXIC","纳斯达克综合指数","点"),("SCHD","美国红利ETF · SCHD","美元")]
    moves = {k:daily_moves(quotes[k],end,unit=="%") for k,_,unit in rows}
    for i,(k,name,unit) in enumerate(rows):
        y=183+i*22
        txt(32,y,name,9.5,INK,"bold")
        path(quotes[k],145,y-10,43,12)
        bond=unit=="%"
        decimals=4 if k=="CN10" else 2
        txt(281,y,f"{quotes[k][end]:,.{decimals}f}{unit}",8.6,INK,right=True)
        for j,x in enumerate((347,412,476)):
            v=delta(k,j)
            txt(x,y,f"{v:+.2f}"+(" bp" if bond else "%"),9.5,move_color(v),"bold",True)
        pct=volatility_percentile(moves[k])
        box(489,y-6,37,4,GRID)
        box(489,y-6,37*pct/100,4,BLUE)
        txt(562,y,f"{pct:.0f}%",9.5,INK,"bold",True)
        rule(25,y+7,545)
    txt(25,336,"波动分位：近20个交易日日变化的标准差，与此前252个滚动窗口相比。分位越高，近期波动越大。",8,MUTED)

    txt(25,370,"A股风格轮动",16,INK,"bold")
    txt(302,370,"美股个股",16,INK,"bold")
    txt(570,370,"收盘价（美元） / 近1周涨跌幅",8,MUTED,right=True)
    for i,(a,b,title,first,second) in enumerate([
        ("sz399006","sh000922","成长 / 价值","创业板指","中证红利"),
        ("sh000852","sh000300","小盘 / 大盘","中证1000","沪深300")]):
        y=385+i*99
        box(25,y,258,93,"#F3F5FA")
        txt(34,y+17,title,10.5,INK,"bold")
        txt(274,y+17,first+" / "+second,8,MUTED,right=True)
        series={d:quotes[a][d]/quotes[b][d] for d in quotes[a].keys() & quotes[b].keys()}
        norm={d:100*v/series[starts[2]] for d,v in series.items()}
        path(norm,91,y+29,128,29)
        txt(35,y+44,"起点 100",8,MUTED)
        txt(274,y+44,f"{norm[end]:.1f}",10,BLUE,"bold",True)
        txt(34,y+80,f"近1周，{first}{compare(a,b)}。",9,INK)
    txt(25,599,f"{starts[2]:%m/%d} 至 {end:%m/%d}，两指数比值上升表示分子跑赢。",7.8,MUTED)
    keys=sorted(MEGA,key=delta,reverse=True)
    max_abs=max(abs(delta(k)) for k in [*MEGA,*OTHERS]) or 1
    for i,k in enumerate([*keys,*OTHERS]):
        y=408+i*20+(6 if i>=7 else 0)
        if i==0: txt(303,y-16,"七巨头",8,MUTED)
        if i==7: rule(302,y-15,268)
        name=(MEGA|OTHERS)[k]
        txt(303,y,name,9,INK,"bold")
        txt(365,y,k.replace("BRK-B","BRK.B"),7.5,MUTED)
        txt(434,y,f"{quotes[k][end]:,.2f}",8,INK,right=True)
        v=delta(k)
        bar=35*abs(v)/max_abs
        box(475 if v>0 else 475-bar,y-6,bar,5,move_color(v))
        line([(475,y-10),(475,y+2)],GRID)
        txt(567,y,f"{v:+.2f}%",9.2,move_color(v),"bold",True)
    count=sum(delta(k)>0 for k in MEGA)
    txt(302,599,f"七巨头中 {count} 只上涨，{MEGA[keys[-1]]}表现最弱。",8.5,INK,"bold")
    names = {"sh000300":"沪深300","Au99.99":"境内黄金","CN10":"中债利率","US10":"美债利率",
             "^GSPC":"标普500","^IXIC":"纳综指","SCHD":"SCHD"}
    ranked = [(a,b,rolling_correlations(moves[a],moves[b])) for a,b in combinations(moves,2)]
    ranked.sort(key=lambda row: -abs(row[2][-1]))
    txt(25,628,"资产联动强度前六",15,INK,"bold")
    txt(570,627,f"{len(ranked)}组按60日相关系数绝对值排名  /  小图为最近21期",8,MUTED,right=True)
    for i,(a,b,history) in enumerate(ranked[:6]):
        x,y=25+(i%3)*184,639+(i//3)*43
        box(x,y,177,39,PALE)
        txt(x+7,y+14,f"{i+1}   {names[a]} × {names[b]}",9,INK,"bold")
        txt(x+7,y+32,f"{history[-1]:+.2f}",12,BLUE,"bold")
        rule(x+70,y+27,97)
        line([(x+70+j*4.85,y+27-8*v) for j,v in enumerate(history)],BLUE,1.4)
    rank,focus=next((i,row[2]) for i,row in enumerate(ranked,1) if {row[0],row[1]}=={"sh000300","US10"})
    txt(25,743,f"沪深300与美国10年期利率的相关系数为 {focus[-1]:+.2f}，20个配对观察日前为 {focus[0]:+.2f}，本期强度排第 {rank}。",9.5,INK,"bold")
    txt(25,761,"股票与黄金取本币日涨跌幅，国债取10年期收益率日变动。按各市场当地日期配对，起止日期相同；中美收盘有时差。",8,MUTED)
    rule(25,776,545)
    txt(25,792,"行情来源   腾讯财经（A股）、上海黄金交易所（现货）、东方财富（中美利率）、Yahoo Finance（美股）。",8,MUTED)
    txt(25,808,"近1、4、12周共同基日分别为 "+"、".join(f"{d:%m/%d}" for d in starts)+"。价格变动不含分红及汇兑。",8,MUTED)
    txt(570,818,"3 / 4",8,BLUE,"bold",True)
    c.showPage()

    articles=[(importance(item[2],item[3]),item) for item in news(end)]
    articles.sort(key=lambda article: -sum(article[0]))
    box(0,0,width,101,INK)
    txt(25,23,"市场复盘     /     MARKET BRIEFING",9,"#BACDF5","bold")
    txt(570,23,end.strftime("%Y  /  %m  /  %d"),10,"#F1F3FA","bold",True)
    txt(24,65,"市场要闻",25,"#FFFFFF","bold")
    txt(25,85,f"本期 {len(articles)} 条，按市场重要性排序   /   满分 5 分，点击条目阅读原文",9,"#D3DEF5")
    txt(25,120,"影响范围 0–2 分",9,INK,"bold")
    txt(130,120,"个股 0 分，单一市场 1 分，跨资产或主要宏观事件 2 分。",9,MUTED)
    txt(25,136,"另三项各 1 分",9,INK,"bold")
    txt(130,136,"直接关联跟踪标的；有政策、预期差或评级等新信息；影响可能延续。",9,MUTED)
    rule(25,146,545)
    def wrapped(content,limit,size,font):
        lines=[]
        current=""
        for char in content:
            if current and pdfmetrics.stringWidth(current+char,font,size)>limit:
                lines.append(current)
                current=""
            current+=char
        if current:
            lines.append(current)
        return lines

    for i,(scores,(pub,day,title,summary,url)) in enumerate(articles):
        y=155+i*70
        txt(25,y+15,f"{sum(scores)} / 5",14,BLUE,"bold")
        txt(25,y+32,pub,8.5,MUTED)
        txt(25,y+45,day,8.5,MUTED)
        title_lines=wrapped(title,465,11.5,"bold")
        for j,part in enumerate(title_lines):
            txt(96,y+11+j*15,part,11.5,INK,"bold")
        for j,part in enumerate(wrapped(summary,465,9.4,"regular")):
            txt(96,y+13+len(title_lines)*15+j*13,part,9.4,MUTED)
        detail="     ".join(f"{label} {value}" for label,value in zip(("范围","关联","增量","持续"),scores))
        txt(96,y+55,detail,8.3,BLUE)
        c.linkURL(url,(25,height-y-61,570,height-y+2),relative=0,thickness=0)
        rule(25,y+63,545)
    if not articles:
        txt(25,170,"本期未取得窗口内可核验的相关快讯。",10,MUTED)
    txt(25,798,"分数依据标题和摘要按规则估计，用于安排阅读顺序。日期均为北京时间，含美股收盘后次日08:00前的报道。",8,MUTED)
    txt(570,818,"4 / 4",8,BLUE,"bold",True)
    c.showPage()
    c.save()
    print(output)


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--as-of",type=date.fromisoformat,help="截至日期 YYYY-MM-DD（行情窗口内）")
    parser.add_argument("--output-dir",type=Path,default=Path.cwd()/"output",help="报告输出目录")
    args=parser.parse_args()
    yesterday=datetime.now(SH).date()-timedelta(days=1)
    report(*collect(min(args.as_of or yesterday,yesterday)),output_dir=args.output_dir)

