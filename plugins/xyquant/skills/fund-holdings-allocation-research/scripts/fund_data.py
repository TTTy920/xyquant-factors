"""Read and align disclosed fund holdings, share metadata and SW1 labels."""

from collections import defaultdict
from contextlib import closing
from datetime import date as CalendarDate, datetime
from pathlib import Path
import re
import sqlite3

import numpy as np
from openpyxl import load_workbook
import pandas as pd
import pyarrow.parquet as pq
from product_scope import product_structure


class DataError(ValueError):
    def __init__(self, message: str, code: str = "invalid_data"):
        super().__init__(message)
        self.code = code


def security_key(code: str) -> str:
    key = str(code).strip().upper()
    if key in {"", "NULL", "NONE", "NAN", "<NA>", "-", "--", "N/A"}:
        return ""
    match = re.fullmatch(r"([0-9]{1,5})(!\d+)?\.HK", key)
    if match and not int(match[1]):
        return ""
    return f"{match[1].zfill(5)}{match[2] or ''}.HK" if match else key


_CATALOG = {
    "name": "证券简称",
    "initial_flag": "是否初始基金",
    "fund_type": "投资类型(二级分类)",
    "benchmark": "业绩比较基准",
    "tracking_code": "跟踪指数代码",
    "tracking_name": "跟踪指数名称",
}
_MASTER = {
    "name": "基金简称",
    "full_name": "基金全称",
    "initial_code": "初始基金代码",
    "initial_flag": "是否初始基金",
    "fund_type": "Wind二级分类",
    "category": "基金类别",
    "benchmark": "业绩比较基准",
}
_HOLDINGS = {
    "报告期": "period",
    "信息发布日期": "public_date",
    "股票代码": "original_code",
    "占股票总市值比例": "fund_pct",
    "占资产净值比例": "nav_pct",
    "持股数量(股)": "quantity",
    "市值(元)": "market_value",
    "序号": "rank",
    "股票总仓位": "stock_position",
}
_REPORT_ENDS = {
    "full": {(6, 30), (12, 31)},
    "heavy": {(3, 31), (6, 30), (9, 30), (12, 31)},
}
_REQUIRED_HOLDINGS = {"报告期", "信息发布日期", "股票代码", "占股票总市值比例"}
_MISSING = {"", "nan", "none", "null", "<na>", "-", "--", "n/a"}


def _text(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return None if text.casefold() in _MISSING else text


def _fund_key(value) -> str | None:
    text = _text(value)
    return text.upper() if text else None


def _name_key(text: str) -> str:
    return "".join(text.split()).casefold()


def _initial_flag(value: str | None) -> bool | None:
    token = value.casefold() if value is not None else ""
    if token in {"是", "yes", "true", "1", "1.0"}:
        return True
    if token in {"否", "no", "false", "0", "0.0"}:
        return False
    return None


def _calendar_date(value) -> CalendarDate | None:
    if value is pd.NaT:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, CalendarDate):
        return value
    text = _text(value)
    if not text:
        return None
    if re.fullmatch(r"\d{8}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            return CalendarDate.fromisoformat(text)
        except ValueError:
            pass
    return None


def _exact_date(value: str, field: str) -> CalendarDate:
    parsed = _calendar_date(value)
    if parsed is None or parsed.isoformat() != value:
        raise DataError(f"{field}应为有效的 YYYY-MM-DD 日期。", "invalid_date")
    return parsed


def _period_filter(value: str | None) -> tuple[int, int] | CalendarDate | None:
    if value is None:
        return None
    if re.fullmatch(r"\d{4}-\d{2}", value):
        month = _exact_date(value + "-01", "报告月份")
        return month.year, month.month
    return _exact_date(value, "报告期")


def _raw_records(path: Path, sheet_name: str, code_column: str, fields: dict[str, str],
                 required: tuple[str, ...]) -> tuple[dict, set]:
    records = {}
    conflicts = set()
    with closing(load_workbook(path, read_only=True, data_only=True)) as workbook:
        if sheet_name not in workbook.sheetnames:
            raise DataError(f"{path.name}缺少工作表“{sheet_name}”。")
        sheet = workbook[sheet_name]
        header = {name: index for index, name in enumerate(next(sheet.values, ())) if name}
        missing = {code_column, *required} - header.keys()
        if missing:
            raise DataError(f"{path.name}缺少字段 {', '.join(sorted(missing))}。")
        positions = {key: header[column] for key, column in fields.items() if column in header}
        code_index = header[code_column]
        last_column = max([code_index, *positions.values()]) + 1
        for row in sheet.iter_rows(min_row=2, max_col=last_column, values_only=True):
            code = _fund_key(row[code_index])
            if not code:
                continue
            record = {key: _text(row[index]) for key, index in positions.items()}
            if code in records and records[code] != record:
                conflicts.add(code)
            else:
                records[code] = record
    return records, conflicts


def _number_column(rows: pd.DataFrame, field: str, required: bool = False) -> pd.Series:
    original = rows[field]
    values = pd.to_numeric(original, errors="coerce").astype(float)
    malformed = original.notna() & ~np.isfinite(values)
    if malformed.any() or (required and values.isna().any()):
        raise DataError(f"持仓字段 {field} 存在缺失或非数值记录。", "invalid_holdings")
    return values


class DataStore:
    """Load configured local data and return fund snapshots without changing source files."""

    def __init__(self, config: dict[str, Path]):
        self.config = {key: Path(value) for key, value in config.items() if value is not None}
        self.catalog = None
        self.master = None
        self.metadata_conflicts = set()
        self._industry_cache = {}
        # A multi-period report reads the same fund partition repeatedly.
        # Keep just one partition on this request's DataStore, never across clients.
        self._holding_cache = None

    def _path(self, key: str) -> Path:
        path = self.config.get(key)
        if path is None or not path.is_file():
            raise DataError(f"缺少可读的 {key} 数据文件。", "missing_data_source")
        return path

    def _read_metadata(self):
        if self.catalog is not None:
            return
        catalog, catalog_conflicts = _raw_records(
            self._path("fund_catalog"), "全部基金", "证券代码", _CATALOG, ("证券简称", "是否初始基金"),
        )
        master, master_conflicts = _raw_records(
            self._path("fund_master"), "Sheet1", "基金代码", _MASTER, ("基金简称", "初始基金代码"),
        )
        self.catalog = catalog
        self.master = master
        self.metadata_conflicts = catalog_conflicts | master_conflicts

    def _entry(self, code: str) -> tuple[dict, dict]:
        if code in self.metadata_conflicts:
            raise DataError(f"{code} 的基金元数据存在冲突，请先核对。", "conflicting_fund_metadata")
        return self.catalog.get(code, {}), self.master.get(code, {})

    def _select_fund(self, query: str) -> str:
        normalized = _fund_key(query)
        if not normalized:
            raise DataError("请提供基金代码或基金名称。", "fund_not_found")
        codes = self.catalog.keys() | self.master.keys()
        if normalized in codes:
            return normalized
        if re.fullmatch(r"\d+", normalized):
            matches = {code for code in codes if code.split(".", maxsplit=1)[0] == normalized}
        else:
            key = _name_key(query)
            exact = set()
            partial = set()
            for code in codes:
                newer = self.catalog.get(code, {})
                older = self.master.get(code, {})
                labels = {_name_key(text) for text in (newer.get("name"), older.get("name"),
                                                     older.get("full_name")) if text}
                if key in labels:
                    exact.add(code)
                elif key and any(key in label for label in labels):
                    partial.add(code)
            matches = exact or partial
        if len(matches) == 1:
            return next(iter(matches))
        if not matches:
            raise DataError(f"未能匹配基金“{query}”。", "fund_not_found")
        examples = "、".join(
            f"{code} {self.catalog.get(code, {}).get('name') or self.master.get(code, {}).get('name') or ''}".rstrip()
            for code in sorted(matches)[:8]
        )
        raise DataError(f"基金“{query}”匹配到 {len(matches)} 个代码，请确认完整代码。候选含 {examples}。",
                        "ambiguous_fund")

    def resolve_fund(self, query: str) -> dict:
        self._read_metadata()
        requested = self._select_fund(query)
        catalog, master = self._entry(requested)
        initial = _fund_key(master.get("initial_code"))
        flag = _initial_flag(catalog.get("initial_flag"))
        if flag is None:
            flag = _initial_flag(master.get("initial_flag"))

        if flag is True and initial not in {None, requested}:
            raise DataError(f"{requested} 的初始份额标记与初始代码不一致。", "unresolved_initial")
        if flag is False and initial in {None, requested}:
            raise DataError(f"{requested} 标记为非初始份额，但缺少不同且明确的初始代码。", "unresolved_initial")
        if flag is None and initial is None:
            raise DataError(f"{requested} 缺少可核实的初始份额归属。", "unresolved_initial")

        initial = initial or requested
        initial_catalog, initial_master = self._entry(initial)
        if not initial_catalog and not initial_master:
            raise DataError(f"{requested} 对应的初始代码 {initial} 缺少基金元数据。", "unresolved_initial")
        if initial != requested:
            target_flag = _initial_flag(initial_catalog.get("initial_flag"))
            if target_flag is None:
                target_flag = _initial_flag(initial_master.get("initial_flag"))
            target_initial = _fund_key(initial_master.get("initial_code"))
            if target_flag is False or target_initial not in {None, initial}:
                raise DataError(f"{requested} 的份额映射目标 {initial} 未能核实为初始代码。", "unresolved_initial")

        structure = product_structure(catalog, master, initial_catalog, initial_master)
        return {
            **({"product_structure": structure} if structure else {}),
            "requested_code": requested,
            "requested_name": catalog.get("name") or master.get("name") or requested,
            "initial_code": initial,
            "initial_name": initial_catalog.get("name") or initial_master.get("name") or initial,
            "fund_type": initial_catalog.get("fund_type") or initial_master.get("fund_type") or initial_master.get("category"),
            "tracking_index_code": _fund_key(initial_catalog.get("tracking_code")),
            "tracking_index_name": initial_catalog.get("tracking_name"),
            "performance_benchmark": initial_catalog.get("benchmark") or initial_master.get("benchmark"),
        }

    def holdings(self, initial_code: str, scope: str, date: str | None = None,
                 as_of: str | None = None, before: str | None = None) -> dict:
        if scope not in _REPORT_ENDS:
            raise DataError("披露范围应为 full 或 heavy。", "invalid_scope")
        requested = _period_filter(date)
        published_by = _exact_date(as_of, "披露截至日") if as_of else None
        prior_to = _exact_date(before, "比较期") if before else None
        path = self._path(f"{scope}_holdings")
        stamp = path.stat()
        cache_key = (path, initial_code, scope, stamp.st_size, stamp.st_mtime_ns)
        if self._holding_cache is None or self._holding_cache[0] != cache_key:
            keys = set(pq.read_schema(path).names)
            missing = (_REQUIRED_HOLDINGS | {"基金代码"}) - keys
            if missing:
                raise DataError(f"{path.name}缺少持仓字段 {', '.join(sorted(missing))}。")
            raw = pq.read_table(path, columns=[key for key in _HOLDINGS if key in keys],
                                filters=[("基金代码", "=", initial_code)]).to_pandas().rename(columns=_HOLDINGS)
            raw["period"] = raw["period"].map(_calendar_date)
            raw["public_date"] = raw["public_date"].map(_calendar_date)
            self._holding_cache = (cache_key, raw)
        raw = self._holding_cache[1]
        eligible = raw["period"].map(
            lambda period: period is not None and (period.month, period.day) in _REPORT_ENDS[scope],
        )
        if isinstance(requested, tuple):
            eligible &= raw["period"].map(lambda period: period is not None and (period.year, period.month) == requested)
        elif requested is not None:
            eligible &= raw["period"] == requested
        if prior_to is not None:
            eligible &= raw["period"].map(lambda period: period is not None and period < prior_to)
        if published_by is not None:
            eligible &= raw["period"].map(lambda period: period is not None and period <= published_by)
        candidates = raw.loc[eligible]
        if published_by is not None:
            # Wait for the whole stored snapshot; a partial mix of disclosure dates changes weights.
            allowed = set()
            for period, records in candidates.groupby("period"):
                days = records["public_date"]
                if days.notna().all() and days.min() >= period and days.max() <= published_by:
                    allowed.add(period)
            candidates = candidates.loc[candidates["period"].isin(allowed)]
        if candidates.empty:
            report = "完整持仓" if scope == "full" else "重仓股"
            conditions = "，".join(item for item in (
                f"报告期 {date}" if date else None,
                f"披露截至 {as_of}" if as_of else None,
                f"早于 {before}" if before else None,
            ) if item)
            suffix = f"（{conditions}）" if conditions else ""
            raise DataError(f"{initial_code} 未找到符合条件的标准报告期{report}{suffix}。", "no_holdings")

        period = candidates["period"].max()
        rows = candidates.loc[candidates["period"] == period].copy()
        rows["original_code"] = rows["original_code"].map(_text)
        if rows["original_code"].isna().any():
            raise DataError(f"{initial_code} 在 {period} 有股票代码缺失。", "invalid_holdings")
        rows["code"] = rows["original_code"].map(security_key)
        if rows["code"].eq("").any():
            raise DataError(f"{initial_code} 在 {period} 有无效的证券代码。", "invalid_holdings")
        if rows["code"].duplicated().any():
            duplicates = rows.loc[rows["code"].duplicated(), "code"].unique()
            raise DataError(f"{initial_code} 在 {period} 有重复股票代码 {', '.join(duplicates[:5])}。",
                            "duplicate_holdings")

        rows["fund_pct"] = 100 * _number_column(rows, "fund_pct", required=True)
        if (rows["fund_pct"] < 0).any():
            raise DataError(f"{initial_code} 在 {period} 有负的股票资产权重。", "invalid_holdings")
        for field in ("nav_pct", "quantity", "market_value", "rank", "stock_position"):
            if field not in rows:
                rows[field] = np.nan
            rows[field] = _number_column(rows, field)
        rows["nav_pct"] *= 100
        position_values = rows["stock_position"].dropna().unique()
        if len(position_values) > 1:
            raise DataError(f"{initial_code} 在 {period} 的股票总仓位记录不一致。", "invalid_holdings")
        public_dates = rows["public_date"]
        release = public_dates.max() if public_dates.notna().all() and public_dates.min() >= period else None
        rows = rows.sort_values(["rank", "fund_pct", "code"], ascending=[True, False, True], na_position="last")
        return {
            "period": period.isoformat(),
            "release_date": release.isoformat() if release is not None else None,
            "scope": scope,
            "rows": rows[["code", "original_code", "fund_pct", "nav_pct", "quantity", "market_value", "rank"]].reset_index(drop=True),
            "stock_position_pct": float(position_values[0] * 100) if len(position_values) else None,
        }

    def classifications(self, periods: list[str]) -> dict:
        missing = {_exact_date(period, "行业快照日期") for period in periods if period not in self._industry_cache}
        if missing:
            path = self._path("industry")
            if path.suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
                series = self._industry_sql(path, missing)
            elif path.suffix.lower() == ".xlsx":
                series = self._industry_excel(path, missing)
            else:
                raise DataError("industry 需为含 industry_sw1 表的 SQLite 或申万一级 XLSX。", "invalid_data_source")
            self._industry_cache.update(series)
        return {period: self._industry_cache[period] for period in periods}

    @staticmethod
    def _industry_sql(path: Path, periods: set[CalendarDate]) -> dict:
        output = {}
        try:
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
                for period in sorted(periods):
                    chosen = connection.execute(
                        """SELECT max(snapshot_date) FROM industry_sw1
                           WHERE snapshot_date BETWEEN ? AND ?""",
                        (period.replace(day=1).isoformat(), period.isoformat()),
                    ).fetchone()[0]
                    rows = (
                        connection.execute(
                            "SELECT security_code, sw1 FROM industry_sw1 WHERE snapshot_date = ?", (chosen,),
                        )
                        if chosen
                        else ()
                    )
                    output[period.isoformat()] = {"date": chosen, "labels": _industry_labels(rows)}
        except sqlite3.DatabaseError as error:
            raise DataError(f"无法读取 {path.name} 的申万一级分类。", "invalid_data_source") from error
        return output

    @staticmethod
    def _industry_excel(path: Path, periods: set[CalendarDate]) -> dict:
        by_month = defaultdict(list)
        for period in periods:
            by_month[(period.year, period.month)].append(period)
        selected = {}
        raw = defaultdict(list)
        with closing(load_workbook(path, read_only=True, data_only=True)) as workbook:
            sheet = workbook.active
            header = {name: i for i, name in enumerate(next(sheet.values, ()))}
            required = {"date", "wind_code", "sw1"}
            if not required <= header.keys():
                raise DataError(f"{path.name} 缺少行业字段 {', '.join(sorted(required - header.keys()))}。")
            day_i, code_i, label_i = (header[name] for name in ("date", "wind_code", "sw1"))
            for row in sheet.iter_rows(min_row=2, max_col=max(day_i, code_i, label_i) + 1, values_only=True):
                day = _calendar_date(row[day_i])
                if day is None:
                    continue
                matched = [period for period in by_month.get((day.year, day.month), ()) if day <= period]
                for period in matched:
                    existing = selected.get(period)
                    if existing is None or day > existing:
                        selected[period] = day
                        raw[period].clear()
                    if selected[period] == day:
                        raw[period].append((row[code_i], row[label_i]))
        return {
            period.isoformat(): {
                "date": selected[period].isoformat() if period in selected else None,
                "labels": _industry_labels(raw.get(period, ())),
            }
            for period in periods
        }


def _industry_labels(rows) -> dict[str, str]:
    candidates = defaultdict(set)
    for code, value in rows:
        code = _text(code)
        label = _text(value)
        if code and label and label not in {"0", "0.0", "未分类"}:
            candidates[security_key(code)].add(label)
    return {key: next(iter(labels)) for key, labels in candidates.items() if len(labels) == 1}
