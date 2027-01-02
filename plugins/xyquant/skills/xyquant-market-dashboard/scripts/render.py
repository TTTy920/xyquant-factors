from pathlib import Path
from datetime import date
import argparse, json, math, re, datetime as dt
from statistics import median
from html import escape
from itertools import combinations
from urllib.parse import urlsplit
from public_data import BROAD, MEGA, OTHERS
import metrics as tools
from metrics import daily_moves, volatility_percentile, rolling_correlations

ASSET = Path(__file__).resolve().parent.parent / "assets"


def asset(name):
    return (ASSET / name).read_text("utf8")


def js(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).replace(
        "<", chr(92) + "u003c"
    )


def check(v, s):
    if not v:
        raise ValueError(s)


def md(t):
    return t[5:10].replace("-", "/")


def read(k):
    return json.loads((folder / (k + ".json")).read_text("utf8"))


def xx(k):
    return read("x_" + k)


def rows(k):
    return xx(k)["rows"]


def values(z):
    return list(z.values())


def change(z, n=1):
    return pc(values(z), n)


def field(k, n):
    return col(k, n)


def safe(t):
    return escape(str(t))


def section(k, title, html):
    return sec(k, title, html)


names = "农林牧渔 基础化工 钢铁 有色金属 电子 家用电器 食品饮料 纺织服饰 轻工制造 医药生物 公用事业 交通运输 房地产 商贸零售 社会服务 综合 建筑材料 建筑装饰 电力设备 国防军工 计算机 传媒 通信 银行 非银金融 汽车 机械设备 煤炭 石油石化 环保 美容护理".split()
IND = dict(
    zip(
        [
            "801010",
            "801030",
            "801040",
            "801050",
            "801080",
            "801110",
            "801120",
            "801130",
            "801140",
            "801150",
            "801160",
            "801170",
            "801180",
            "801200",
            "801210",
            "801230",
            "801710",
            "801720",
            "801730",
            "801740",
            "801750",
            "801760",
            "801770",
            "801780",
            "801790",
            "801880",
            "801890",
            "801950",
            "801960",
            "801970",
            "801980",
        ],
        names,
    )
)


def pc(r, n):
    return (r[-1] / r[-n - 1] - 1) * 100


def col(k, n):
    d = xx(k)
    j = d["columns"].index(n)
    return [r[j] for r in d["rows"]]


def delta(r, n=5):
    return r[-1] - r[-1 - n]


def fmt(x, unit="%", n=2):
    if abs(x) < 0.5 * 10**-n:
        return f"{0:.{n}f}" + unit
    return f'<span class="{"up" if x > 0 else "down"}">{x:+,.{n}f}{unit}</span>'


def table(headers, rr, cls=""):
    head = "".join(
        f"<th><button>{s}</button></th>" if "走势" not in s else "<th>" + s + "</th>" for s in headers
    )
    body = "".join("<tr>" + "".join("<td>" + str(x) + "</td>" for x in row) + "</tr>" for row in rr)
    return f'<div class="overflow"><table class="sorttab {cls}"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def details(name, html):
    return "<details><summary>" + name + "</summary>" + html + "</details>"


def sec(id, title, html):
    return f'<section class="research" id="{id}"><h2>{title}</h2>{html}</section>'


def spark(a):
    lo, hi = min(a), max(a)
    points = " ".join(
        f"{i * 107 / (len(a) - 1) + 2:.1f},{25 - 22 * (v - lo) / (hi - lo or 1):.1f}"
        for i, v in enumerate(a)
    )
    return f'<svg class="spark" viewBox="0 0 112 28" aria-hidden="true"><polyline points="{points}" stroke="#04287E" stroke-width="1.8" fill="none"/></svg>'


def bars(items):
    mx = max(abs(x) for n, x in items) or 1
    return (
        '<div class="bars">'
        + "".join(
            f'<div class="barrow"><span>{n}</span><span class="track"><i style="background:var(--{"up" if x > 0 else "down"});width:{100 * abs(x) / mx:.2f}%"></i></span>{fmt(x)}</div>'
            for n, x in items
        )
        + "</div>"
    )


def reading(label, values, rate=False, vq=None):
    dates = sorted(values)
    a = [values[x] for x in dates]
    end = dt.date.fromisoformat(dates[-1])

    def diff(t):
        x = values[t]
        return fmt((a[-1] - x) * 100, " bp") if rate else fmt((a[-1] / x - 1) * 100)

    def week(n):
        t = (end - dt.timedelta(weeks=n)).isoformat()
        picks = [s for s in dates if s <= t]
        if not picks:
            return "—"
        return '<span title="基日 ' + picks[-1] + '">' + diff(picks[-1]) + "</span>"

    line = [
        label,
        dates[-1][5:].replace("-", "/"),
        f"{a[-1]:.4f}%" if rate else f"{a[-1]:,.2f}",
        diff(dates[-2]),
        diff(dates[-6]),
        week(1),
        week(4),
        week(12),
        spark(a[-21:]),
    ]
    if vq is not None:
        line.append(f'<span class="vol"><i><s style="width:{vq:.2f}%"></s></i><b>{vq:.1f}%</b></span>')
    return line


headers = ["标的", "截至", "收盘", "单日", "近 5 日", "1 周", "4 周", "12 周", "20 日走势"]


def relation(a, b):
    x, y = moves[a], moves[b]
    both = sorted(set(x) & set(y))[-60:]
    pos = [d for d in both if y[d] > 0]
    rho = rolling_correlations(x, y)[-1]
    return f"{assets[a]}与美债收益率变化的相关系数为 {rho:+.2f}，美债收益率上行的 {len(pos)} 天里，指数有 {sum(x[d] > 0 for d in pos)} 天上涨"


NAV = [
    ("review", "模型信号"),
    ("pulse", "风格与资金"),
    ("value", "股债性价比"),
    ("fund", "基金仓位"),
    ("bubble", "LPPLS"),
    ("china", "A 股宽基"),
    ("sector", "行业"),
    ("world", "全球市场"),
    ("risk", "资产联动"),
    ("news", "要闻"),
]
VALUE = '<div class="sectiontop"><h2>股债性价比 2.0 与万得全 A</h2><div aria-label="股债性价比展示区间" class="periods" id="vbuttons"><button data-n="20">20 日</button><button aria-pressed="true" data-n="60">60 日</button></div></div>'
KEYS = '<div class="chartkeys"><span><i></i>股债性价比 2.0 分位 · 左轴</span><span><i class="gold"></i>万得全 A · 右轴</span></div>'
BUB = '<div class="sectiontop"><h2>LPPLS 宽基指数泡沫监测</h2><div aria-label="泡沫统计区间" class="periods" id="bbuttons"><button data-n="5">5 日</button><button data-n="10">10 日</button><button aria-pressed="true" data-n="20">20 日</button><button data-n="60">60 日</button></div></div>'
DOTS = '<div class="chartkeys"><span><i></i>指数收盘点位</span><span><i class="dot red"></i>正向泡沫触发日</span><span><i class="dot green"></i>负向泡沫触发日</span></div>'
PHEAD = '<thead><tr>\n<th scope="col">申万一级</th>\n<th scope="col"><button data-key="r5">5 日涨跌幅</button></th>\n<th scope="col"><button data-key="l">5 日超大单净流入<br/>亿元</button></th>\n<th scope="col"><button data-key="dw">基金权重 5 日变化<br/>百分点</button></th>\n<th scope="col"><button data-key="cr">换手率分位</button></th>\n<th scope="col"><button data-key="dc">分位较上周变化<br/>百分点</button></th>\n</tr></thead>'


def validated_day(t):
    check(str(date.fromisoformat(t)) == t and t <= report, "date")
    return t


def run(key, fn, default=""):
    try:
        return fn()
    except (
        KeyError,
        ValueError,
        IndexError,
        TypeError,
        OSError,
        ZeroDivisionError,
        StopIteration,
        ArithmeticError,
    ) as exc:
        print("缺口", key, type(exc).__name__, "")
        gaps.append(key)
        return default


def dated(k):
    z = read(k)
    check(len(z) >= 6 and all(math.isfinite(v) for v in z.values()), "quotes")
    return {validated_day(t): z[t] for t in sorted(z)}


def panel(k):
    z = {}
    for t, code, x in rows(k):
        if x is not None:
            z.setdefault(code, {})[validated_day(t)] = x
    return z


def model():
    now = read("style")
    previous = prior.get("style", [])
    out = ""
    for i, name in enumerate(["成长价值", "大小盘"]):
        fields, data, hold = now[i][:3]
        expected = ["成长", "价值"] if i == 0 else ["大盘", "小盘"]
        holding_cols = now[i][3][1:] if len(now[i]) > 3 else expected
        check(sorted(holding_cols) == sorted(expected), "holdings columns")
        current = data[-1]
        day = validated_day(current[0])
        check(len(fields) == len(current) and hold[0] <= day, "model")
        labels = ["均衡", "成长" if i == 0 else "小盘", "价值" if i == 0 else "大盘"]

        def signal(r):
            check(r[2] in (-1, 0, 1), "signal")
            return labels[r[2]] + f"（{r[2]}）"

        weight = hold[1:]
        check(len(weight) == 2, "holding")
        month = (
            holding_cols[0]
            if weight == [1, 0]
            else holding_cols[1]
            if weight == [0, 1]
            else " / ".join(f"{a} {b:.1%}" for a, b in zip(holding_cols, weight))
        )
        if i < len(previous) and previous[i][0] == fields and previous[i][1][-1][0] <= day:
            before = previous[i][1][-1]
        else:
            before = None
        changes = "—"
        if before:
            changes = (
                "，".join(
                    f"{safe(fields[j])}由 {x:+g} 变为 {y:+g}"
                    for j, (x, y) in enumerate(zip(before, current))
                    if j >= 3 and x != y
                )
                or "各分项未变化"
            )
        if before and before[0] == day:
            changes = "未发布新测算" if before[2:] == current[2:] else "同日修订，" + changes
        if i == 0:
            out = '<div class="signals"><div class="sighead"><span>轮动模型</span><span>月末持仓</span><span>上期测算</span><span>本期测算</span><span>较上期的分项变化</span></div>'
        old = f"{md(before[0])} <span>{signal(before)}</span>" if before else "—"
        out += f"<div><b>{name}</b><span>{md(hold[0])} {month}</span><span>{old}</span><strong>{md(day)} <span>{signal(current)}</span></strong><span>{changes}</span></div>"
        summary[name] = f"{day} {signal(current)}"
    summary["style"] = now
    return out + "</div>"


def valuation_section():
    v, u = xx("v"), xx("u")
    check(v["version"] == u["version"], "valuation version")
    index = v["columns"].index("股债性价比2.0")
    price = {r[0]: r[u["columns"].index("万得全A")] for r in u["rows"]}
    if v.get("units"):
        check(v["units"]["股债性价比2.0"] == "%" and u["units"]["万得全A"] == "点", "units")
    pts = [
        [validated_day(r[0]), round(r[index], 6), price[r[0]]]
        for r in v["rows"]
        if r[index] != None and price.get(r[0])
    ][-60:]
    check(len(pts) >= 20 and all(0 <= r[1] <= 100 for r in pts), "valuation count")
    if len(pts) < 60:
        gaps.append("股债性价比不足60日")
    y = [r[1] for r in pts]
    day, latest, level = pts[-1]
    for label, symbol in [("中债10年期国债收益率", "CN10"), ("美债10年期国债收益率", "US10")]:
        if label not in u["columns"]:
            continue
        ref = quotes.get(symbol, {}).get(day)
        val = next((r[u["columns"].index(label)] for r in u["rows"] if r[0] == day), None)
        if ref is None or val is None:
            gaps.append(md(day) + label + "缺少同日对照")
        elif abs(ref - val) > 0.0001:
            gaps.append(f"{md(day)} {label}，模型底表 {val:.4f}%，公开数据 {ref:.4f}%，分位待核")
    summary["股债性价比2.0"] = [day, latest, round(delta(y, 1), 3), round(delta(y), 3)]
    digest.append(
        f'<a href="#value">股债性价比 2.0</a> {md(day)} 分位为 <strong>{latest:.1f}%</strong>，单日变化 {delta(y, 1):+.1f} 个百分点，近 5 日变化 {delta(y):+.1f} 个百分点。'
    )
    facts = "".join(
        f"<div><small>{k}</small><b>{v}</b></div>"
        for k, v in [
            (md(day) + " 分位", f"{latest:.1f}%"),
            ("较前一交易日", fmt(delta(y, 1), " 个百分点", 1)),
            ("近 5 日变化", fmt(delta(y), " 个百分点", 1)),
            ("万得全 A 收盘", f"{level:,.2f} 点"),
        ]
    )
    valuation.extend(pts)
    return (
        '<section class="research" id="value">'
        + VALUE
        + '<div class="facts">'
        + facts
        + "</div>"
        + KEYS
        + '<div class="plotframe" id="valueplot"></div></section>'
    )


def bubbles():
    data = []
    versions = set()
    expected = set()
    for f in sorted(folder.glob("x_b[0-9]*.json")):
        o = json.loads(f.read_text("utf8"))
        versions.add(o["version"])
        expected.update(o.get("available_assets", []))
        cols = o["columns"]
        for j in range(1, len(cols), 3):
            name = cols[j].removesuffix(" 价格")
            check(
                re.fullmatch(r"[\w.（）() -]+", name)
                and cols[j + 1 : j + 3] == [name + " 正向泡沫置信指标", name + " 负向泡沫置信指标"],
                "bubble columns",
            )
            check(all(o["units"][c] == "0–1" for c in cols[j + 1 : j + 3]), "bubble unit")
            market = "港股" if name.startswith("恒生") else "A股"
            pts = [[validated_day(r[0]), *r[j : j + 3]] for r in o["rows"] if r[j] is not None]
            if market == "港股" and pts:
                z = {t: x for t, x, *_ in pts}
                if name == "恒生指数" and "^HSI" in quotes:
                    z = dict(sorted((quotes["^HSI"] | z).items()))
                quotes[name] = dict(sorted((quotes.get(name, {}) | z).items()))
            data.append(dict(name=name, points=pts[-61:], market=market))
    check(len(versions) == 1 and len({s["name"] for s in data}) == len(data), "batches")
    got = {s["name"] for s in data}
    if not expected:
        gaps.append("LPPLS 缺少完整指数清单")
    elif got != expected:
        gaps.append(
            f"LPPLS 已取 {len(got & expected)}/{len(expected)} 只，缺少"
            + "、".join(sorted(expected - got))
        )
    events = []
    intro = []
    moves5 = []
    for m in ["A股", "港股"]:
        group = [s for s in data if s["market"] == m]
        if not group:
            gaps.append(m + "泡沫")
            continue
        last = max(s["points"][-1][0] for s in group if s["points"])
        calendar = max(
            (s["points"] for s in group if s["points"] and s["points"][-1][0] == last), key=len
        )
        good = [
            s
            for s in group
            if len(s["points"]) == 61
            and [r[0] for r in s["points"]] == [r[0] for r in calendar]
            and all(
                a is not None and b is not None and 0 <= a <= 1 and 0 <= b <= 1
                for t, x, a, b in s["points"]
            )
        ]
        if len(good) < len(group):
            gaps.append(f"{m}泡沫有效 {len(good)}/{len(group)}")
        live = hit = repeat = 0
        actions = []
        ci = []
        for s in good:
            pts = s["points"]
            n = s["name"]
            if n in ("万得全A", "沪深300", "中证1000", "科创50", "恒生科技", "恒生指数"):
                moves5.append(f"{n} {pc([r[1] for r in pts], 5):+.2f}%")
            live += max(pts[-1][2:]) > 0.1
            hit += any(max(r[2:]) > 0.1 for r in pts[-20:])
            repeated = False
            for j, label in [(2, "正向"), (3, "负向")]:
                starts = 0
                records = []
                for idx in range(-20, 0):
                    t = pts[idx][0]
                    on = pts[idx][j] > 0.1
                    prev = pts[idx - 1][j] > 0.1
                    if on and (not prev or idx == -20):
                        starts += 1
                    act = ("持续" if prev else "新增") if on else ("解除" if prev else "")
                    if act and (act != "持续" or idx in (-20, -1)):
                        records.append(md(t) + ("复现" if starts > 1 and act == "新增" else act))
                    if idx == -1 and act:
                        actions.append(n + label + act)
                if records:
                    events.append(f"<p>{n} {label}　" + "、".join(records) + "</p>")
                repeated |= starts > 1
                if abs(pts[-1][j] - pts[-2][j]) >= 0.02:
                    ci.append(f"{n}{label}置信度由 {pts[-2][j]:.2%} 变为 {pts[-1][j]:.2%}")
            repeat += repeated
        series.extend(good)
        summary[m + "泡沫"] = [last, len(good), live, hit, repeat]
        if good:
            intro.append(
                f"{md(last)} {m} {len(good)} 只指数中 {live} 只触发，近 20 日有 {hit} 只出现过信号，{repeat} 只复现。"
                + ("、".join(actions) + "。" if actions else "无新增、持续或解除。")
                + ("，".join(ci) + "。" if ci else "")
            )
    check(series, "bubble coverage")
    digest.append(
        f'<a href="#bubble">LPPLS</a> {"/".join(sorted(set(md(s["points"][-1][0]) for s in series)))} 共 {sum(max(s["points"][-1][2:]) > 0.1 for s in series)} / {len(series)} 只指数触发，近 20 日有 {sum(any(max(r[2:]) > 0.1 for r in s["points"][-20:]) for s in series)} 只出现过信号。'
    )
    return (
        '<section class="research" id="bubble">'
        + BUB
        + "<p>"
        + "".join(intro)
        + '</p><div id="bubbleSummary" aria-live="polite"></div><p>近 5 日，'
        + "，".join(moves5)
        + "。</p>"
        + DOTS
        + '<details class="events"><summary>近 20 日触发与解除记录</summary>'
        + ("".join(events) or "无记录")
        + '</details><div class="minigrid" id="miniGrid"></div><details id="rest"><summary id="restlabel"></summary><div class="minigrid" id="restGrid"></div></details></section>'
    )


def fund_section():
    f = xx("f")
    day = validated_day(f["rows"][-1][0])
    check(f.get("unit") == "%" and set(f["columns"][1:]) == set(names), "fund units")
    data = []
    for name in names:
        r = col("f", name)
        data.append([name, r[-1], delta(r, 1), delta(r)])
    data.sort(key=lambda r: -r[1])
    check(abs(sum(r[1] for r in data) - 100) < 0.01, "weights")
    fund.update({r[0]: r[3] for r in data})
    summary["基金仓位"] = [day, round(data[0][1], 3), data[0][0], round(data[0][3], 3)]
    adj = run("主动被动分解", lambda: xx("a"))
    hdr = ["申万一级", "权重", "较 1 日", "较 5 日"]
    text = ""
    if adj:
        try:
            check(
                adj["version"] == f["version"] and adj["period_end"] == day and len(adj["rows"]) == 31,
                "adjustment version",
            )
            check(
                adj["columns"][4:]
                == [
                    "终点测算仓位（%）",
                    "被动变化（百分点）",
                    "主动调仓（百分点）",
                    "总变化（百分点）",
                ],
                "adjustment schema",
            )
            a = {r[1]: r for r in adj["rows"]}
            for n, w, *_ in data:
                r = a[n]
                check(
                    max(abs(w - r[4]), abs(r[5] + r[6] - r[7]), abs(w - r[2] - r[7])) < 0.0001,
                    "adjustment identity",
                )
            hdr += ["区间主动", "区间被动", "区间总变化"]
            for r in data:
                x = a[r[0]]
                r.extend([x[6], x[5], x[7]])
            order = sorted(data, key=lambda r: -r[4])
            text = f"<p>{validated_day(adj['period_start'])} 至 {day}，主动调仓增加最多的是{order[0][0]}（{order[0][4]:+.2f} 个百分点），减少最多的是{order[-1][0]}（{order[-1][4]:+.2f} 个百分点），对应被动变化为 {order[0][5]:+.2f} 和 {order[-1][5]:+.2f} 个百分点。</p>"
        except (ValueError, KeyError, TypeError, IndexError):
            gaps.append("主动被动区间未对齐")
    ranked = sorted(data, key=lambda r: -r[3])
    top = data[0]
    title = f"{md(day)} {top[0]}权重最高，为 {top[1]:.2f}%，近 5 日变化 {top[3]:+.2f} 个百分点。"
    digest.append('<a href="#fund">基金仓位</a> ' + title)
    selected = {x[0] for x in data[:5] + ranked[:3] + ranked[-3:]}
    rr = [[n, f"{w:.2f}%", *[fmt(x, "") for x in rest]] for n, w, *rest in data]
    return sec(
        "fund",
        "主动权益基金行业仓位测算",
        f"<p>{md(day)} {top[0]}权重最高，为 {top[1]:.2f}%，较前一日变化 {top[2]:+.2f} 个百分点。近 5 日{ranked[0][0]}与{ranked[-1][0]}分别变化 {ranked[0][3]:+.2f}、{ranked[-1][3]:+.2f} 个百分点。</p>"
        + table(hdr, [r for r in rr if r[0] in selected])
        + text
        + details("查看 31 个行业的调仓分解", table(hdr, rr)),
    )


def style_performance():
    eq = panel("eq")
    codes = {"000300": "sh000300", "000852": "sh000852", "399370": "sz399370", "399371": "sz399371"}
    last = max(eq["000300"])
    if "sh000300" in quotes and max(quotes["sh000300"]) > last:
        try:
            extra = {
                code: (quotes[key] if key in quotes else dated(key)) for code, key in codes.items()
            }
            days = [d for d in extra["000300"] if d > last]
            for code, v in extra.items():
                overlap = list(eq[code])[-21:]
                check(
                    len(overlap) == 21 and all(abs(eq[code][d] - v[d]) <= 0.0051 for d in overlap),
                    "style close",
                )
                check([d for d in v if d > last] == days, "style coverage")
            for code, v in extra.items():
                eq[code].update({d: v[d] for d in days})
            summary["风格行情补充"] = days
        except (ValueError, KeyError, IndexError, OSError, TypeError):
            gaps.append("风格指数仅至 " + md(last))
    base = list(eq["000300"])[-21:]
    check(
        len(base) == 21 and all(list(eq[k])[-21:] == base for k in ["399370", "399371", "000852"]),
        "style dates",
    )
    h = '<div class="spreads"><span class="term">风格差</span>' + "".join(
        f'<span class="term">近 {i} 日</span>' for i in [1, 5, 20]
    )
    for a, b, n in [("000300", "000852", "大盘 − 小盘"), ("399371", "399370", "价值 − 成长")]:
        h += f'<span class="pair">{n}</span>'
        dif = []
        for i in [1, 5, 20]:
            x, y = change(eq[a], i), change(eq[b], i)
            h += f'<b class="{"up" if x > y else "down" if x < y else ""} {"focus" if i == 5 else ""}" title="{x:+.2f}% / {y:+.2f}%">{x - y:+.2f}</b>'
            dif.append(round(x - y, 3))
        summary[n] = [base[-1], *dif]
    text = f"近 5 日，沪深 300 与中证 1000 分别为 {change(eq['000300'], 5):+.2f}%、{change(eq['000852'], 5):+.2f}%。国证价值与国证成长分别为 {change(eq['399371'], 5):+.2f}%、{change(eq['399370'], 5):+.2f}%。"
    curves = [[100 * (eq[k][t] / eq[k][base[-6]] - 1) for t in base[-6:]] for k in ("399371", "399370")]
    lo = min(map(min, curves))
    hi = max(map(max, curves))

    def y(v):
        return 12 + 126 * (hi - v) / (hi - lo or 1)

    chart = (
        f'<svg viewBox="0 0 470 174"><path d="M30 {y(0)}H390" stroke="#b3c5de" stroke-dasharray="4 3"/>'
    )
    for i, t in enumerate(base[-6:]):
        chart += f'<text x="{30 + 70 * i}" y="165" text-anchor="middle">{md(t)}</text>'
    for i, (c, color) in enumerate(zip(curves, ["#04287E", "#DF2023"])):
        pts = " ".join(f"{30 + 70 * j},{y(x):.2f}" for j, x in enumerate(c))
        chart += f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2.6"/><text x="391" y="{y(c[-1]) + 4 + i * 13}" style="fill:{color}">{c[-1]:+.2f}%</text>'
    detail = details(
        "查看国证价值与国证成长近 5 日走势",
        '<div class="stylepair"><figure><div class="key"><b style="color:#04287E">━ 国证价值</b><b style="color:#DF2023">━ 国证成长</b></div>'
        + chart
        + "</svg></figure><p>"
        + text
        + "</p></div>",
    )
    detail = detail.replace("<details>", '<details class="stylesnap">')
    return (
        f'<h3><i>01</i>风格收益差</h3><p class="muted">{md(base[-1])}　指数区间收益差，单位为百分点</p>'
        + h
        + '</div><p class="read">'
        + text
        + "</p>",
        detail,
    )


def industry_prices():
    z = panel("ind")
    check(set(z) == set(IND) and len({tuple(t)[-6:] for t in z.values()}) == 1, "industry coverage")
    return {IND[k]: v for k, v in z.items()}


def sector():
    ordered = sorted([(n, change(v, 5)) for n, v in ind.items()], key=lambda x: -x[1])
    day = md(max(next(iter(ind.values()))))
    text = f"{day}，31 个行业中有 {sum(change(z) > 0 for z in ind.values())} 个上涨。近 5 日有 {sum(x > 0 for n, x in ordered)} 个上涨，{ordered[0][0]}和{ordered[-1][0]}分别为 {ordered[0][1]:+.2f}% 和 {ordered[-1][1]:+.2f}%，行业涨跌幅中位数为 {median(x for n, x in ordered):+.2f}%。"
    return sec(
        "sector",
        "申万一级行业",
        "<p>"
        + text
        + "</p>"
        + bars(ordered[:5] + ordered[:-6:-1])
        + details(
            "查看全部行业的收盘点位与多期涨跌幅",
            table(headers, [reading(n, ind[n]) for n, x in ordered], "markettab"),
        ),
    )


def financing():
    vals = col("fin", "股票融资余额")
    d = md(validated_day(rows("fin")[-1][0]))
    check(xx("fin")["units"]["股票融资余额"] == "亿元", "unit")
    summary["股票融资余额"] = [rows("fin")[-1][0], round(vals[-1], 2), round(delta(vals), 2)]
    return f"<span>{d} 股票融资余额 <b>{vals[-1]:,.2f} 亿元</b>　近 5 日 <b>{delta(vals):+,.2f} 亿元</b></span>"


def order_flow():
    data = xx("net")
    m = xx("l")
    z = rows("net")[-5:]
    cash = col("l", "全市场超大单资金净流入")
    check(data["version"] == m["version"] and set(data["columns"][1:]) == set(names), "flow version")
    check(all(data["units"][n] == "亿元" for n in names), "order unit")
    dates = [r[0] for r in z]
    check(
        dates == [r[0] for r in m["rows"][-5:]]
        and all(abs(sum(r[1:]) - v) < 0.001 for r, v in zip(z, cash[-5:])),
        "flow total",
    )
    d = md(validated_day(dates[-1]))
    total = sum(cash[-5:])
    flow = {n: sum(col("net", n)[-5:]) for n in names}
    count = sum(x > 0 for x in flow.values())
    summary["超大单"] = [dates[-1], round(total, 2), count]
    digest.append(
        f'<a href="#pulse">行业资金</a> 截至 {d}，近 5 日超大单净流入 <strong>{total:+,.2f} 亿元</strong>，{count} 个行业净流入。'
    )
    return (
        dates,
        flow,
        f"<span>{d} 超大单净流入 <b>{cash[-1]:+,.2f} 亿元</b>　近 5 日 <b>{total:+,.2f} 亿元</b></span>",
    )


def crowd():
    o = xx("c")
    check(
        o["columns"][4:7] == ["当前分位（%）", "上周分位（%）", "分位变动（百分点）"], "crowd columns"
    )
    c = {r[1]: r for r in o["rows"]}
    check(
        set(c) == set(names)
        and all(0 <= r[4] <= 100 and abs(r[4] - r[5] - r[6]) < 0.15 for r in c.values()),
        "crowd unit",
    )
    if (folder / "x_hc.json").exists():
        check(
            xx("hc")["version"] == o["version"]
            and all(abs(col("hc", n)[-1] - r[4]) < 0.11 for n, r in c.items()),
            "crowd check",
        )
    return c


def pulse():
    left, chart = run("风格差", style_performance, ("风格差数据暂缺", ""))
    dates, flow, market = run("超大单", order_flow, ([], {}, ""))
    leverage = run("股票融资", financing)
    c = run("换手率", crowd, {})
    right = ""
    detail = ""
    foot = ""
    if ind and flow and list(next(iter(ind.values())))[-5:] == dates:
        for n, z in ind.items():
            arr.append(
                dict(
                    n=n,
                    r5=change(z, 5),
                    l=flow[n],
                    dw=fund.get(n),
                    cr=c[n][4] if c else None,
                    dc=c[n][6] if c else None,
                )
            )
        positive = sum(x["l"] > 0 for x in arr)
        gain = sum(x["r5"] > 0 for x in arr)
        mixed = sum(x["l"] > 0 > x["r5"] for x in arr)
        leader = max(arr, key=lambda r: r["l"])
        right = f'<h3><i>02</i>行业涨跌与超大单</h3><p class="muted">{md(dates[-1])}　近 5 个交易日</p>'
        for label, k in [("超大单净流入", positive), ("行业指数上涨", gain)]:
            right += f'<div class="pulsebar"><span>{label}</span><span class="track"><span class="fill" style="width:{k * 100 / 31:.3f}%"></span></span><b>{k} / 31</b></div>'
        right += f'<p class="read">{mixed} 个行业净流入且下跌。{leader["n"]}超大单净流入金额排名第一，为 {leader["l"]:+.2f} 亿元，行业涨跌幅为 {leader["r5"]:+.2f}%。</p>'
        tabs = "".join(
            f'<button data-filter="{k}">{s}</button>'
            for k, s in [
                ("top", "代表行业"),
                ("mixed", f"净流入且下跌 · {mixed}"),
                ("gain", f"上涨 · {gain}"),
                ("all", "全部 · 31"),
            ]
        )
        head = PHEAD
        if fund:
            head = head.replace("基金权重 5 日变化", "基金权重 5 日变化 " + md(rows("f")[-1][0]))
        if c:
            head = head.replace("换手率分位", "换手率分位 " + md(validated_day(c[n][0])))
        detail = f'<div class="pulse-tools"><h3><i>03</i>行业涨跌、基金权重与交易拥挤度</h3><div class="tabs">{tabs}</div></div><div class="overflow"><table class="detailTable">{head}<tbody id="pulseRows"></tbody></table></div>'
        foot = details(
            "查看计算口径与数据日期",
            f"<p>沪深 300 减中证 1000，国证价值减国证成长。行业资金统计 {dates[0]} 至 {dates[-1]}。"
            + (f"换手率比较 {xx('c')['previous_date']} 与 {c[n][0]}。" if c else "")
            + (
                "风格行情由腾讯证券补充至 " + summary["风格行情补充"][-1] + "。"
                if "风格行情补充" in summary
                else ""
            )
            + "</p>",
        )
    else:
        gaps.append("行业与超大单未对齐")
        right = "行业行情与超大单日期未对齐，暂不统计联合结果。"
    return f'<section id="pulse"><div class="ttl"><h2>风格表现与行业资金</h2></div><div class="pulsegrid"><div>{left}</div><div>{right}</div></div>{chart}<div class="flowline">{market}{leverage}</div>{detail}{foot}</section>'


def sheet(labels, withvol=False):
    rr = []
    for k, n in labels.items():
        if k not in quotes:
            continue
        x = reading(n, quotes[k], k in tools.RATES, vol.get(k) if withvol else None)
        if withvol and k not in vol:
            x.append("—")
        rr.append(x)
    return table(headers + (["波动分位"] if withvol else []), rr, "markettab")


def perf(k, n=1):
    z = quotes[k]
    return f"{fmt(delta(values(z), n) * 100, ' bp')}" if k in tools.RATES else fmt(change(z, n))


def recap(labels, windows=(1, 5)):
    return "　".join(
        f"{md(max(quotes[k]))} {v} "
        + "，".join(("单日 " if n == 1 else f"近 {n} 日 ") + perf(k, n) for n in windows)
        for k, v in labels.items()
        if k in quotes
    )


def overview():
    labels = {
        "sh000300": "沪深 300",
        "恒生指数": "恒生指数",
        "^GSPC": "标普 500",
        "CN10": "中国 10 年期国债",
        "US10": "美国 10 年期国债",
        "Au99.99": "黄金 Au99.99",
    }
    lines = ""
    for k, n in labels.items():
        if k in quotes:
            x = reading(n, quotes[k], k in tools.RATES)
            lines += (
                f'<tr><th scope="row">{n} <small>{x[1]}</small></th>'
                + "".join(f"<td>{x[j]}</td>" for j in [8, 2, 3, 4])
                + "</tr>"
            )
            summary[n] = [
                max(quotes[k]),
                round(
                    change(quotes[k]) if k not in tools.RATES else delta(values(quotes[k]), 1) * 100, 2
                ),
            ]
    dt0 = date.fromisoformat(report)

    def direction(k):
        v = change(quotes[k]) if k in quotes else None
        return "暂缺" if v is None else "收涨" if v > 0 else "收跌" if v < 0 else "收平"

    head = "，".join(
        name + direction(k)
        for k, name in [("sh000300", "沪深 300"), ("恒生指数", "恒指"), ("^GSPC", "标普 500")]
    )
    if newsdata.get("headline") and "要闻" not in gaps:
        head = safe(newsdata["headline"])
    asof = {max(quotes[k]) for k in labels if k in quotes}
    same = len(asof) == 1
    cutoff = f"{md(next(iter(asof)))} 收盘" if same else "各市场最新收盘"
    if same:
        lines = re.sub(r" <small>[0-9/]+</small>", "", lines)

    def sentence(k, label):
        if k not in quotes:
            return ""
        z = quotes[k]
        prefix = label if same else md(max(z)) + " " + label
        rate = k in tools.RATES
        val = delta(values(z), 1) * 100 if rate else change(z)
        unit = " 个基点" if rate else "%"
        if abs(val) < 0.005:
            return prefix + "持平"
        word = ("上行" if val > 0 else "下行") if rate else ("上涨" if val > 0 else "下跌")
        return f"{prefix} {word} {abs(val):.2f}{unit}"

    def paragraph(pieces):
        return "，".join(x for x in pieces if x) + "。" if any(pieces) else ""

    breadth = ""
    if "sh000300" in quotes:
        cn_day = max(quotes["sh000300"])
        group = {k: change(quotes[k]) for k in BROAD if k in quotes and max(quotes[k]) == cn_day}
        count = sum(v > 0 for v in group.values())
        breadth = (
            md(cn_day) + " " if not same else ""
        ) + f"跟踪的 {len(group)} 只 A 股宽基中有 {count} 只上涨"
        if count == len(group):
            breadth = breadth.split("中有")[0] + "全部上涨"
    stocks = paragraph(
        [
            breadth,
            sentence("sh000300", "沪深 300"),
            sentence("恒生指数", "恒生指数"),
            sentence("^GSPC", "标普 500"),
        ]
    )
    gold = sentence("Au99.99", "上金所黄金")
    if gold:
        gold += f"，收于每克 {values(quotes['Au99.99'])[-1]:,.2f} 元"
    bonds = paragraph(
        [sentence("CN10", "中国 10 年期国债收益率"), sentence("US10", "美国 10 年期国债收益率"), gold]
    )
    return f"""<header id="home"><div class="wrap"><div class="folio"><h1>每日跨资产市场复盘</h1><div class="issue"><span>{safe(edition)}</span><time>{dt0:%Y 年 %m 月 %d 日}　星期{"一二三四五六日"[dt0.weekday()]}</time></div></div>
 <div class="crosslead"><div class="opening"><p class="asof">市场概览 <span>{cutoff}</span></p><h2>{head}</h2><p>{stocks}</p><p>{bonds}</p></div>
 <div class="tape"><table><thead><tr><th>主要资产</th><th>20 日走势</th><th>收盘</th><th>单日</th><th>近 5 日</th></tr></thead><tbody>{lines}</tbody></table>
 <p>国债列示收益率，变动单位为基点（bp）。黄金单位为元／克。</p></div></div></div></header>"""


def china():
    group = {k: v for k, v in BROAD.items() if k in quotes}
    last = max(max(quotes[k]) for k in group)
    today = {k: v for k, v in group.items() if max(quotes[k]) == last}
    hi = max(today, key=lambda k: change(quotes[k]))
    lo = min(today, key=lambda k: change(quotes[k]))
    return sec(
        "china",
        "A 股宽基指数",
        f'<p>{md(last)}，{len(today)} 只宽基中 {sum(change(quotes[k]) > 0 for k in today)} 只上涨。{today[hi]}与{today[lo]}分别为 {perf(hi)}、{perf(lo)}。{recap({"sh000922": "中证红利", "sz399006": "创业板指"}, [5])}。</p><p class="method">点击表头可排序，窄屏可横向滑动。</p>'
        + sheet(group),
    )


def world():
    other = {
        "恒生指数": "恒生指数",
        "恒生科技": "恒生科技",
        "^N225": "日经 225",
        "^STOXX50E": "欧洲斯托克 50",
        "^FTSE": "英国富时 100",
        "^DJI": "道琼斯工业指数",
    }
    names = {k: n + " · " + k for k, n in {**MEGA, **OTHERS}.items()}
    return sec(
        "world",
        "全球股债与黄金",
        "<p>"
        + recap({k: assets[k] for k in ["CN10", "US10", "Au99.99"]})
        + "</p>"
        + sheet(assets, True)
        + "<h3>港股及其他市场</h3><p>"
        + recap({"恒生指数": "恒生指数", "恒生科技": "恒生科技"})
        + "</p>"
        + sheet(other)
        + "<h3>美股重点公司</h3><p>美国当地交易日　"
        + recap({"^GSPC": "标普 500", "^IXIC": "纳综指"})
        + "</p>"
        + sheet(names),
    )


def risk():
    pairs = [(a, b, rolling_correlations(moves[a], moves[b])[-1]) for a, b in combinations(assets, 2)]
    pairs.sort(key=lambda x: -abs(x[2]))
    data = []
    for a, b, r in pairs[:6]:
        dates = sorted(moves[a].keys() & moves[b].keys())[-60:]
        data.append(
            [
                assets[a],
                assets[b],
                f"{r:+.3f}",
                md(dates[0][0]) + " 至 " + md(dates[-1][1]),
                spark(rolling_correlations(moves[a], moves[b])),
            ]
        )
    return sec(
        "risk",
        "跨资产联动",
        "<p>"
        + relation("sh000300", "US10")
        + "。"
        + relation("^IXIC", "US10")
        + '。</p><div class="heat-key"><i class="neg"></i> 负相关　0　<i class="pos"></i> 正相关　·　最近 60 个匹配区间</div>'
        + tools.correlation_heatmap(pairs)
        + "<h3>相关系数绝对值最高的六组</h3>"
        + table(["标的 A", "标的 B", "相关系数", "配对区间", "滚动走势"], data),
    )


def news():
    results = []
    for item in sorted(newsdata.get("stories", []), key=lambda x: x["time"], reverse=True):
        stamp = dt.datetime.strptime(item["time"], "%Y-%m-%d %H:%M")
        check(0 <= (date.fromisoformat(report) - stamp.date()).days <= 5, "news date")
        links = []
        for name, url in item["links"]:
            loc = urlsplit(url)
            check(
                loc.scheme in ("http", "https")
                and loc.hostname
                and not loc.username
                and not loc.password,
                "link",
            )
            links.append(tools.link(url, name))
        check(links, "news source")
        results.append(
            f'<article class="story"><b>{stamp:%m/%d}<br><small>{stamp:%H:%M}</small></b><div><h3>{safe(item["title"])}</h3><p>{safe(item["text"])}</p><small>{"　".join(links)}</small></div></article>'
        )
    check(results, "no verified stories")
    return sec(
        "news",
        "收盘与隔夜要闻",
        '<p class="method">按北京时间倒序排列，海外行情采用当地交易日。</p>' + "".join(results),
    )


def compare():
    out = []
    for k in [
        "大盘 − 小盘",
        "价值 − 成长",
        "股债性价比2.0",
        "超大单",
        "基金仓位",
        "A股泡沫",
        "港股泡沫",
    ]:
        if k not in prior or k not in summary or not prior[k]:
            continue
        prev, now = prior[k], summary[k]
        if prev == now:
            continue
        i = 2 if k in ("A股泡沫", "港股泡沫") else 2 if "−" in k else 1
        label = k + (
            "近 5 日收益差"
            if "−" in k
            else "当日触发"
            if "泡沫" in k
            else "近 5 日净额"
            if k == "超大单"
            else "分位"
            if k == "股债性价比2.0"
            else "第一大行业权重"
        )
        if k == "基金仓位" and prev[2] != now[2]:
            continue
        unit = " 个百分点" if "−" in k else " 只" if "泡沫" in k else " 亿元" if k == "超大单" else "%"
        if round(prev[i], 2) != round(now[i], 2):
            if now[0] == prev[0]:
                diff = now[i] - prev[i]
                du = " 个百分点" if unit == "%" else unit
                out.insert(
                    0,
                    f"{md(now[0])} {label}同日修订，由 {prev[i]:,.2f}{unit} 调整至 {now[i]:,.2f}{unit}（{diff:+,.2f}{du}）",
                )
                continue
            out.append(f"{label}由 {prev[i]:,.2f}{unit} 变为 {now[i]:,.2f}{unit}")
    return ("<p><b>较上期</b>　" + "，".join(out[:3]) + "。</p>") if out else ""


def main():
    global \
        folder, \
        report, \
        prior, \
        newsdata, \
        summary, \
        series, \
        valuation, \
        arr, \
        fund, \
        ind, \
        quotes, \
        assets, \
        moves, \
        vol, \
        gaps, \
        digest, \
        edition
    cli = argparse.ArgumentParser()
    cli.add_argument("--snapshot", type=Path, required=True)
    cli.add_argument("--previous", type=Path)
    cli.add_argument("--news", type=Path)
    cli.add_argument("--date")
    cli.add_argument("--edition", default="盘前版")
    cli.add_argument("--output-dir", type=Path, default=Path("output"))
    args = cli.parse_args()
    folder = args.snapshot
    report = args.date or read("manifest")["report"]
    validated_day(report)
    edition = args.edition
    prior = json.loads(args.previous.read_text("utf8")) if args.previous else {}
    check(prior.get("report", "") < report, "请选择早于本期的上期已交付摘要")
    newsdata = json.loads(args.news.read_text("utf8")) if args.news else {}
    check(not newsdata or newsdata["report"] == report, "news report")
    summary = {"report": report}
    series = []
    valuation = []
    arr = []
    fund = {}
    gaps = []
    digest = []
    quotes = {}
    assets = tools.ASSETS
    moves = {}
    vol = {}
    for k in dict.fromkeys([*BROAD, *assets, *MEGA, *OTHERS, *tools.GLOBAL, "^DJI", "sh000922"]):
        v = run(k, lambda: dated(k))
        if v:
            quotes[k] = v
    for k in assets:
        if k in quotes:
            moves[k] = daily_moves(quotes[k], max(quotes[k]), k in tools.RATES)
            vol[k] = run(k + "波动分位", lambda: volatility_percentile(moves[k]), None)
    for key, n in [("hkHSI", "恒生指数"), ("hkHSTECH", "恒生科技")]:
        if (folder / (key + ".json")).is_file():
            hk = run(n, lambda: dated(key))
            if hk:
                quotes[n] = hk
    if "恒生指数" not in quotes and "^HSI" in quotes:
        quotes["恒生指数"] = quotes["^HSI"]
    ind = run("申万行业", industry_prices, {})
    sections = {}
    for key, fn in [
        ("value", valuation_section),
        ("bubble", bubbles),
        ("fund", fund_section),
        ("pulse", pulse),
        ("china", china),
        ("sector", sector),
        ("world", world),
        ("risk", risk),
        ("news", news),
    ]:
        label = dict(NAV)[key]
        sections[key] = run(label, fn, sec(key, label, "<p>本期暂无可核实数据。</p>"))
    mod = run("风格模型", model, "<p>本期风格信号暂缺。</p>")
    sections["review"] = sec(
        "review",
        "模型信号与上期变化",
        mod
        + '<div class="digest">'
        + compare()
        + "".join("<p>" + "　".join(digest[i : i + 2]) + "</p>" for i in range(0, len(digest), 2))
        + "</div>",
    )
    nav = (
        '<nav><div class="wrap">' + "".join(f'<a href="#{k}">{v}</a>' for k, v in NAV) + "</div></nav>"
    )
    body = overview() + nav + '<main class="wrap">' + "".join(sections[k] for k, v in NAV)
    footer = "<footer><b>数据来源</b>　XYQuant 市场观察与策略跟踪、腾讯证券、新浪财经、中证指数、东方财富、上海黄金交易所、Yahoo Finance。"
    if "风格行情补充" in summary:
        footer += " 风格指数使用腾讯证券补充至 " + summary["风格行情补充"][-1] + "。"
    if gaps:
        footer += "<br>本期缺口　" + safe("、".join(gaps))
    footer += '<a href="#home">回到页首 ↑</a></footer></main>'
    script = (
        "const series="
        + js(series)
        + ";const valuation="
        + js(valuation)
        + ";const industries="
        + js(arr)
        + ";"
        + asset("charts.js")
    )
    output = f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>每日跨资产市场复盘｜{report}</title><style>{asset("report.css")}</style></head><body>{body}{footer}<script>{script}</script></body></html>'
    check(
        not any(
            t in output
            for t in (
                "Bearer ",
                "fac_",
                "XYQUANT_API_KEY",
                "股债性价比3.0",
                "股债性价比4.0",
                "我们的观点",
            )
        ),
        "content",
    )
    check(output.count("<section ") == 10, "modules")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    out = args.output_dir / ("每日跨资产市场复盘_" + report + ".html")
    if out.exists():
        out = out.with_name(out.stem + "_" + dt.datetime.now().strftime("%H%M%S%f") + ".html")
    summary["gaps"] = list(dict.fromkeys(gaps))
    (folder / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), "utf8")
    out.write_text(output, "utf8")
    print(out.resolve(), "缺口", gaps)


if __name__ == "__main__":
    main()
