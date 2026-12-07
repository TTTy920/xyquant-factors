"""公开日线与媒体要闻。日期采用各市场交易日，新闻时间采用北京时间。"""
import html
import json
import re
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import quote
from urllib.request import Request, urlopen

SH = timezone(timedelta(hours=8))
CN = ["sh000300", "sz399006", "sh000922", "sh000852"]
BROAD = {
    "sh000001":"上证指数","sz399001":"深证成指","sh000016":"上证50","sh000300":"沪深300",
    "sh000905":"中证500","sh000906":"中证800","sh000852":"中证1000","932000":"中证2000",
    "sz399006":"创业板指","sh000680":"科创综指","931643":"双创50","sh000688":"科创50","bj899050":"北证50",
}
MEGA = {"NVDA":"英伟达", "MSFT":"微软", "AAPL":"苹果", "GOOGL":"Alphabet", "AMZN":"亚马逊", "META":"Meta", "TSLA":"特斯拉"}
OTHERS = {"BRK-B":"伯克希尔 B", "KO":"可口可乐"}
US = ["^IXIC", "^GSPC", "SCHD", *MEGA, *OTHERS]


def read(url, data=None):
    req = Request(url, data=data, headers={"User-Agent":"Mozilla/5.0"})
    with urlopen(req, timeout=25) as response:
        return response.read().decode("utf-8")


def market(symbol):
    if symbol == "bj899050":
        rows=json.loads(read("https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData?symbol=bj899050&scale=240&ma=no&datalen=480"))
        return {date.fromisoformat(r["day"]):float(r["close"]) for r in rows}
    if symbol in ("932000","931643"):
        today=datetime.now(SH).date()
        start=today-timedelta(days=650)
        url=f"https://www.csindex.com.cn/csindex-home/perf/index-perf?indexCode={symbol}&startDate={start:%Y%m%d}&endDate={today:%Y%m%d}"
        rows=json.loads(read(url))["data"]
        return {datetime.strptime(r["tradeDate"],"%Y%m%d").date():float(r["close"]) for r in rows if r["indexCode"]==symbol and r["close"]}
    if symbol in CN or symbol in BROAD:
        url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},day,,,480,"
        rows = json.loads(read(url))["data"][symbol]["day"]
    elif symbol == "Au99.99":
        rows = json.loads(read("https://www.sge.com.cn/graph/Dailyhq", b"instid=Au99.99"))["time"]
    else:
        history = "2y" if symbol in ("^GSPC","^IXIC","SCHD") else "6mo"
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol)}?range={history}&interval=1d"
        chart = json.loads(read(url))["chart"]["result"][0]
        if chart["meta"]["symbol"] != symbol:
            raise ValueError(f"{symbol} 返回标的有误")
        return {datetime.fromtimestamp(stamp, timezone.utc).date(): float(price)
                for stamp,price in zip(chart["timestamp"],chart["indicators"]["quote"][0]["close"])
                if price is not None and price > 0}
    return {date.fromisoformat(row[0][:10]):float(row[2]) for row in rows if row[2] and float(row[2])>0}


def yields():
    url = ("https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPTA_WEB_TREASURYYIELD"
           "&columns=ALL&sortColumns=SOLAR_DATE&sortTypes=-1&pageSize=500&pageNumber=1&source=WEB&client=WEB")
    rows = json.loads(read(url))["result"]["data"]
    return {symbol:{date.fromisoformat(r["SOLAR_DATE"][:10]):float(r[field]) for r in rows if r[field] is not None}
            for symbol,field in [("CN10","EMM00166466"),("US10","EMG00001310")]}


def collect(limit):
    symbols = list(dict.fromkeys([*CN,*BROAD,*US,"Au99.99"]))
    with ThreadPoolExecutor(max_workers=5) as pool:
        bond_job = pool.submit(yields)
        quotes = dict(zip(symbols,pool.map(market,symbols)))
        quotes.update(bond_job.result())
    common = sorted(set.intersection(*(set(v) for v in quotes.values())))
    def on_or_before(target):
        valid = [d for d in common if target-timedelta(days=10)<=d<=target]
        if not valid:
            raise ValueError(f"{target} 附近缺少共同交易日，请检查历史窗口与数据源。")
        return valid[-1]
    end = on_or_before(limit)
    return quotes, [on_or_before(end-timedelta(weeks=w)) for w in (1,4,12)], end


def industries(dates):
    base="https://www.swsresearch.com/institute-sw/api/index_analysis/index_analysis_report/"
    def sw_json(path):
        url=base+path
        if os.name!="nt":
            return json.loads(read(url))
        command="$r=Invoke-WebRequest -UseBasicParsing -ErrorAction Stop -TimeoutSec 40 -Uri $env:SW_MARKET_URL; $r.RawContentStream.CopyTo([Console]::OpenStandardOutput())"
        raw=subprocess.check_output(["powershell.exe","-NoProfile","-Command",command],env={**os.environ,"SW_MARKET_URL":url},timeout=50)
        return json.loads(raw.decode("utf-8-sig"))
    def snapshot(day):
        data=sw_json("?page=1&page_size=50&index_type="+quote("一级行业")+f"&start_date={day}&end_date={day}&type=DAY&swindexcode=all")["data"]
        records={r["swindexcode"]:(r["swindexname"],float(r["closeindex"])) for r in data["results"]
                 if r["bargaindate"][:10]==day.isoformat() and float(r["closeindex"])>0}
        if len(records)!=31 or len(records)!=data["count"]:
            raise ValueError(f"{day}申万一级行业数据不完整")
        return records
    with ThreadPoolExecutor(max_workers=4) as pool:
        snapshots=list(pool.map(snapshot,dates))
    return {name:[s[code][1] for s in snapshots] for code,(name,_) in snapshots[0].items()}


def live_news(source, cutoff):
    if source == "华尔街见闻":
        url = f"https://api-one-wscn.awtmt.com/apiv1/content/lives?channel=global-channel&limit=100&cursor={cutoff}"
        items = json.loads(read(url))["data"]["items"]
        return [(i["display_time"],i["title"] or i["content_text"].split("。")[0],i["uri"]) for i in items]
    if source == "财联社":
        page = read("https://www.cls.cn/")
        obj = json.loads(re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)[1])
        items = obj["props"]["pageProps"]["hotArticleData"]
        return [(i["ctime"],i["title"],f"https://www.cls.cn/detail/{i['id']}") for i in items]
    page = read("https://www.jiemian.com/lists/177.html")
    items = re.findall(r'data-time="(\d+)"[^<]*>.*?<h4><a href="([^"]+)"[^>]*>(.*?)</a></h4>',page,re.S)
    return [(int(stamp),html.unescape(re.sub("<[^>]+>","",title)),url) for stamp,url,title in items]


def importance(title, summary=""):
    """按标题和摘要可识别的信息评分，用于本报告的阅读排序。"""
    text = (title + " " + summary).upper()
    def mentions(words):
        return any(word in text for word in words)

    macro = mentions(("PMI","PCE","CPI","非农","GDP","MLF","利率决议","降准","政策利率","美联储加息","美联储降息"))
    rates = mentions(("国债","美债","债市","逆回购","利率","央行"))
    equity = mentions(("美股","A股","沪深","纳指","纳斯达克","标普500","股票","板块","黄金股","中证红利","创业板","SCHD","七巨头"))
    gold = mentions(("金价","现货黄金","黄金期货","贵金属"))
    other_market = mentions(("人民币","美元指数","原油","期铜","外汇","WTI"))
    companies = mentions(("英伟达","伯克希尔","可口可乐","苹果公司","亚马逊","特斯拉","微软","ALPHABET","META"))
    markets = sum((rates,equity,gold,other_market))
    breadth = 2 if macro or markets >= 2 else int(markets == 1)
    direct = int(macro or rates or equity or gold or companies)
    new_info = int(mentions(("高于预期","低于预期","超预期","不及预期","进入负面观察","列入负面观察",
                             "下调评级","上调评级","缩量续作","加量续作","招标完成","正式生效","首次宣布")))
    lasting = int(macro or mentions(("负面观察","评级展望","下调评级","上调评级","正式生效","实施细则")))
    return breadth,direct,new_info,lasting


def news(end):
    if end == date(2026,12,1):
        return [
            ("界面新闻","11/30","制造业PMI回升至49.4%","11月制造业PMI较上月上升0.1个百分点，高技术制造业和装备制造业分别为50.9%和50.3%。","https://www.jiemian.com/article/15391575.html"),
            ("财联社","12/01","月初资金面宽裕，长债收益率回落","12月首个交易日，10年期国债活跃券收益率接近1.55%，债券市场延续前一交易日的涨势。","https://m.cls.cn/detail/2549671"),
            ("财联社","12/01","科创50回调，地产板块逆势走强","12月1日科创50单日跌逾3.5%，超过3,900只股票收跌，沪深两市成交额较前日减少逾4,000亿元。","https://www.cls.cn/detail/2549598"),
            ("财联社","12/02","美股三大指数收涨，芯片板块领跑","12月1日美股收盘，纳综指涨1.31%，标普500涨0.81%，道指涨0.22%。费城半导体指数涨逾4%。","https://m.cls.cn/detail/2550153"),
            ("财联社","12/02","亚马逊披露模型与芯片进展","亚马逊发布开放权重模型Ergo及新一代芯片。英伟达同日披露多项产品和合作进展。","https://www.cls.cn/detail/2550170"),
            ("华尔街见闻","12/02","美元走强，英镑触及19个月低位","报道关注美联储加息预期及AI板块情绪变化。","https://wallstreetcn.com/livenews/3208949"),
            ("华尔街见闻","12/02","伯克希尔盘后回落","伯克希尔哈撒韦盘后跌2.1%。行情表中的个股数据采用常规交易时段收盘价。","https://wallstreetcn.com/livenews/3208974"),
            ("华尔街见闻","12/02","迈威尔盘后跌幅扩大","迈威尔科技在常规交易时段走强，盘后跌幅一度扩大至6.8%。","https://wallstreetcn.com/livenews/3208962"),
        ]
    # 本期经核读的摘要按报告日期保存；以后出刊自动选择报告收盘附近的带时间戳快讯。
    if end == date(2026,11,25):
        return [
            ("界面新闻","11/24","央行缩量续作一年期MLF","央行公告次日开展8,000亿元一年期MLF，较当月到期量少2,000亿元；同时安排5,000亿元7天期逆回购。","https://www.jiemian.com/article/15369513.html"),
            ("界面新闻","11/24","五年期国债招标完成","财政部发行1,206.8亿元五年期记账式附息国债，票面利率1.29%，11月25日起息。","https://www.jiemian.com/article/15369074.html"),
            ("财联社","11/25","国内长端国债调整幅度更大","30年期国债期货主力合约收跌0.38%，10年期主力收跌0.08%。截至16:30，30年期活跃券收益率上行1.4个基点。","https://www.cls.cn/detail/2544196"),
            ("华尔街见闻","11/25","美国核心通胀高于预期","美国10月核心PCE物价指数同比上涨3.3%，高于前值3.1%和市场预期3.2%；环比上涨0.3%。","https://wallstreetcn.com/articles/3786699"),
            ("财联社","11/26","英伟达信用评级进入负面观察","标普全球评级将英伟达列入负面观察，未来90天内可能下调其AA评级。","https://m.cls.cn/detail/2544737"),
            ("华尔街见闻","11/26","离岸人民币小幅走弱","11月25日纽约尾盘，离岸人民币兑美元报6.6686，较前一日尾盘下跌38点。","https://wallstreetcn.com/livenews/3205948"),
            ("财联社","11/25","金价回落，港股黄金股盘中分化","国际金价在周初反弹后重新跌破每盎司3,600美元。香港早盘，中国黄金国际一度跌逾4%，其后转涨。","https://www.cls.cn/detail/2543773"),
            ("华尔街见闻","11/26","美国原油期货收高","11月25日，WTI次年1月交割合约收于83.68美元/桶，当日上涨1.63美元，涨幅1.99%。","https://wallstreetcn.com/livenews/3205912"),
            ("华尔街见闻","11/26","伦敦期铜收跌","11月25日，伦敦金属交易所期铜下跌176美元，收于每吨11,650美元。","https://wallstreetcn.com/livenews/3205882"),
        ]
    cutoff = min(int(datetime.combine(end+timedelta(days=1),time(8),tzinfo=SH).timestamp()),int(datetime.now().timestamp()))
    keywords = ("国债","利率","央行","美联储","通胀","黄金","纳指","英伟达","美股","逆回购","就业","PCE","MLF")
    selected = []
    seen = set()
    for source in ("界面新闻","华尔街见闻","财联社"):
        try:
            recent = [(s,t,u) for s,t,u in live_news(source,cutoff)
                      if cutoff-6*86400<=s<=cutoff and any(k in t for k in keywords) and 5<=len(t)<=60]
            ordered=sorted(recent,key=lambda row:(sum(importance(row[1])),row[0]),reverse=True)
            count=0
            for stamp,title,url in ordered:
                if title in seen or url in seen:
                    continue
                seen.update((title,url))
                selected.append((source,datetime.fromtimestamp(stamp,SH).strftime("%m/%d"),title,"",url))
                count+=1
                if count==3:
                    break
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            print(f"{source} 快讯暂缺：{exc}")
    return selected

