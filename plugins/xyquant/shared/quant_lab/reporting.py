"""Publish a self-contained local bundle from an experiment result."""

from contextlib import closing
import csv
import html
from itertools import islice
import json
import math
import re
import tempfile
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

import pandas as pd

if __package__ == "quant_lab":
    from report_json_stream import ReportBudget, ReportRows, guard_string_length, write_report_json
else:
    from ..report_json_stream import ReportBudget, ReportRows, guard_string_length, write_report_json


_SENSITIVE = re.compile(
    r"(?:^|[^a-z])(?:authorization|bearer|token|api[_ -]?key|password|passwd|"
    r"secret|cookie|credential|(?:download[_ -]?)?url|(?:source[_ -]?)?path|account[_ -]?id)"
    r"(?:$|[^a-z])|凭据|口令|密钥|下载链接",
    re.I,
)
_PRIVATE = re.compile(
    r"(?:^|[^a-z])(?:(?:stock|treated|control)[_ -]?codes?|codes?|security[_ -]?(?:codes?|ids?|names?)|ticker[s]?|"
    r"holdings?|positions?|selections?|watchlist|portfolio[_ -]?id)(?:$|[^a-z])"
    r"|股票代码|证券代码|持仓|自选",
    re.I,
)
_URL = re.compile(r"(?:https?|file)://[^\s<>\"']+", re.I)
_INLINE_CREDENTIAL = re.compile(
    r"\bbearer\s+[^\s,;]+|\b(?:api[_-]?key|token|password|secret|cookie|credential)"
    r"\s*[:=]\s*[^\s,;]+",
    re.I,
)
_LOCAL_PATH = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\)[^\r\n<>\"']+")
_SECURITY_CODE = re.compile(r"\b(?:\d{6}\.(?:SH|SZ|BJ)|(?:SH|SZ|BJ)\d{6})\b", re.I)
_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_NOTES = (
    "空白或 null 表示缺失值。请结合各表状态和警告判断失败、未成熟及无结果的原因。",
    "负数、负结果和样本外记录按引擎返回值展示。样本外结论须有明确 test 标记和冻结凭据。",
    "历史观察日期不能证明披露时间。报告的指标仅适用于所列样本、时点、成本及覆盖口径。",
)


def safe_text(value):
    """Scrub common URLs, absolute Windows paths and inline credential forms."""
    value = _INLINE_CREDENTIAL.sub("[已隐去]", value)
    value = _URL.sub("[链接已隐去]", value)
    return _ILLEGAL_XML.sub("\ufffd", _LOCAL_PATH.sub("[路径已隐去]", value))


_SAFE_METRIC_KEYS = frozenset({"missing_path_n"})


def _public_key(key, include_securities):
    if key in _SAFE_METRIC_KEYS:
        return True
    return not _SENSITIVE.search(key) and (include_securities or not _PRIVATE.search(key))


def _field_value(name, value, include_securities):
    # Several engine audit fields store JSON text in DataFrame cells.
    if isinstance(value, str) and str(name).endswith("_json"):
        guard_string_length(value)
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            pass
    return _json_value(value, include_securities)


def _json_value(value, include_securities):
    if isinstance(value, dict):
        return {
            _report_text(str(key), include_securities): _field_value(key, item, include_securities)
            for key, item in value.items()
            if _public_key(str(key), include_securities)
        }
    if isinstance(value, (list, tuple)):
        return [_json_value(item, include_securities) for item in value]
    if value is None or value is pd.NaT or value is pd.NA:
        return None
    if isinstance(value, str):
        return _report_text(value, include_securities)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if hasattr(value, "item"):
        return _json_value(value.item(), include_securities)
    return _report_text(str(value), include_securities)


def _report_text(value, include_securities):
    guard_string_length(value)
    value = safe_text(value)
    return value if include_securities else _SECURITY_CODE.sub("[证券代码已隐去]", value)


def _tables(tables, include_securities, spool):
    budget = ReportBudget()
    clean_text = lru_cache(maxsize=1024)(_report_text)

    def project(column, value, parse_json):
        kind = type(value)
        if kind is str and not parse_json and len(value) <= 256:
            return clean_text(value, include_securities)
        if kind in (bool, int):
            return value
        if kind is float:
            return value if math.isfinite(value) else None
        return _field_value(column, value, include_securities)

    for number, (name, frame) in enumerate(tables.items()):
        if not isinstance(frame, pd.DataFrame):
            raise TypeError("报告表必须为 pandas DataFrame")
        if _SENSITIVE.search(name):
            continue
        if not frame.columns.is_unique:
            raise ValueError("报告表包含重复列名")
        columns = [column for column in frame if _public_key(str(column), include_securities)]
        # A result table with a private name may encode identifiers under generic column names.
        if not include_securities and _PRIVATE.search(name):
            columns = []
        conversions = [(column, str(column).endswith("_json")) for column in columns]
        cells = (
            [project(column, cell, parse_json) for (column, parse_json), cell in zip(conversions, row)]
            for row in zip(*(frame[column] for column in columns))
        )
        rows = ReportRows(spool / str(number), cells, budget)
        yield {
            "name": _report_text(name, include_securities),
            "columns": [_report_text(str(column), include_securities) for column in columns],
            "row_count": len(frame),
            "redacted_columns": len(frame.columns) - len(columns),
            "missing_cells": rows.missing_cells,
            "rows": rows,
        }


def _display(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _spreadsheet(value):
    if isinstance(value, (list, dict)):
        value = _display(value)
    if isinstance(value, str):
        # Check after leading whitespace and invisible format characters as well.
        stripped = value.lstrip(" \t\n\r\u00a0\ufeff\u200b\u200c\u200d\u2060")
        if value.startswith(("\t", "\r", "\n")) or stripped.startswith(("=", "+", "-", "@")):
            value = "'" + value
    return value


def _summary_rows(data):
    yield ("字段", "值")
    yield ("数据范围", data["detail_scope"])
    for name, value in data["summary"].items():
        yield (name, value)
    for warning in data["warnings"]:
        yield ("警告", warning)
    for note in _NOTES:
        yield ("局限", note)


def _index_rows(tables):
    yield ("表", "CSV", "Excel 工作表", "原始行数", "脱敏列数", "可见缺失单元格")
    for table in tables:
        yield tuple(table[key] for key in (
            "name", "csv", "sheet", "row_count", "redacted_columns", "missing_cells",
        ))


def _table_rows(table):
    if table["columns"]:
        yield table["columns"]
        yield from table["rows"]
    else:
        yield ("报告无可见列",)


def _chart_values(table):
    columns = sorted(
        enumerate(table["columns"]),
        key=lambda item: not re.search(r"return|spread|excess|effect|score|sharpe|auc|收益|得分", item[1], re.I),
    )
    preview = list(islice(table["rows"], 20))
    for index, column in columns:
        values = [
            (number, row[index]) for number, row in enumerate(preview, 1)
            if type(row[index]) in (int, float)
        ]
        if values:
            return column, values
    return "", []


def _chart_html(table):
    column, values = _chart_values(table)
    if not values:
        return ""
    scale = max(abs(value) for _, value in values) or 1
    bars = []
    for number, value in values:
        width = abs(value) / scale * 50
        offset = 50 - width if value < 0 else 50
        shade = "#a33f30" if value < 0 else "#226a7c"
        bars.append(
            f"<tr><th>{number}</th><td>{value}</td><td class='track'>"
            f"<span style='left:{offset:.3f}%;width:{width:.3f}%;background:{shade}'></span></td></tr>"
        )
    return (
        f"<h4>前 20 行 · {html.escape(column)}（红色为负，蓝色为正）</h4>"
        "<table><thead><tr><th>行</th><th>数值</th><th>以零为中线</th></tr></thead>"
        f"<tbody>{''.join(bars)}</tbody></table>"
    )


def _html_table(rows):
    rows = iter(rows)
    header = "".join(f"<th>{html.escape(_display(cell))}</th>" for cell in next(rows))
    body = "".join(
        "<tr>" + "".join(f"<td>{html.escape(_display(cell))}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    return f"<table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table>"


def _write_html(path, data):
    with path.open("w", encoding="utf-8") as stream:
        stream.write("""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>量化研究室报告</title>
<style>
body{color:#172b39;background:#f3f7f8;font:15px/1.55 system-ui,sans-serif;margin:2rem auto;padding:0 1rem;max-width:76rem}
section{background:#fff;padding:1rem;margin:1rem 0;border:1px solid #cedce2;overflow:auto}
table{width:100%;border-collapse:collapse;margin:.75rem 0;text-align:left;table-layout:auto}
th,td{padding:.4rem .6rem;border-bottom:1px solid #cedce2;overflow-wrap:anywhere}
thead{background:#e4eef2}td.track{position:relative;min-width:10rem;background:linear-gradient(90deg,transparent 49.7%,#6f8794 49.7% 50.3%,transparent 50.3%)}
.track span{position:absolute;height:.65rem;top:.75rem}.links a{color:#12566b;margin-right:1rem}
</style></head><body><h1>量化研究室报告</h1>
<p>仅用于授权项目内的本地研究。明细表在网页中最多展示前 50 行。</p>
<p class="links"><a href="report.xlsx">Excel</a><a href="report.json">JSON</a><a href="summary.csv">摘要 CSV</a><a href="tables.csv">表索引 CSV</a></p>
<section><h2>摘要、警告与局限</h2>
""")
        stream.write(_html_table(_summary_rows(data)))
        stream.write("</section><section><h2>表索引与缺失统计</h2>")
        stream.write(_html_table(_index_rows(data["tables"])))
        stream.write("</section>")
        for table in data["tables"]:
            name = html.escape(table["name"])
            stream.write(f'<section><h3>{name}</h3><a href="{table["csv"]}">下载 CSV</a>')
            stream.write(_chart_html(table))
            stream.write(_html_table(_table_rows({**table, "rows": islice(table["rows"], 50)})))
            stream.write("</section>")
        stream.write("</body></html>")


def _write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerows([_spreadsheet(value) for value in row] for row in rows)


def _write_sheet(sheet, rows):
    for index, row in enumerate(rows):
        _write_sheet_row(sheet, index, [_spreadsheet(value) for value in row])


def _write_sheet_row(sheet, index, row):
    if index >= 1048576 or len(row) > 16384:
        raise ValueError("报告表超出 Excel 行列上限")
    for column, value in enumerate(row):
        kind = type(value)
        if value is None or (kind is str and not value):
            continue
        if kind is str:
            if len(value) > 32767:
                value = "单元格超出 Excel 长度限制，完整内容见同目录 CSV 或 JSON。"
            sheet.write_string(index, column, value)
        elif kind in (float, int):
            sheet.write_number(index, column, value)
        elif kind is bool:
            sheet.write_boolean(index, column, value)
        else:
            sheet.write(index, column, value)


def _write_table_formats(path, table, write_row):
    """Decode each projected row once and send it to CSV and the worksheet."""
    prepare_text = lru_cache(maxsize=1024)(_spreadsheet)

    def convert(value):
        kind = type(value)
        if value is None or kind in (int, float, bool):
            return value
        if kind is str and len(value) <= 256:
            return prepare_text(value)
        return _spreadsheet(value)

    with path.open("w", encoding="utf-8-sig", newline="") as stream, closing(_table_rows(table)) as rows:
        writer = csv.writer(stream)
        for index, row in enumerate(rows):
            converted = [convert(value) for value in row]
            writer.writerow(converted)
            write_row(index, converted)


def _write_csv_and_sheet(path, sheet, table):
    _write_table_formats(path, table, lambda index, row: _write_sheet_row(sheet, index, row))


def _write_excel(path, data):
    from xlsxwriter import Workbook

    options = {
        "tmpdir": str(path.parent), "constant_memory": True,
        "strings_to_formulas": False, "strings_to_urls": False,
    }
    with Workbook(str(path), options) as workbook:
        _write_sheet(workbook.add_worksheet("摘要"), _summary_rows(data))
        _write_sheet(workbook.add_worksheet("表索引"), _index_rows(data["tables"]))
        for number, table in enumerate(data["tables"], 1):
            _write_csv_and_sheet(path.parent / table["csv"], workbook.add_worksheet(table["sheet"]), table)
            column, values = _chart_values(table)
            if values:
                name = f"C{number:03d}"
                sheet = workbook.add_worksheet(name)
                _write_sheet(sheet, [("行", column), *values])
                chart = workbook.add_chart({"type": "column"})
                chart.set_title({"name": f"{table['sheet']} · 前 20 行"})
                chart.add_series({
                    "values": [name, 1, 1, len(values), 1],
                    "categories": [name, 1, 0, len(values), 0],
                    # Match XlsxWriter's cache formatting for ordinary sheets.
                    "values_data": [format(value, ".16g") for _, value in values],
                    "categories_data": [row_number for row_number, _ in values],
                    "invert_if_negative": True,
                })
                sheet.insert_chart("D2", chart)


def write_report(result, output_dir, *, include_securities=False):
    """Write JSON, CSV, HTML and XLSX together to a new local directory.

    The caller supplies an in-scope destination. All formats share one data
    projection. Raw input tables and source configurations are not collected.
    Idea-v1 results are dispatched to the five-section idea report writer;
    legacy envelopes preserve the original report schema and layout.
    """
    from .reporting_idea import is_idea_result, write_idea_report

    if is_idea_result(result):
        return write_idea_report(result, output_dir, include_securities=include_securities)

    output = Path(output_dir)
    if output.exists() or output.is_symlink():
        raise FileExistsError("报告目录已存在，请使用新名称")
    if not output.parent.is_dir():
        raise ValueError("报告的上级目录必须已存在")
    with tempfile.TemporaryDirectory(prefix=".quant-lab-report-", dir=output.parent) as directory:
        staging = Path(directory)
        incomplete = staging / ".xyquant.partial"
        incomplete.touch()
        with tempfile.TemporaryDirectory(prefix=".rows-", dir=staging) as spool:
            data = {
                "format_version": 1,
                "detail_scope": "含证券明细" if include_securities else "证券明细默认脱敏",
                "summary": _json_value(result["summary"], include_securities),
                "warnings": _json_value(result["warnings"], include_securities),
                "limitations": list(_NOTES),
                "tables": list(_tables(result["tables"], include_securities, Path(spool))),
            }
            for number, table in enumerate(data["tables"], 1):
                table.update(csv=f"table-{number:03d}.csv", sheet=f"T{number:03d}")
            write_report_json(staging, data)
            _write_csv(staging / "summary.csv", _summary_rows(data))
            _write_csv(staging / "tables.csv", _index_rows(data["tables"]))
            _write_html(staging / "report.html", data)
            _write_excel(staging / "report.xlsx", data)
        incomplete.unlink()
        staging.rename(output)
    return output


from .reporting_idea import is_idea_result, write_idea_report  # noqa: E402,F401
