from html import escape
from statistics import correlation, stdev


def daily_moves(series, end, is_yield):
    days = sorted(day for day in series if day <= end)
    return {
        (a, b): (series[b] - series[a]) * 100 if is_yield else (series[b] / series[a] - 1) * 100
        for a, b in zip(days, days[1:])
    }


def volatility_percentile(moves):
    values = list(moves.values())[-272:]
    if len(values) < 272:
        raise ValueError("20日波动分位需272个日变化值，以生成当期及此前252个窗口。")
    rolling = [stdev(values[i : i + 20]) for i in range(253)]
    current = rolling[-1]
    below = sum(v < current for v in rolling[:-1])
    ties = sum(v == current for v in rolling[:-1])
    return 100 * (below + ties / 2) / 252


def rolling_correlations(a, b):
    # 仅配对两地起止交易日均相同的日变化，避免将假期累计涨跌与单日配对。
    intervals = sorted(a.keys() & b.keys())[-80:]
    if len(intervals) < 80:
        raise ValueError("绘制60日相关的最近21个窗口需要80个配对日变化。")
    result = []
    for offset in range(21):
        sample = intervals[offset : offset + 60]
        result.append(correlation([a[k] for k in sample], [b[k] for k in sample]))
    return result


GLOBAL = {"^N225": "日经225", "^HSI": "恒生指数", "^STOXX50E": "欧洲斯托克50", "^FTSE": "富时100"}
ASSETS = {
    "sh000300": "沪深300",
    "Au99.99": "上金所 Au99.99",
    "CN10": "中国10年期国债利率",
    "US10": "美国10年期国债利率",
    "^GSPC": "标普500",
    "^IXIC": "纳综指",
    "SCHD": "美国红利 ETF · SCHD",
}
RATES = {"CN10", "US10"}


def link(url, label):
    return f'<a href="{escape(url, quote=True)}" target="_blank" rel="noopener">{escape(label)}</a>'


def correlation_heatmap(pairs):
    labels = {
        "sh000300": "沪深300",
        "Au99.99": "境内黄金",
        "CN10": "中债利率",
        "US10": "美债利率",
        "^GSPC": "标普500",
        "^IXIC": "纳综指",
        "SCHD": "SCHD",
    }
    values = {(a, b): r for a, b, r in pairs}
    values.update({(b, a): r for a, b, r in pairs})
    header = "".join(f'<th scope="col">{labels[k]}</th>' for k in ASSETS)
    rows = []
    for a in ASSETS:
        cells = []
        for b in ASSETS:
            if a == b:
                cells.append('<td class="self">1.00</td>')
                continue
            r = values[a, b]
            end_color = (38, 81, 151) if r < 0 else (170, 56, 44)
            rgb = [round(250 + (c - 250) * min(abs(r), 1)) for c in end_color]
            color = (
                "#fff" if sum(v * w for v, w in zip(rgb, (0.213, 0.715, 0.072))) < 135 else "#192e4d"
            )
            title = f"{ASSETS[a]} × {ASSETS[b]}　{r:+.3f}"
            cells.append(
                f'<td title="{title}" style="background:rgb({rgb[0]},{rgb[1]},{rgb[2]});color:{color}">{r:+.2f}</td>'
            )
        rows.append(f'<tr><th scope="row">{labels[a]}</th>{"".join(cells)}</tr>')
    return f'<div class="overflow"><table class="heat" aria-label="7种资产最近60个配对日的相关系数"><thead><tr><th scope="col">观察标的</th>{header}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
