"""Offline HTML views over the phased report's redacted tables."""

from html import escape
from itertools import islice

from ..reporting import _display, _html_table, _table_rows


_MAX_PREVIEW = 50
_MAX_FEATURES = 64
_MAX_GROUPS = 24
_MAX_PAIRS = 24
_MISSING = "<p class='missing'>暂无可用读数，完整候选状态见底稿。</p>"
_DIRECTION = {"high": "高值组", "middle": "中间组", "low": "低值组"}
_STYLE = """
body{max-width:84rem;margin:2rem auto;padding:0 1rem;background:#f0f4f4;color:#162a2d;font:15px/1.55 system-ui,sans-serif}
header,section{background:white;padding:1.25rem;margin:1rem 0;border:1px solid #c4d2d2;border-radius:.5rem}
a{color:#086368;margin-right:1rem}section,details,.chart{overflow:auto}summary{cursor:pointer;margin:.6rem 0}
table{border-collapse:collapse;margin:.7rem 0;text-align:right;font-variant-numeric:tabular-nums}
td,th{padding:.35rem .6rem;border:1px solid #d7e2e1;white-space:nowrap}
thead th,tbody th{background:#edf4f4}th:first-child,td:first-child{text-align:left}
.missing,.note{color:#505e5e}.unavailable{background:#edf0f0;color:#606969}
.reading{color:#172829}.rank-track{min-width:10rem;background:linear-gradient(90deg,transparent 49.7%,#607475 49.7%,#607475 50.3%,transparent 50.3%);position:relative}
.rank-track span{position:absolute;height:.65rem;top:.6rem}
"""


def _iter_records(table, columns):
    if table is None or not set(columns).issubset(table["columns"]):
        return
    indexes = [table["columns"].index(column) for column in columns]
    for row in table["rows"]:
        yield tuple(row[index] for index in indexes)


def _records(table, columns, limit):
    return list(islice(_iter_records(table, columns), limit))


def _rank_chart(table):
    points = _records(table, ("feature", "rank", "mean_excess_return"), _MAX_FEATURES)
    if not points or all(value is None for _, _, value in points):
        return _MISSING
    scale = max((abs(value) for _, _, value in points if type(value) in (float, int)), default=0) or 1
    rows = []
    for feature, rank, value in points:
        bar = ""
        if type(value) in (float, int):
            width = abs(value) / scale * 50
            left = 50 - width if value < 0 else 50
            color = "#a34330" if value < 0 else "#087b7c"
            bar = f"<span style='left:{left:.4f}%;width:{width:.4f}%;background:{color}'></span>"
        rows.append(
            f"<tr><th scope='row'>{escape(_display(feature))}</th><td>{escape(_display(rank))}</td>"
            f"<td>{escape(_display(value))}</td><td class='rank-track'>{bar}</td></tr>"
        )
    return (
        "<table><thead><tr><th>特征</th><th>排名</th><th>平均超额收益</th>"
        "<th>零值居中</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
    )


def _heatmap(row_labels, col_labels, values, metric, *, scale=None):
    if not row_labels or not col_labels:
        return _MISSING
    if scale is None:
        scale = max((abs(value) for value in values.values() if type(value) in (int, float)), default=0) or 1
    headers = "".join(f"<th scope='col'>{escape(_display(label))}</th>" for label in col_labels)
    rows = []
    for label in row_labels:
        cells = []
        for column in col_labels:
            value = values.get((label, column))
            if type(value) in (int, float):
                red, green, blue = (229, 139, 112) if value < 0 else (97, 182, 178)
                alpha = min(1, abs(value) / scale)
                cells.append(
                    f"<td class='reading' style='background:rgba({red},{green},{blue},{alpha:.4f})'>"
                    f"{escape(_display(value))}</td>"
                )
            else:
                cells.append("<td class='unavailable' aria-label='缺失'></td>")
        rows.append(f"<tr><th scope='row'>{escape(_display(label))}</th>{''.join(cells)}</tr>")
    return (
        f"<div class='chart'><table aria-label='{escape(metric)}'><thead><tr><th>{escape(metric)}</th>"
        f"{headers}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
    )


def _group_charts(tables):
    values_fields = ("mean_excess_return", "mean_return", "positive_return_rate", "relative_win_rate")
    if "report_group_overview" in tables:
        table = tables["report_group_overview"]
        values_fields = ("excess_return", "mean_return", "win_rate", "relative_win_rate")
    else:
        table = tables.get("single_summary")
    features = {}
    cells = {}
    for feature, group, *values in _iter_records(table, ("feature", "group", *values_fields)):
        if len(features) < _MAX_FEATURES:
            features.setdefault(feature)
        if feature in features and type(group) is int and 1 <= group <= _MAX_GROUPS:
            cells[feature, group] = values
    groups = sorted({group for _, group in cells})
    for index, title in enumerate((
        "分组超额收益热力图", "分组未来收益热力图", "分组绝对收益胜率热力图", "分组相对收益胜率热力图",
    )):
        values = {key: metrics[index] for key, metrics in cells.items()}
        yield f"<h3>{title}</h3>"
        yield _heatmap(features, groups, values, "组别", scale=1 if index >= 2 else None)


def _correlation_chart(table, features):
    labels = dict.fromkeys(features)
    values = {}
    for first, second, value in _iter_records(table, ("feature_a", "feature_b", "rank_correlation")):
        for item in (first, second):
            if len(labels) < _MAX_FEATURES:
                labels.setdefault(item)
        if first in labels and second in labels:
            values[first, second] = values[second, first] = value
    return _heatmap(labels, labels, values, "秩相关", scale=1) if values else _MISSING


def _pair_charts(tables):
    keys = ("feature_a", "feature_b", "group_a", "group_b")
    rows = _records(tables.get("pair_summary"), (*keys, "mean_excess_return"), _MAX_PAIRS * 9)
    if not rows:
        rows = _records(tables.get("report_pair_overview"), (*keys, "excess_return"), _MAX_PAIRS * 9)
    if not rows:
        yield _MISSING
        return
    by_pair = {}
    for first, second, row, col, value in rows:
        by_pair.setdefault((first, second), {})[(row, col)] = value
    for (first, second), matrix in islice(by_pair.items(), _MAX_PAIRS):
        yield f"<h4>{escape(_display(first))} × {escape(_display(second))}</h4>"
        yield _heatmap(range(1, 4), range(1, 4), matrix, "交叉组超额收益")


def _core_charts(stream, data, tables):
    ranking = tables.get("ranking")
    features = [feature for (feature,) in _records(ranking, ("feature",), _MAX_FEATURES)]
    stream.write("<h3>收益改善排行</h3>")
    stream.write(_rank_chart(ranking))
    direction = [
        (feature, _DIRECTION.get(side, side), status)
        for feature, side, status in _records(ranking, ("feature", "direction", "status"), _MAX_FEATURES)
    ]
    stream.write("<h3>方向与有效状态</h3>")
    stream.write(_html_table([("特征", "方向", "状态"), *direction]) if direction else _MISSING)
    config = data["manifest"].get("config", {})
    stream.writelines(_group_charts(tables))
    stream.write("<h3>特征相关矩阵</h3><p class='note'>并列排序和有效样本口径见相关性底稿，未计算的单元格留空。</p>")
    stream.write(_correlation_chart(tables.get("correlations"), features))
    if "pair_daily" in tables or config.get("interaction", {}).get("enabled"):
        stream.write("<h3>双特征超额收益热力图</h3>")
        stream.writelines(_pair_charts(tables))


def write_html(path, data):
    tables = {table["name"]: table for table in data["tables"]}
    with path.open("w", encoding="utf-8") as stream:
        stream.write(
            "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<meta http-equiv='Content-Security-Policy' content=\"default-src 'none'; style-src 'unsafe-inline'\">"
            f"<title>条件池特征探索</title><style>{_STYLE}</style></head><body>"
            "<header><h1>条件池特征探索</h1>"
            "<p><a href='report.xlsx'>Excel 底稿</a><a href='report.json'>JSON</a>"
            "<a href='summary.csv'>摘要 CSV</a><a href='tables.csv'>表索引 CSV</a></p>"
            f"<p class='note'>{escape(data['detail_scope'])}。网页图表最多显示 {_MAX_FEATURES} 项特征、"
            f"{_MAX_GROUPS} 个单特征分组和 {_MAX_PAIRS} 对双特征。表格预览最多显示 {_MAX_PREVIEW} 行。"
            "底稿含完整记录。图中收益和胜率使用小数。热力图蓝绿色表示正值，红色表示负值，灰色空格表示缺失。</p></header>"
        )
        for section, entries in data["sections"].items():
            stream.write(f"<section><h2>{escape(section)}</h2>")
            stream.write(_html_table([("字段", "值"), *entries]))
            if section == "核心结果":
                _core_charts(stream, data, tables)
            for table in tables.values():
                if table["section"] != section:
                    continue
                stream.write(
                    f"<details><summary>{escape(table['name'])}（{table['row_count']} 行）</summary>"
                    f"<a href='{table['csv']}'>下载 CSV</a>"
                )
                stream.write(_html_table(_table_rows({**table, "rows": islice(table["rows"], _MAX_PREVIEW)})))
                stream.write("</details>")
            stream.write("</section>")
        stream.write("</body></html>")
