"""Export a local, self-contained dashboard and a filtered Excel workbook."""

import json
import math
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import xlsxwriter


VIEWS = (
    {"id": "credit", "label": "股债", "left": "股票", "right": "债券"},
    {"id": "scale", "label": "大小盘", "left": "沪深300", "right": "中证2000"},
    {"id": "style", "label": "价值与成长", "left": "国证价值", "right": "国证成长"},
    {"id": "industry", "label": "申万行业", "left": "申万一级行业", "right": "中证全指"},
)
BENCHMARKS = (
    ("H00985", "中证全指全收益"), ("CBA00101", "中债新综合财富"),
    ("000300", "沪深300"), ("932000", "中证2000"),
    ("399371", "国证价值"), ("399370", "国证成长"), ("000985", "中证全指"),
)
SHORT_LABELS = {
    "upDown": "A升、B降", "downUp": "A降、B升", "neutral": "未背离", "global": "全局",
}
FREQUENCY = {"daily": ("日度", "个交易日"), "weekly": ("周度", "周"), "monthly": ("月度", "个月")}
TEMPLATE = Path(__file__).with_name("dashboard.html")


def _available(value):
    return isinstance(value, (int, float)) and math.isfinite(value)


def _group_windows(windows):
    return (
        ("短期", [days for days in windows if days <= 10]),
        ("中期", [days for days in windows if 10 < days <= 60]),
        ("较长期", [days for days in windows if days > 60]),
    )


def _pair_labels(meta):
    a = meta["indicator_a"]["name"]
    b = meta["indicator_b"]["name"]
    return a, b, {
        "upDown": f"{a}升、{b}降",
        "downUp": f"{a}降、{b}升",
        "neutral": "未发生背离",
        "global": "全局",
    }


def _method(meta, windows):
    a, b, _ = _pair_labels(meta)
    frequency, unit = FREQUENCY[meta["frequency"]]
    spans = "，".join(
        f"{period} {'、'.join(map(str, values))} 日"
        for period, values in _group_windows(windows) if values
    )
    source = "（客户上传）" if meta.get("source_mode") == "uploads" else ""
    method = [
        ("指标", f"A 为{a}，B 为{b}。{source}"),
        ("判定", f"按{frequency}对齐。比较两条 {meta['sma']} {unit}简单均线与上一期的方向，一升一降记为背离。"),
        ("确认", "两项数据可用后按最早可执行的交易日确认。同方向连续背离按段划分，统计取每段首次确认。"),
        ("收益窗口", f"{spans}。股债用确认日收盘到之后第 N 个交易日收盘。其他指数用确认日开盘到第 N 日收盘。"),
        ("统计", "使用两侧有完整行情的共同样本。收益差先逐样本计算，再求均值和中位数。"),
    ]
    if source:
        note_a = meta["indicator_a"]["availability_note"]
        note_b = meta["indicator_b"]["availability_note"]
        method.insert(2, ("可用时间", f"A {note_a}。B {note_b}。"))
    return method


def _spread_row(result, state, days, key):
    return result["panels"][state][str(days)].get(key, ())


def _spread(result, state, days, key):
    row = _spread_row(result, state, days, key)
    return row[2] if len(row) > 2 else None


def _industry_leaders(result, state, days):
    records = result.get("summary", {}).get("industryLeaders", {}).get(state, {})
    entry = records.get(str(days), {})
    return entry.get("names", [])


def _winner(result, view, state, days):
    if view["id"] == "industry":
        leaders = _industry_leaders(result, state, days)
        if leaders:
            return "、".join(leaders) + ("并列第一" if len(leaders) > 1 else "")
        return None
    spread = _spread(result, state, days, view["id"])
    if not _available(spread):
        return None
    if abs(spread) < 0.005:
        return "持平"
    return view["left"] if spread > 0 else view["right"]


def _period_result(result, view, state, windows):
    winners = {_winner(result, view, state, days) for days in windows}
    available = winners - {None}
    if not available:
        return "样本不足" if windows else "—"
    if len(available) == 1:
        verdict = next(iter(available))
    elif view["id"] == "industry":
        verdict = "领先行业不同"
    elif len(available) == 2 and "持平" in available:
        verdict = f"{next(iter(available - {'持平'}))}占优（部分窗口持平）"
    else:
        verdict = "方向不一致"
    return f"{verdict}（部分窗口样本不足）" if None in winners else verdict


def _narrative(result, view):
    candidates = [windows[-1] for _, windows in _group_windows(result["windows"]) if windows]
    texts = []
    for state in ("upDown", "downUp"):
        comparisons = []
        for days in candidates:
            key = view["id"]
            if key == "industry":
                leaders = _industry_leaders(result, state, days)
                if not leaders:
                    continue
                key = leaders[0]
            observed = _spread(result, state, days, key)
            reference = _spread(result, "neutral", days, key)
            if _available(observed) and _available(reference):
                change = observed - reference
                if view["id"] == "industry":
                    detail = f"{key} {change:+.2f}"
                elif abs(change) < 0.005:
                    detail = "变化为 0.00"
                else:
                    side = view["left"] if change > 0 else view["right"]
                    detail = f"相对向{side}偏移（{change:+.2f}）"
                comparisons.append(f"{days} 日{detail}")
        if comparisons:
            texts.append(f"{SHORT_LABELS[state]}后{'、'.join(comparisons)}")
    if not texts:
        return "与未背离组对比的样本不足。"
    return f"相对未背离组的收益差变化（百分点） {'。'.join(texts)}。"


def _presentation(result, meta):
    a, b, labels = _pair_labels(meta)
    coverage = result["coverage"]
    sample_range = "无有效确认样本"
    if coverage["eligible_periods"]:
        first, last = coverage["first_confirmation"], coverage["last_confirmation"]
        sample_range = f"有效确认期 {first} 至 {last}（{coverage['eligible_periods']:,} 期）"
    summary = [
        {
            "label": view["label"],
            **{
                state: [[period, _period_result(result, view, state, windows)]
                        for period, windows in _group_windows(result["windows"])]
                for state in ("upDown", "downUp")
            },
            "narrative": _narrative(result, view),
        }
        for view in VIEWS
    ]
    return {
        "title": f"{a}与{b}背离回测",
        "sample_range": sample_range,
        "method": _method(meta, result["windows"]),
        "views": VIEWS,
        "labels": labels,
        "short_labels": SHORT_LABELS,
        "summary": summary,
        **{key: result[key] for key in ("dates", "windows", "states", "panels", "industries")},
    }


def _styles(book):
    common = {"font_name": "Microsoft YaHei", "font_size": 10, "valign": "vcenter"}
    specs = {
        "base": {},
        "heading": {"bold": True, "font_color": "#233B50", "bg_color": "#EEF1F4", "text_wrap": True},
        "title": {"font_size": 14, "bold": True, "font_color": "#233B50", "bottom": 1, "bottom_color": "#D0D9E0"},
        "paragraph": {"text_wrap": True, "valign": "top"},
        "number": {"num_format": "0.00;(0.00);0.00"},
        "percent": {"num_format": "0.00%;(0.00%);0.00%"},
        "date": {"num_format": "yyyy-mm-dd"},
    }
    return {name: book.add_format({**common, **options}) for name, options in specs.items()}


def _start_sheet(book, style, name, title, widths):
    page = book.add_worksheet(name)
    page.hide_gridlines(2)
    page.set_landscape()
    page.fit_to_pages(1, 0)
    page.set_default_row(14)
    page.set_column(0, 0, 2)
    for index, width in enumerate(widths, 1):
        page.set_column(index, index, width, style["base"])
    page.set_row(1, 25)
    page.write_string(1, 1, title, style["title"])
    for index in range(2, len(widths) + 1):
        page.write_blank(1, index, None, style["title"])
    return page


def _table(sheet, style, headers, rows, *, header=3, formats=None, freeze=4):
    sheet.set_row(header, 30)
    sheet.write_row(header, 1, headers, style["heading"])
    formats = formats or {}
    last = header
    for last, row in enumerate(rows, header + 1):
        for index, value in enumerate(row):
            if value is None:
                continue
            fmt = formats.get(index, "base")
            if fmt == "date":
                sheet.write_datetime(last, index + 1, date.fromisoformat(str(value)[:10]), style[fmt])
            else:
                sheet.write(last, index + 1, value, style[fmt])
    sheet.freeze_panes(header + 1, freeze)
    sheet.autofilter(header, 1, last, len(headers))
    sheet.repeat_rows(header, header)


def _write_overview(book, style, report):
    page = _start_sheet(book, style, "回测概览", report["title"], [15, 36, 36, 62])
    page.merge_range(3, 1, 3, 4, "回测区间 " + " 至 ".join(report["dates"]), style["base"])
    page.merge_range(4, 1, 4, 4, report["sample_range"], style["base"])
    for row, (label, text) in enumerate(report["method"], 5):
        page.set_row(row, 33)
        page.write_string(row, 1, label, style["heading"])
        page.merge_range(row, 2, row, 4, text, style["paragraph"])
    page.set_row(12, 26)
    page.write_row(12, 1, ["比较", report["labels"]["upDown"], report["labels"]["downUp"], "历史样本中的倾向"], style["heading"])
    for row, item in enumerate(report["summary"], 13):
        page.set_row(row, 61)
        winners = ["\n".join(f"{period}  {leader}" for period, leader in item[st]) for st in ("upDown", "downUp")]
        page.write_row(row, 1, [item["label"], *winners, item["narrative"]], style["paragraph"])
    page.freeze_panes(4, 1)


def _statistics_rows(result, labels):
    for state in result["states"]:
        for days in result["windows"]:
            for view in VIEWS:
                if view["id"] == "industry":
                    pairs = [(sector, sector, "中证全指") for sector in result["industries"]]
                else:
                    pairs = [(view["id"], view["left"], view["right"])]
                for key, left, right in pairs:
                    statistics = list(_spread_row(result, state, days, key)) or [None] * 6 + [0]
                    for index in (0, 1, 3, 4):
                        if _available(statistics[index]):
                            statistics[index] /= 100
                    yield [labels[state], days, view["label"], left, right, *statistics]


def _write_statistics(book, style, result, labels):
    state_width = min(55, max(31, max(map(len, labels.values())) * 2 + 3))
    page = _start_sheet(book, style, "收益统计", "收益统计", [state_width, 12, 16, 17, 17, 15, 15, 22, 15, 15, 22, 12])
    headers = [
        "市场状态", "收益窗口（日）", "板块", "左侧", "右侧",
        "左侧均值", "右侧均值", "收益差均值（百分点）",
        "左侧中位数", "右侧中位数", "收益差中位数（百分点）", "配对样本",
    ]
    formats = {index: "percent" for index in (5, 6, 8, 9)} | {7: "number", 10: "number"}
    _table(page, style, headers, _statistics_rows(result, labels), formats=formats)


def _difference(left, right):
    return left - right if _available(left) and _available(right) else None


def _return_headers(assets):
    return [
        assets["H00985"], assets["CBA00101"], "股债差（百分点）",
        assets["000300"], assets["932000"], "大小盘差（百分点）",
        assets["399371"], assets["399370"], "价值成长差（百分点）", assets["000985"],
    ]


def _return_values(returns, sector_codes):
    cells = []
    for left, right in (("H00985", "CBA00101"), ("000300", "932000"), ("399371", "399370")):
        a, b = returns.get(left), returns.get(right)
        cells.extend([a / 100 if _available(a) else None, b / 100 if _available(b) else None, _difference(a, b)])
    for code in ["000985", *sector_codes]:
        value = returns.get(code)
        cells.append(value / 100 if _available(value) else None)
    return cells


def _return_formats(start, n_sectors):
    result = {start + index: "percent" for index in range(10 + n_sectors)}
    result.update({start + index: "number" for index in (2, 5, 8)})
    return result


def _episode_data(episodes, labels, sector_codes):
    for item in episodes:
        returns = item["interval_returns"]
        yield [
            item["episode_id"], labels[item["state"]], item["period_start"], item["period_end"],
            item["confirmation_start"], item["confirmation_end"], item["period_count"],
            "样本内未见结束" if item["status"] == "ongoing" else "已结束",
            item["interval_start"], item["interval_end"], *_return_values(returns, sector_codes),
        ]


def _forward_data(episodes, labels, sector_codes):
    for item in episodes:
        for record in item["forward"]:
            yield [
                item["episode_id"], labels[item["state"]], record["window"],
                record["stock_start"], record["stock_end"], record["credit_start"], record["credit_end"],
                *_return_values(record["returns"], sector_codes),
            ]


def _write_episodes(book, style, result, labels):
    assets = result["assets"]
    sector_codes = [code for code in assets if code not in dict(BENCHMARKS)]
    headers = [*_return_headers(assets), *(assets[code] for code in sector_codes)]
    widths = [23, 25, 19, 15, 15, 19, 15, 15, 21, 18, *([15] * len(sector_codes))]
    state_width = min(55, max(31, max(map(len, labels.values())) * 2 + 3))
    episodes = result["episodes"]
    interval = _start_sheet(
        book, style, "背离区间", "背离区间及同期收益", [15, state_width, 15, 15, 15, 15, 12, 19, 16, 16, *widths],
    )
    interval.write_string(3, 1, "同期收益按观察区间前一交易日收盘至区间末日可用收盘计算。空白表示缺少完整行情。", style["base"])
    _table(
        interval, style,
        ["区间编号", "背离方向", "观察开始", "观察结束", "首次确认", "末次确认", "观察期数", "状态", "同期起点收盘", "同期终点收盘", *headers],
        _episode_data(episodes, labels, sector_codes),
        header=5, formats=_return_formats(10, len(sector_codes)) | {i: "date" for i in (2, 3, 4, 5, 8, 9)},
    )
    forward = _start_sheet(
        book, style, "确认后收益", "首次确认后的分窗口收益", [15, state_width, 12, 16, 16, 16, 16, *widths],
    )
    forward.write_string(3, 1, "股票起点为确认日开盘，股债起点为确认日共同收盘。空白表示行情缺失或窗口尚未结束。", style["base"])
    _table(
        forward, style,
        ["区间编号", "背离方向", "收益窗口（日）", "股票起点", "股票终点", "股债起点", "股债终点", *headers],
        _forward_data(episodes, labels, sector_codes),
        header=5, formats=_return_formats(7, len(sector_codes)) | {i: "date" for i in (3, 4, 5, 6)},
    )


def export_reports(result, meta, output_dir):
    """Write dashboard.html and workbook.xlsx, then return their paths."""
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    presentation = _presentation(result, meta)
    payload = json.dumps(presentation, ensure_ascii=False, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
    with TemporaryDirectory(dir=output) as directory:
        temp = Path(directory)
        html, excel = temp / "dashboard.html", temp / "workbook.xlsx"
        html.write_text(TEMPLATE.read_text(encoding="utf-8").replace("@@REPORT_DATA@@", payload), encoding="utf-8")
        with xlsxwriter.Workbook(excel, {"strings_to_formulas": False, "strings_to_urls": False}) as book:
            style = _styles(book)
            _write_overview(book, style, presentation)
            _write_statistics(book, style, result, presentation["labels"])
            _write_episodes(book, style, result, presentation["labels"])
        final_html = html.replace(output / html.name)
        final_excel = excel.replace(output / excel.name)
    return final_html, final_excel
