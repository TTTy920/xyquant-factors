"""Normalize a customer's two indicator uploads for the existing signal engine."""

from __future__ import annotations

import csv
import io
import json
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

import pandas as pd

from signals import AGGREGATIONS, FREQUENCIES, PERIOD_FREQUENCIES, build_signals


MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_XLSX_UNPACKED_BYTES = 128 * 1024 * 1024
MAX_XLSX_ENTRIES = 2_000
MAX_ROWS = 150_000
MAX_COLUMNS = 256
DATE_FIELDS = {"日期", "观测日期", "期末日期", "交易日期", "年月", "date", "period_end"}
VALUE_FIELDS = {"数值", "指标值", "value"}
AVAILABILITY_FIELDS = {"可用时间", "可得时间", "公布时间", "发布时间", "发布日期", "available_at"}
DATE_TEXT = re.compile(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\Z|\d{8}\Z")
MONTH_TEXT = re.compile(r"(\d{4})[-/.](\d{1,2})\Z")
TIMESTAMP_TEXT = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?(?:Z|[+-]\d{2}:?\d{2})?\Z"
)


@dataclass(frozen=True)
class UploadSpec:
    path: Path
    frequency: str
    name: str | None = None
    date_column: str | None = None
    value_column: str | None = None
    available_column: str | None = None
    sheet: str | None = None
    lag_days: int | None = None
    aggregation: str = "last"


@dataclass
class _Uploaded:
    path: Path
    sheet: str | None
    value_header: str
    records: list[tuple[str, str, float | None]]
    availability_note: str


def _blank(value) -> bool:
    return value is None or isinstance(value, str) and not value.strip()


def _rectangular(data, label):
    try:
        header = list(next(data))
    except StopIteration as exc:
        raise ValueError(f"{label}未发现表头") from exc
    while header and _blank(header[-1]):
        header.pop()
    if len(header) < 2 or len(header) > MAX_COLUMNS:
        raise ValueError(f"{label}至少需要两列，最多支持 {MAX_COLUMNS} 列")
    columns = [str(cell).strip() if not _blank(cell) else "" for cell in header]
    if any(not name for name in columns) or len({name.casefold() for name in columns}) != len(columns):
        raise ValueError(f"{label}表头不能为空或重复")
    records = []
    for rownum, row in enumerate(data, 2):
        if rownum > MAX_ROWS + 1:
            raise ValueError(f"{label}超过 {MAX_ROWS} 行")
        if all(_blank(cell) for cell in row):
            continue
        if any(not _blank(cell) for cell in row[len(columns):]):
            raise ValueError(f"{label}第 {rownum} 行有未命名的额外列")
        records.append((rownum, tuple(row[:len(columns)]) + (None,) * max(0, len(columns) - len(row))))
    if not records:
        raise ValueError(f"{label}未发现数据记录")
    return columns, records


def _read_csv(path: Path):
    with path.open("rb") as source:
        contents = source.read(MAX_FILE_BYTES + 1)
    if len(contents) > MAX_FILE_BYTES:
        raise ValueError("单个上传文件不能超过 32 MB")
    try:
        decoded = contents.decode("utf-8-sig")
    except UnicodeDecodeError:
        decoded = contents.decode("gb18030")
    return _rectangular(csv.reader(io.StringIO(decoded, newline=""), strict=True), "CSV")


def _read_xlsx(path: Path, sheet_name):
    from openpyxl import load_workbook
    from openpyxl.styles.numbers import is_datetime
    from openpyxl.utils.exceptions import InvalidFileException

    def values(sheet):
        for row in sheet.iter_rows():
            cells = []
            for cell in row:
                value = cell.value
                if isinstance(value, datetime) and is_datetime(cell.number_format) == "date":
                    value = value.date()
                cells.append(value)
            yield cells

    with path.open("rb") as source:
        with ZipFile(source) as archive:
            members = archive.infolist()
            if len(members) > MAX_XLSX_ENTRIES or sum(member.file_size for member in members) > MAX_XLSX_UNPACKED_BYTES:
                raise ValueError("XLSX 展开后超过支持大小")
            if any(member.filename.casefold().endswith("vbaproject.bin") for member in members):
                raise ValueError("请将 Excel 另存为不含宏的 XLSX")
        source.seek(0)
        try:
            book = load_workbook(source, read_only=True, data_only=True, keep_links=False)
        except (KeyError, TypeError, InvalidFileException, ParseError) as exc:
            raise ValueError("无法读取 XLSX 工作簿，请检查文件格式") from exc
        try:
            if sheet_name is None:
                visible = [item.title for item in book.worksheets if item.sheet_state == "visible"]
                if len(visible) != 1:
                    raise ValueError("Excel 含多个可见工作表或无可见工作表，请指定 sheet")
                sheet_name = visible[0]
            if sheet_name not in book.sheetnames:
                raise ValueError("未找到指定的 Excel 工作表")
            sheet = book[sheet_name]
            if not hasattr(sheet, "iter_rows"):
                raise ValueError("请选择包含数据的 Excel 工作表")
            if (sheet.max_row or 0) > MAX_ROWS + 1 or (sheet.max_column or 0) > MAX_COLUMNS:
                raise ValueError(f"Excel 数据范围最多为 {MAX_ROWS} 行、{MAX_COLUMNS} 列")
            columns, records = _rectangular(values(sheet), "Excel")
            return columns, records, sheet_name
        finally:
            book.close()


def _select(columns, explicit, aliases, field):
    if explicit is not None:
        for index, name in enumerate(columns):
            if name.casefold() == explicit.strip().casefold():
                return index
        raise ValueError(f"未找到指定的{field} {explicit!r}")
    matches = [index for index, name in enumerate(columns) if name.casefold() in aliases]
    if len(matches) > 1:
        raise ValueError(f"识别到多个候选{field}，请指定使用哪一列")
    return matches[0] if matches else None


def _number(value):
    if isinstance(value, (bool, datetime, date)):
        raise ValueError("指标值须是有限数值")
    converted = float(value)
    if not math.isfinite(converted):
        raise ValueError("指标值须是有限数值")
    return converted


def _numeric_column(records, index):
    found = False
    for _, row in records:
        if _blank(row[index]):
            continue
        try:
            _number(row[index])
        except (ValueError, TypeError, OverflowError):
            return False
        found = True
    return found


def _period(value, frequency):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    month = MONTH_TEXT.fullmatch(text) if frequency == "monthly" else None
    if month:
        year, number = (int(part) for part in month.groups())
        start = date(year, number, 1)
        return pd.Period(start, freq="M").end_time.date()
    if not DATE_TEXT.fullmatch(text):
        raise ValueError("观察日期须为 YYYY-MM-DD 或 Excel 日期，月度也可使用 YYYY-MM")
    if len(text) == 8 and text.isdigit():
        return date(int(text[:4]), int(text[4:6]), int(text[6:]))
    return date(*(int(part) for part in re.split("[-/.]", text)))


def _available(value):
    if isinstance(value, datetime):
        item = pd.Timestamp(value)
    elif isinstance(value, date):
        item = pd.Timestamp(datetime.combine(value, time(23, 59, 59)))
    else:
        text = str(value).strip()
        if DATE_TEXT.fullmatch(text):
            item = pd.Timestamp(datetime.combine(_period(text, "daily"), time(23, 59, 59)))
        elif TIMESTAMP_TEXT.fullmatch(text):
            item = pd.Timestamp(text)
        else:
            raise ValueError("可用时间须为有效日期或 ISO 日期时间")
    if item.tzinfo is not None:
        item = item.tz_convert("Asia/Shanghai").tz_localize(None)
    return item


def _load(spec: UploadSpec, label: str) -> _Uploaded:
    if spec.frequency not in FREQUENCIES:
        raise ValueError(f"指标 {label} 请指定 daily、weekly 或 monthly 原始频率")
    if not isinstance(spec.aggregation, str) or spec.aggregation not in AGGREGATIONS:
        raise ValueError(f"指标 {label} 的聚合须为 last、sum 或 mean")
    if spec.lag_days is not None and (type(spec.lag_days) is not int or spec.lag_days < 0):
        raise ValueError(f"指标 {label} 的披露滞后须为非负整数自然日")
    path = Path(spec.path).resolve()
    try:
        if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("请选择不超过 32 MB 的 CSV 或 XLSX 文件")
        extension = path.suffix.lower()
        if extension == ".csv":
            if spec.sheet is not None:
                raise ValueError("CSV 不使用 sheet 参数")
            columns, rows = _read_csv(path)
            selected_sheet = None
        elif extension == ".xlsx":
            columns, rows, selected_sheet = _read_xlsx(path, spec.sheet)
        else:
            raise ValueError("文件格式仅支持 CSV 和 XLSX")
    except (OSError, UnicodeError, csv.Error, BadZipFile) as exc:
        raise ValueError(f"读取指标 {label} 失败，请检查文件格式和编码") from exc
    except ValueError as exc:
        raise ValueError(f"指标 {label}：{exc}") from exc

    try:
        date_col = _select(columns, spec.date_column, DATE_FIELDS, "日期列")
        if date_col is None:
            raise ValueError("无法自动识别日期列，请指定")
        avail_col = _select(columns, spec.available_column, AVAILABILITY_FIELDS, "可用时间列")
        value_col = _select(columns, spec.value_column, VALUE_FIELDS, "数值列")
        if value_col is None:
            candidates = [index for index in range(len(columns)) if index not in (date_col, avail_col)
                          and _numeric_column(rows, index)]
            if len(candidates) != 1:
                raise ValueError("无法唯一识别数值列，请指定")
            value_col = candidates[0]
        if len({index for index in (date_col, value_col, avail_col) if index is not None}) != 2 + (avail_col is not None):
            raise ValueError("日期、数值及可用时间须使用不同列")
        if avail_col is None and spec.lag_days is None:
            raise ValueError("没有可用时间列，请明确披露滞后的自然日数")
    except ValueError as exc:
        raise ValueError(f"指标 {label}：{exc}") from exc

    records = []
    seen = set()
    for rownum, row in rows:
        try:
            observed = _period(row[date_col], spec.frequency)
            value = None if _blank(row[value_col]) else _number(row[value_col])
            if avail_col is None:
                slot = pd.Period(observed, freq=PERIOD_FREQUENCIES[spec.frequency])
                if slot in seen:
                    raise ValueError("同一观测期重复，但文件没有可用时间可区分版本")
                seen.add(slot)
                available = datetime.combine(observed + timedelta(days=spec.lag_days), time(23, 59, 59))
            elif value is None and _blank(row[avail_col]):
                available = None
            else:
                available = _available(row[avail_col])
                if available.date() < observed:
                    raise ValueError("可用时间不能早于观测期末")
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError(f"指标 {label} 第 {rownum} 行：{exc}") from exc
        records.append((observed.isoformat(), available.isoformat() if available is not None else "", value))
    if not any(value is not None for _, _, value in records):
        raise ValueError(f"指标 {label} 没有有效数值，Excel 公式须先保存计算结果或粘贴为值")
    note = (
        "使用上传表中的可用时间，仅有日期时按该日结束时可用"
        if avail_col is not None else f"按观测期末后 {spec.lag_days} 个自然日的当日结束时可用"
    )
    return _Uploaded(path, selected_sheet, columns[value_col], records, note)


def build_uploaded_signals(
    a: UploadSpec,
    b: UploadSpec,
    *,
    calendar,
    frequency: str | None = None,
    sma: int | None = None,
):
    """Run the same signal engine without requiring an operator catalog registration."""
    uploads = [_load(a, "A"), _load(b, "B")]
    left, right = uploads
    same = left.path.samefile(right.path)
    if same and (left.sheet, left.value_header) == (right.sheet, right.value_header):
        raise ValueError("请选择两项不同指标，同一文件须选择不同工作表或数值列")
    catalog = []
    for identifier, spec, upload in zip(("uploaded_a", "uploaded_b"), (a, b), uploads, strict=True):
        suggested = (
            upload.sheet if same and upload.sheet and upload.value_header.casefold() in VALUE_FIELDS
            else upload.value_header if same else upload.path.stem
        )
        name = spec.name.strip() if spec.name is not None else suggested
        if not name:
            raise ValueError("指标名称不能为空")
        catalog.append({
            "id": identifier, "name": name, "frequency": spec.frequency,
            "aggregation": AGGREGATIONS[spec.aggregation], "unit": "原始单位", "path": "indicators.csv",
            "availability_note": upload.availability_note,
        })
    with TemporaryDirectory(prefix="indicator-upload-") as folder:
        directory = Path(folder)
        (directory / "catalog.json").write_text(json.dumps({"indicators": catalog}, ensure_ascii=False), encoding="utf-8")
        with (directory / "indicators.csv").open("w", encoding="utf-8", newline="") as output:
            table = csv.writer(output)
            table.writerow(("indicator_id", "period_end", "available_at", "value"))
            for meta, item in zip(catalog, uploads, strict=True):
                table.writerows((meta["id"], *record) for record in item.records)
        rows, metadata = build_signals(directory, "uploaded_a", "uploaded_b", frequency, sma, calendar=calendar)
    metadata["source_mode"] = "uploads"
    for key in ("indicator_a", "indicator_b"):
        metadata[key].pop("path", None)
    return rows, metadata
