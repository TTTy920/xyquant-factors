"""公开日线与媒体要闻。日期采用各市场交易日，新闻时间采用北京时间。"""

import html
import json
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote
from urllib.request import Request, urlopen

SH = timezone(timedelta(hours=8))
CN = ["sz399370", "sz399371", "sh000300", "sz399006", "sh000922", "sh000852"]
BROAD = {
    "sh000001": "上证指数",
    "sz399001": "深证成指",
    "sh000016": "上证50",
    "sh000300": "沪深300",
    "sh000905": "中证500",
    "sh000906": "中证800",
    "sh000852": "中证1000",
    "932000": "中证2000",
    "sz399006": "创业板指",
    "sh000680": "科创综指",
    "931643": "双创50",
    "sh000688": "科创50",
    "bj899050": "北证50",
}
MEGA = {
    "NVDA": "英伟达",
    "MSFT": "微软",
    "AAPL": "苹果",
    "GOOGL": "Alphabet",
    "AMZN": "亚马逊",
    "META": "Meta",
    "TSLA": "特斯拉",
}
OTHERS = {"BRK-B": "伯克希尔 B", "KO": "可口可乐"}
US = ["^IXIC", "^GSPC", "SCHD", *MEGA, *OTHERS]


def read(url, data=None):
    req = Request(
        url,
        data=data,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
            if "jiemian.com/" in url
            else "Mozilla/5.0"
        },
    )
    with urlopen(req, timeout=25) as response:
        return response.read().decode("utf-8")


def market(symbol):
    if symbol == "bj899050":
        rows = json.loads(
            read(
                "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData?symbol=bj899050&scale=240&ma=no&datalen=480"
            )
        )
        return {date.fromisoformat(r["day"]): float(r["close"]) for r in rows}
    if symbol in ("932000", "931643"):
        today = datetime.now(SH).date()
        start = today - timedelta(days=650)
        url = f"https://www.csindex.com.cn/csindex-home/perf/index-perf?indexCode={symbol}&startDate={start:%Y%m%d}&endDate={today:%Y%m%d}"
        rows = json.loads(read(url))["data"]
        return {
            datetime.strptime(r["tradeDate"], "%Y%m%d").date(): float(r["close"])
            for r in rows
            if r["indexCode"] == symbol and r["close"]
        }
    if symbol in CN or symbol in BROAD or symbol in ("hkHSI", "hkHSTECH"):
        url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},day,,,480,"
        quote_data = json.loads(read(url))["data"][symbol]
        if symbol in ("sz399370", "sz399371"):
            expected = "国证成长" if symbol == "sz399370" else "国证价值"
            if quote_data["qt"][symbol][1] != expected:
                raise ValueError("style identity")
        rows = quote_data["day"]
    elif symbol == "Au99.99":
        rows = json.loads(read("https://www.sge.com.cn/graph/Dailyhq", b"instid=Au99.99"))["time"]
    else:
        history = "2y" if symbol in ("^GSPC", "^IXIC", "SCHD") else "6mo"
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol)}?range={history}&interval=1d"
        chart = json.loads(read(url))["chart"]["result"][0]
        if chart["meta"]["symbol"] != symbol:
            raise ValueError(f"{symbol} 返回标的有误")
        prices = {
            datetime.fromtimestamp(stamp, timezone.utc).date(): float(price)
            for stamp, price in zip(chart["timestamp"], chart["indicators"]["quote"][0]["close"])
            if price is not None and price > 0
        }
        meta = chart["meta"]
        stamp = meta.get("regularMarketTime")
        if stamp and meta.get("regularMarketPrice"):
            latest = datetime.fromtimestamp(stamp, timezone.utc).date()
            prices.setdefault(latest, float(meta["regularMarketPrice"]))
        return prices
    return {
        date.fromisoformat(row[0][:10]): float(row[2]) for row in rows if row[2] and float(row[2]) > 0
    }


def yields():
    url = (
        "https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPTA_WEB_TREASURYYIELD"
        "&columns=ALL&sortColumns=SOLAR_DATE&sortTypes=-1&pageSize=500&pageNumber=1&source=WEB&client=WEB"
    )
    rows = json.loads(read(url))["result"]["data"]
    return {
        symbol: {
            date.fromisoformat(r["SOLAR_DATE"][:10]): float(r[field])
            for r in rows
            if r[field] is not None
        }
        for symbol, field in [("CN10", "EMM00166466"), ("US10", "EMG00001310")]
    }


def live_news(source, cutoff):
    if source == "华尔街见闻":
        url = f"https://api-one-wscn.awtmt.com/apiv1/content/lives?channel=global-channel&limit=100&cursor={cutoff}"
        items = json.loads(read(url))["data"]["items"]
        return [
            (i["display_time"], i["title"] or i["content_text"].split("。")[0], i["uri"]) for i in items
        ]
    if source == "财联社":
        page = read("https://www.cls.cn/")
        obj = json.loads(re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)[1])
        items = obj["props"]["pageProps"]["hotArticleData"]
        return [(i["ctime"], i["title"], f"https://www.cls.cn/detail/{i['id']}") for i in items]
    page = read("https://www.jiemian.com/lists/177.html")
    items = re.findall(
        r'data-time="(\d+)"[^<]*>.*?<h4><a href="([^"]+)"[^>]*>(.*?)</a></h4>', page, re.S
    )
    return [
        (int(stamp), html.unescape(re.sub("<[^>]+>", "", title)), url) for stamp, url, title in items
    ]
