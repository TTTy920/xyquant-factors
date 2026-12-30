"""Stream large plain report appendices into their XlsxWriter worksheets."""

from functools import lru_cache
import re
import shutil
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from xlsxwriter.utility import xl_col_to_name

from .reporting import _write_table_formats

MIN_STREAMED_ROWS = 4096
_EXCEL_ESCAPE = re.compile(r"(_x[0-9a-fA-F]{4}_)")
_XML_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\ufffe\uffff]")
_LONG_CELL = "单元格超出 Excel 长度限制，完整内容见同目录 CSV 或 JSON。"
_BUFFER_BYTES = 256 * 1024


def can_stream_appendix(table):
    return table["row_count"] >= MIN_STREAMED_ROWS and bool(table["columns"]) and all(table["columns"])


def _inline_cell(value):
    if len(value) > 32767:
        value = _LONG_CELL
    value = _EXCEL_ESCAPE.sub(r"_x005F\1", value)
    value = _XML_CONTROL.sub(lambda match: f"_x{ord(match.group()):04X}_", value)
    preserve = ' xml:space="preserve"' if value[:1].isspace() or value[-1:].isspace() else ""
    return f' t="inlineStr"><is><t{preserve}>{escape(value)}</t></is></c>'


def _stream_sheet(destination, template, table, csv_path):
    if len(table["columns"]) > 16384 or table["row_count"] >= 1048576:
        raise ValueError("报告表超出 Excel 行列上限")
    if template.count(b"<sheetData/>") != 1 or template.count(b'<dimension ref="A1"/>') != 1:
        raise ValueError("无法识别 Excel 附录模板")
    columns = tuple(xl_col_to_name(index) for index in range(len(table["columns"])))
    last_row = table["rows"].xlsx_last_row
    last_cell = f"{columns[-1]}{last_row}"
    dimension = "A1" if last_cell == "A1" else f"A1:{last_cell}"
    template = template.replace(b'<dimension ref="A1"/>', f'<dimension ref="{dimension}"/>'.encode("ascii"), 1)
    prefix, suffix = template.split(b"<sheetData/>", 1)
    destination.write(prefix + b"<sheetData>")
    buffer = bytearray()
    short_inline_cell = lru_cache(maxsize=1024)(_inline_cell)

    def write_row(index, row):
        row_number = index + 1
        cells = []
        for column, value in zip(columns, row):
            if value is None:
                continue
            kind = type(value)
            if kind is str:
                if value:
                    content = short_inline_cell(value) if len(value) <= 256 else _inline_cell(value)
                    cells.append(f'<c r="{column}{row_number}"{content}')
            elif kind is bool:
                cells.append(f'<c r="{column}{row_number}" t="b"><v>{int(value)}</v></c>')
            else:
                cells.append(f'<c r="{column}{row_number}"><v>{value:.16G}</v></c>')
        if cells:
            buffer.extend(f'<row r="{row_number}">{"".join(cells)}</row>'.encode("utf-8"))
            if len(buffer) >= _BUFFER_BYTES:
                destination.write(buffer)
                buffer.clear()

    _write_table_formats(csv_path, table, write_row)
    destination.write(buffer)
    destination.write(b"</sheetData>" + suffix)


def publish_appendices(template_path, path, tables):
    """Replace empty appendix sheets while copying the small template workbook."""
    with ZipFile(template_path) as source, ZipFile(path, "w", ZIP_DEFLATED, compresslevel=1) as target:
        if tables.keys() - set(source.namelist()):
            raise ValueError("Excel 缺少预期的附录工作表")
        for member in source.namelist():
            with target.open(member, "w") as destination:
                if member in tables:
                    table = tables[member]
                    _stream_sheet(destination, source.read(member), table, path.parent / table["csv"])
                else:
                    with source.open(member) as part:
                        shutil.copyfileobj(part, destination, length=_BUFFER_BYTES)
    template_path.unlink()
