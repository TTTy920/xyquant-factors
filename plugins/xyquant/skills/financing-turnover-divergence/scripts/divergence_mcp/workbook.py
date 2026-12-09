"""Build an analysis workbook without exposing the source data."""

from collections import Counter
from collections.abc import Iterable
from datetime import date
from io import BytesIO
from typing import Any

import xlsxwriter
from xlsxwriter.worksheet import Worksheet

from .queries import ASSET_CODES, STATE_LABELS, TOPIC_LABELS, get_backtest_summary


def _styles(book: xlsxwriter.Workbook) -> dict[str, Any]:
    base = {"font_name": "Microsoft YaHei", "font_size": 10, "valign": "vcenter"}
    options = {
        "body": {},
        "title": {"font_size": 14, "bold": True, "font_color": "#233B50", "bottom": 1, "bottom_color": "#D0D9E0"},
        "header": {"bold": True, "align": "center", "bg_color": "#F2F2F2", "font_color": "#233B50"},
        "note": {"italic": True, "font_color": "#51616E"},
        "wrap": {"text_wrap": True, "valign": "top"},
        "date": {"num_format": "yyyy-mm-dd"},
        "percentage": {"num_format": "0.00%;(0.00%);0.00%"},
        "points": {"num_format": "0.00;(0.00);0.00"},
        "count": {"num_format": "#,##0"},
        "p_value": {"num_format": "0.0000"},
    }
    return {key: book.add_format({**base, **style}) for key, style in options.items()}


def _sheet(
    book: xlsxwriter.Workbook, formats: dict[str, Any], name: str, title: str, widths: list[int]
) -> Worksheet:
    sheet = book.add_worksheet(name)
    sheet.hide_gridlines(2)
    sheet.set_landscape()
    sheet.fit_to_pages(1, 0)
    sheet.set_default_row(14)
    sheet.set_column(0, 0, 2)
    for col, width in enumerate(widths, 1):
        sheet.set_column(col, col, width, formats["body"])
    sheet.set_row(1, 24)
    sheet.write_row(1, 1, [title, *([""] * (len(widths) - 1))], formats["title"])
    sheet.write(2, 1, name, formats["body"])
    return sheet


def _write_notes(sheet: Worksheet, formats: dict[str, Any], notes: Iterable[str], start: int = 4) -> None:
    for row, note in enumerate(notes, start):
        sheet.write_string(row, 1, note, formats["note"])


def _table(
    sheet: Worksheet,
    formats: dict[str, Any],
    headers: list[str],
    rows: Iterable[list[Any]],
    *,
    header_row: int = 7,
    freeze_columns: int = 5,
    column_formats: dict[int, str] | None = None,
) -> None:
    sheet.set_row(header_row, 19)
    sheet.write_row(header_row, 1, headers, formats["header"])
    column_formats = column_formats or {}
    last = header_row
    for row, values in enumerate(rows, header_row + 1):
        last = row
        for i, value in enumerate(values):
            if value is None:
                continue
            style = column_formats.get(i, "body")
            cell_format = formats[style]
            if style == "date":
                sheet.write_datetime(row, i + 1, date.fromisoformat(value), cell_format)
            else:
                sheet.write(row, i + 1, value, cell_format)
    sheet.freeze_panes(header_row + 1, freeze_columns)
    sheet.autofilter(header_row, 1, last, len(headers))
    sheet.repeat_rows(header_row, header_row)


def _comparison_rows(snapshot: dict[str, Any], assets: dict[str, str]) -> Iterable[list[Any]]:
    panel = snapshot["panel"]
    comparisons = [
        (topic, topic, assets[left], assets[right]) for topic, (left, right) in ASSET_CODES.items()
    ]
    comparisons.extend((name, "industry", name, assets["000985"]) for name in panel["industries"])
    for state in panel["states"]:
        for days in panel["windows"]:
            for key, topic, left, right in comparisons:
                left_mean, right_mean, spread_mean, left_median, right_median, spread_median, n = (
                    panel["panels"][state][str(days)][key]
                )
                yield [
                    STATE_LABELS[state], days, TOPIC_LABELS[topic], left, right, n,
                    _excel_percent(left_mean), _excel_percent(right_mean), spread_mean,
                    _excel_percent(left_median), _excel_percent(right_median), spread_median,
                ]


def _excel_percent(value: float | None) -> float | None:
    return None if value is None else value / 100


def _spread_points(left: float | None, right: float | None) -> float | None:
    return None if left is None or right is None else 100 * (left - right)


def _performance_headers(assets: dict[str, str]) -> list[str]:
    headers = []
    for topic, (left, right) in ASSET_CODES.items():
        headers.extend([assets[left], assets[right], f"{TOPIC_LABELS[topic]}差（百分点）"])
    return [*headers, assets["000985"]]


def _performance_values(returns: list[float | None]) -> list[float | None]:
    values = []
    for i in range(0, 6, 2):
        left, right = returns[i:i + 2]
        values.extend([left, right, _spread_points(left, right)])
    return [*values, returns[6]]


def _episode_rows(detail: dict[str, Any], sectors: list[str]) -> Iterable[list[Any]]:
    for row in detail["episodes"]:
        info = row[:10]
        returns = row[10:]
        sector_returns = returns[7:]
        available = [(name, value) for name, value in zip(sectors, sector_returns, strict=True) if value is not None]
        if available:
            leader_return = max(value for _, value in available)
            names = [name for name, value in available if (leader_return - value) * 100 < 0.005]
            leader = names[0] if len(names) == 1 else "、".join(names) + "并列第一"
            extra = _spread_points(leader_return, returns[6])
        else:
            leader, extra = None, None
        yield [*info, *_performance_values(returns), leader, extra, len(available), *sector_returns]


def _forward_rows(detail: dict[str, Any]) -> Iterable[list[Any]]:
    for row in detail["forward"]:
        returns = row[8:]
        yield [*row[:8], *_performance_values(returns), *returns[7:]]


def _test_rows(snapshot: dict[str, Any], assets: dict[str, str]) -> Iterable[list[Any]]:
    tests = snapshot["panel"]["effects"]
    for test in tests["tests"]:
        panel = test["panel"]
        if panel in ASSET_CODES:
            left, right = ASSET_CODES[panel]
            topic, pair_left, pair_right = TOPIC_LABELS[panel], assets[left], assets[right]
        else:
            topic, pair_left, pair_right = TOPIC_LABELS["industry"], panel, assets["000985"]
        yield [
            STATE_LABELS[test["state"]], test["days"], topic, pair_left, pair_right, test["eventN"],
            test["controlN"], test["eventMean"], test["controlMean"], test["effect"], test["low"],
            test["high"], test["lag"], test["p"], test["pAdjusted"], test["pOverall"],
            "达到阈值" if test["pAdjusted"] < tests["alpha"] else "未达到阈值",
        ]


def _performance_formats(start: int) -> dict[int, str]:
    formats = {start + offset: "percentage" for offset in range(10)}
    for offset in (2, 5, 8):
        formats[start + offset] = "points"
    return formats


def _overview(book: xlsxwriter.Workbook, formats: dict[str, Any], snapshot: dict[str, Any]) -> None:
    sheet = _sheet(book, formats, "回测概览", "融资余额与沪深成交额背离回测", [22, 33, 33, 69])
    overview = get_backtest_summary(snapshot)
    start, end = snapshot["panel"]["dates"]
    _write_notes(sheet, formats, [
        f"确认日范围 {start} 至 {end}。数据版本 {snapshot['version']}。",
        "收益窗口为 1、3、5、10、20、40、60、120 个交易日。",
    ])
    sheet.write_row(6, 1, ["背离方向", "背离区间数", "背离交易日"], formats["header"])
    days: Counter[str] = Counter()
    for row in snapshot["detail"]["episodes"]:
        days[row[1]] += row[4]
    counts = overview["coverage"]["divergence_episodes"]
    for i, (direction, n) in enumerate(counts.items(), 7):
        label = STATE_LABELS[direction]
        sheet.write(i, 1, label, formats["body"])
        sheet.write_row(i, 2, [n, days[label]], formats["count"])
    sheet.write(9, 1, "合计", formats["body"])
    sheet.write_row(9, 2, [sum(counts.values()), sum(days.values())], formats["count"])
    sheet.write_row(12, 1, ["比较类别", STATE_LABELS["upDown"], STATE_LABELS["downUp"], "历史样本中的倾向"], formats["header"])
    examples = overview["historical_examples_vs_neutral"]
    for i, topic in enumerate(overview["sample_comparison_by_period"], 13):
        branches = topic["by_direction"]
        winners = [
            "\n".join(f"{row['period']} {row['result']}" for row in branches[key])
            for key in ("upDown", "downUp")
        ]
        heading = "非银金融减中证全指" if topic["topic"] == "industry" else topic["label"]
        effects: dict[str, list[str]] = {}
        for row in examples:
            if row["comparison"] != heading:
                continue
            effects.setdefault(row["state"], []).append(f"{row['days']} 日 {row['change_vs_neutral_pp']:+.2f}")
        prefix = heading if topic["topic"] == "industry" else ""
        sentences = [
            f"{STATE_LABELS[state]}后，{prefix}相对未背离组的变化为{'、'.join(values)} 个百分点。"
            for state, values in effects.items()
        ]
        sheet.set_row(i, 68)
        sheet.write(i, 1, topic["label"], formats["body"])
        sheet.write_row(i, 2, [*winners, "".join(sentences)], formats["wrap"])
    _write_notes(sheet, formats, [
        "短期为 1、3、5、10 日，中期为 20、40、60 日，较长期为 120 日。",
        "按窗口比较平均收益。收益差显示为 0.00 个百分点时记为持平或并列。",
        "行业领先方采用各方向、各窗口全部行业与中证全指的共同样本。",
    ], start=18)
    sheet.write_row(22, 1, ["工作表", "主要内容"], formats["header"])
    for i, item in enumerate([
        ["面板统计", "四种状态和八个窗口的配对收益统计"],
        ["背离区间", "每段起止日与各资产、行业的期间收益"],
        ["确认后收益", "首次确认后的八个收益窗口"],
        ["显著性检验", "相对未发生背离组的检验"],
    ], 23):
        sheet.write_row(i, 1, item, formats["body"])


def export_workbook(snapshot: dict[str, Any]) -> bytes:
    """Render a XLSX analysis snapshot in memory."""
    output = BytesIO()
    detail = snapshot["detail"]
    assets = {asset["code"]: asset["name"] for asset in detail["assetColumns"]}
    sectors = [asset["name"] for asset in detail["assetColumns"][7:]]
    sector_widths = [max(13, len(name) * 2 + 4) for name in sectors]
    performance_headers = _performance_headers(assets)
    performance_widths = [20, 26, 22, 16, 16, 22, 16, 16, 23, 18]
    with xlsxwriter.Workbook(output, {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False}) as book:
        formats = _styles(book)
        _overview(book, formats, snapshot)

        sheet = _sheet(book, formats, "面板统计", "面板收益统计", [24, 15, 17, 24, 24, 14, 15, 15, 17, 17, 17, 20])
        _write_notes(sheet, formats, [
            "左右收益按百分比列示。收益差单位为百分点，先逐样本计算左侧减右侧，再取均值和中位数。",
            "背离组每段只取首次确认。未背离和全局按日统计，全局包括持续背离日。",
        ])
        _table(sheet, formats, [
            "市场状态", "窗口（日）", "比较类别", "左侧指数", "右侧指数", "配对样本",
            "左侧均值", "右侧均值", "收益差均值", "左侧中位数", "右侧中位数", "收益差中位数",
        ], _comparison_rows(snapshot, assets), column_formats={
            1: "count", 5: "count", 6: "percentage", 7: "percentage", 8: "points",
            9: "percentage", 10: "percentage", 11: "points",
        })

        sheet = _sheet(book, formats, "背离区间", "背离区间及期间指数收益", [
            16, 24, 16, 16, 17, 16, 16, 25, 20, 20, *performance_widths, 26, 24, 19, *sector_widths,
        ])
        _write_notes(sheet, formats, [
            "连续交易日出现同方向背离时合为一段，信号确认在观察日的下一交易日。",
            "期间收益从观察起日前一交易日收盘算到观察止日收盘。行情缺失留空。",
            "行业列为绝对收益。领跑行业按该区间有完整行情的行业排列，超额以中证全指为基准。",
        ])
        _table(sheet, formats, [
            "区间编号", "背离方向", "观察起日", "观察止日", "持续交易日", "首次确认日", "末次确认日", "区间状态",
            "收益起点收盘", "收益终点收盘", *performance_headers, "领跑行业", "领跑超额（百分点）", "有行情行业数",
            *sectors,
        ], _episode_rows(detail, sectors), freeze_columns=6, column_formats={
            **{i: "date" for i in (2, 3, 5, 6, 8, 9)}, 4: "count", **_performance_formats(10),
            21: "points", 22: "count", **{23 + i: "percentage" for i in range(len(sectors))},
        })

        sheet = _sheet(book, formats, "确认后收益", "首次确认后的分窗口指数收益", [
            16, 24, 17, 15, 20, 20, 20, 20, *performance_widths, *sector_widths,
        ])
        _write_notes(sheet, formats, [
            "股票内部从首次确认日开盘起算，确认日计为第 1 日。股债从确认日共同收盘起算。",
            "区间尚未走完或行情缺失时留空。只有配对收益齐全时才计算差值。",
        ])
        _table(sheet, formats, [
            "区间编号", "背离方向", "首个观察日", "窗口（日）", "股票起日开盘", "股票止日收盘",
            "股债起日收盘", "股债止日收盘", *performance_headers, *sectors,
        ], _forward_rows(detail), column_formats={
            **{i: "date" for i in (2, 4, 5, 6, 7)}, 3: "count", **_performance_formats(8),
            **{18 + i: "percentage" for i in range(len(sectors))},
        })

        sheet = _sheet(book, formats, "显著性检验", "相对未背离组的收益差检验", [
            24, 15, 17, 24, 24, 15, 15, 20, 22, 15, 16, 16, 17, 14, 18, 18, 17,
        ])
        _write_notes(sheet, formats, [
            "相对收益及置信区间均以百分点计。收益窗口重叠用 Newey–West 标准误处理。",
            "板块 p 值在各板块内以 Holm 法校正，31 个行业一同校正。",
        ])
        _table(sheet, formats, [
            "背离方向", "窗口（日）", "比较类别", "左侧指数", "右侧指数", "背离样本", "对照样本", "背离组收益差",
            "未背离组收益差", "两组差值", "95% 区间下限", "95% 区间上限", "HAC 滞后（日）", "原始 p 值",
            "板块校正 p 值", "全体校正 p 值", "板块显著性",
        ], _test_rows(snapshot, assets), column_formats={
            **{i: "count" for i in (1, 5, 6, 12)}, **{i: "points" for i in range(7, 12)},
            **{i: "p_value" for i in (13, 14, 15)},
        })
    return output.getvalue()
