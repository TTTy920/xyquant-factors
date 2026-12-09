"""Resolve an equity comparison benchmark and load its point-in-time weights."""

from contextlib import closing
from datetime import date, datetime, time
import json
from pathlib import Path
import re
import sqlite3
import unicodedata

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from fund_data import DataError, security_key


INDEX_CODE = re.compile(r"[A-Z0-9]{2,16}\.[A-Z][A-Z0-9]{1,5}")
WEIGHT = r"([0-9]+(?:\.[0-9]+)?)%"

# Common aliases and the published identity of an index used in the prompt guide.
KNOWN_INDICES = {
    "000300.SH": ("沪深300", ()),
    "000905.SH": ("中证500", ()),
    "000906.SH": ("中证800", ()),
    "000852.SH": ("中证1000", ()),
    "000016.SH": ("上证50", ()),
    "000918.CSI": ("300成长", ("沪深300成长",)),
    "H30355": ("中证800成长", ("800成长", "H30355.CSI")),
    "HSI.HI": ("恒生指数", ("恒生",)),
    "HSTECH.HI": ("恒生科技", ()),
}


def index_key(text):
    label = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text))).upper()
    label = re.sub(r"收益率(?:\([^)]*\))?$|回报率$", "", label)
    return label.removesuffix("指数")


def split_components(text):
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
    depth = 0
    start = 0
    parts = []
    for i, char in enumerate(text):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "+" and depth == 0:
            parts.append(text[start:i])
            start = i + 1
        if depth < 0:
            return []
    if depth != 0:
        return []
    return [*parts, text[start:]]


def component(part):
    match = re.fullmatch(rf"{WEIGHT}[*×xX](.+)", part)
    if match:
        label, weight = match[2], float(match[1])
        return label, weight if 0 <= weight <= 100 else None
    match = re.fullmatch(rf"(.+?)[*×xX]{WEIGHT}", part)
    if match:
        label, weight = match[1], float(match[2])
        return label, weight if 0 <= weight <= 100 else None
    return part, None


def asset_kind(label):
    if re.search(r"^中债|^中债登|债券|国债|存款|存单|货币市场|现金|同业拆借", label):
        return "other"
    if re.fullmatch(rf"{WEIGHT}(?:\([^)]*\))?", label):
        return "other"
    if re.search(r"股票(型)?指数|A股|港股通|标普500|MSCI中国|纳斯达克100", label, flags=re.I):
        return "equity"
    return "unknown"


class Benchmarks:
    def __init__(self, config, online_pages=None):
        self.local = config.get("index_constituents")
        self.lookup = {}
        self.names = {}
        self.kinds = {}
        self.online = self.load_online(online_pages) if online_pages else {}
        self.online_supplied = online_pages is not None
        for code, (name, aliases) in KNOWN_INDICES.items():
            self.register(code, name, aliases, "equity")

        directory = config.get("index_catalog")
        self.sqlite = directory if directory and directory.suffix.lower() in {".sqlite", ".sqlite3", ".db"} else None
        if self.sqlite is None and directory is None:
            source = config.get("industry")
            if source and source.suffix.lower() in {".sqlite", ".sqlite3", ".db"}:
                self.sqlite = source
        if self.sqlite:
            self.read_sqlite_catalog()
        if directory and self.sqlite != directory:
            self.read_json_catalog(directory)

    def register(self, code, name, aliases, kind):
        code = code.strip().upper()
        if not code or not name:
            return
        self.names.setdefault(code, name)
        if kind != "unknown" or code not in self.kinds:
            self.kinds[code] = kind
        for value in (code, code.split(".")[0], name, *aliases):
            self.lookup.setdefault(index_key(value), set()).add(code)

    def read_sqlite_catalog(self):
        with closing(sqlite3.connect(self.sqlite.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "etf_mapping" not in tables:
                return
            equity_codes = set()
            if "constituents" in tables:
                equity_codes = {r[0] for r in conn.execute(
                    "SELECT DISTINCT m.index_code FROM etf_mapping m "
                    "WHERE EXISTS (SELECT 1 FROM constituents c WHERE c.index_code=m.index_code)"
                )}
            for code, name in conn.execute("SELECT DISTINCT index_code,index_name FROM etf_mapping"):
                kind = asset_kind(name)
                if kind == "unknown" and code in equity_codes:
                    kind = "equity"
                self.register(code, name, (), kind)

    def read_json_catalog(self, path):
        parsed = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(parsed, dict) or not isinstance(parsed.get("indices"), list):
            raise DataError("指数目录应包含 indices 数组")
        for row in parsed["indices"]:
            kind = row.get("asset_class", "unknown")
            if kind not in {"equity", "other", "unknown"}:
                raise DataError("指数目录资产类型必须为 equity、other 或 unknown")
            self.register(row["code"], row["name"], row.get("aliases", []), kind)

    def identify(self, label):
        label = str(label).strip()
        code = label.upper()
        if code in self.names:
            return code, self.names[code]
        candidates = self.lookup.get(index_key(label), set())
        if len(candidates) == 1:
            code = next(iter(candidates))
            return code, self.names[code]
        if not candidates and INDEX_CODE.fullmatch(code):
            return code, label
        return None, label

    def choice(self, fund, requested=None):
        if requested:
            code, name = self.identify(requested)
            return self.selected(code, name, "specified")

        category = fund.get("fund_type") or ""
        if "指数" in category:
            label = fund.get("tracking_index_code") or fund.get("tracking_index_name")
            if label:
                code, name = self.identify(label)
                if "债券" in category or self.kinds.get(code) == "other":
                    return {"status": "needs_benchmark", "index_code": code, "index_name": name,
                            "source": "tracking", "reason": "跟踪标的为非权益指数，请指定权益比较指数"}
                return self.selected(code, name, "tracking")

        formula = fund.get("performance_benchmark") or ""
        equities, unverified = [], []
        for part in split_components(formula):
            if not part:
                continue
            name, weight = component(part)
            code, label = self.identify(name)
            kind = self.kinds.get(code, asset_kind(name))
            candidate = {"index_name": label, "index_code": code, "weight_pct": weight}
            if kind == "equity":
                equities.append(candidate)
            elif kind == "unknown":
                unverified.append(candidate)

        chosen = None
        if len(equities) == 1:
            chosen = equities[0]
        elif equities and all(item["weight_pct"] is not None for item in equities):
            ordered = sorted(equities, key=lambda item: item["weight_pct"], reverse=True)
            if ordered[0]["weight_pct"] > ordered[1]["weight_pct"]:
                chosen = ordered[0]

        if chosen and unverified:
            if chosen["weight_pct"] is None or any(
                item["weight_pct"] is None or item["weight_pct"] >= chosen["weight_pct"]
                for item in unverified
            ):
                chosen = None
        if chosen is None:
            return {"status": "needs_benchmark", "source": "performance", "formula": formula,
                    "candidates": equities + unverified,
                    "reason": "无法唯一确认权重最高的权益指数，请指定比较指数"}
        result = self.selected(chosen["index_code"], chosen["index_name"], "performance")
        return {**result, "formula": formula, "component_weight_pct": chosen["weight_pct"]}

    def selected(self, code, name, source):
        labeled = {"index_code": code, "index_name": name, "source": source}
        if code is None:
            candidates = sorted(self.lookup.get(index_key(name), set()))
            return {"status": "needs_benchmark", **labeled, "candidates": candidates,
                    "reason": "指数尚未唯一匹配，请指定完整指数代码"}
        if self.kinds.get(code) == "other":
            return {"status": "needs_benchmark", **labeled, "reason": "请指定权益比较指数"}
        return {"status": "selected", **labeled}

    @staticmethod
    def load_online(path):
        payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(payload, list) or not payload:
            raise DataError("在线基准文件应包含完整的 MCP 分页响应数组")
        groups = {}
        version = None
        for wrapped in payload:
            if not isinstance(wrapped, dict) or wrapped.get("isError"):
                raise DataError("在线基准响应包含错误或不完整结果")
            page = wrapped.get("structuredContent", wrapped)
            query = page.get("query", {})
            if (page.get("dataset") != "constituents" or page.get("delivery") != "inline"
                    or not page.get("data_version") or query.get("codes") or query.get("start") or query.get("end")):
                raise DataError("请提供按指数和日期查询的全成分在线分页")
            if version and version != page["data_version"]:
                raise DataError("在线基准的分页数据版本不一致")
            version = page["data_version"]
            if query.get("data_version") != version:
                raise DataError("在线基准请求与响应的数据版本不一致")
            code = query.get("index_code")
            requested = query.get("date")
            if not code or not isinstance(requested, str):
                raise DataError("在线基准分页缺少指数代码或查询日期")
            pages = groups.setdefault((code.upper(), requested), {})
            offset = page.get("offset")
            if (type(offset) is not int or offset < 0 or offset in pages or query.get("offset") != offset
                    or query.get("limit") != page.get("limit")):
                raise DataError("在线基准分页位置重复或口径不一致")
            pages[offset] = page

        snapshots = {}
        for (code, requested), pages in groups.items():
            rows = []
            total = pages.get(0, {}).get("total_rows")
            if type(total) is not int or total <= 0:
                raise DataError("在线基准分页缺失或无成分数据")
            for offset, page in sorted(pages.items()):
                portion = page.get("rows")
                if (offset != len(rows) or page.get("total_rows") != total or not isinstance(portion, list)
                        or not portion or len(portion) != page.get("returned_rows")):
                    raise DataError("在线基准分页缺失或行数不一致")
                rows.extend(portion)
                following = len(rows) if len(rows) < total else None
                expected = {**page["query"], "offset": following} if following is not None else None
                if page.get("next_offset") != following or page.get("next_request") != expected:
                    raise DataError("在线基准分页链不完整")
            if len(rows) != total or any(r.get("index", "").upper() != code for r in rows):
                raise DataError("在线基准成分行数或指数代码不一致")
            dates = {str(r.get("date")) for r in rows}
            if len(dates) != 1:
                raise DataError("在线基准文件必须提供单一实际快照日")
            actual = dates.pop()
            if not actual.startswith(requested):
                raise DataError("在线基准快照日期与查询日期不一致")
            key = code, actual
            if key in snapshots and snapshots[key]["rows"] != rows:
                raise DataError("同一在线快照在文件中存在冲突记录")
            snapshots[key] = {"date": actual, "rows": rows, "source": "xyquant", "data_version": version}
        return snapshots

    def snapshot(self, code, period):
        available = [item for (key, day), item in self.online.items()
                     if key == code and day[:7] == period[:7] and day <= period]
        if available:
            return max(available, key=lambda item: item["date"])
        if self.online_supplied or not self.local:
            return None
        schema = pq.read_schema(self.local)
        date_type = schema.field("date").type
        filters = self.month_filters(period, date_type)
        columns = ["date", "index", "wind_code", "sec_name", "i_weight"]
        table = pq.read_table(self.local, columns=columns, filters=[*filters, ("index", "=", code)])
        if not len(table):
            month = pq.read_table(self.local, columns=columns, filters=filters)
            if len(month):
                table = month.filter(pc.equal(pc.utf8_upper(month["index"]), code))
        if not len(table):
            return None
        rows = table.to_pylist()
        actual = max(self.iso_day(row["date"]) for row in rows)
        return {"date": actual, "rows": [row for row in rows if self.iso_day(row["date"]) == actual],
                "source": "local"}

    @staticmethod
    def iso_day(value):
        if isinstance(value, datetime):
            return value.date().isoformat()
        if isinstance(value, date):
            return value.isoformat()
        if isinstance(value, str):
            return date.fromisoformat(value).isoformat()
        raise DataError("指数成分日期须为日期类型或 ISO 日期字符串")

    @staticmethod
    def month_filters(period, date_type):
        end = date.fromisoformat(period)
        start = end.replace(day=1)
        if pa.types.is_timestamp(date_type):
            return [("date", ">=", datetime.combine(start, time.min)), ("date", "<=", datetime.combine(end, time.max))]
        if pa.types.is_string(date_type) or pa.types.is_large_string(date_type):
            return [("date", ">=", start.isoformat()), ("date", "<=", end.isoformat())]
        if pa.types.is_date(date_type):
            return [("date", ">=", start), ("date", "<=", end)]
        raise DataError("指数成分日期须为日期类型或 ISO 日期字符串")

    def stock_names(self, period, codes, snapshot=None):
        names = {}
        if snapshot:
            names = self.unique_names(snapshot["rows"], set(codes))
        missing = set(codes) - names.keys()
        if not missing or not self.local or self.online_supplied:
            return names
        field = pq.read_schema(self.local).field("date")
        month = pq.read_table(self.local, columns=["date", "wind_code", "sec_name"],
                              filters=self.month_filters(period, field.type))
        candidates = {}
        for row in month.to_pylist():
            code = security_key(row["wind_code"])
            if code not in missing or not row["sec_name"]:
                continue
            day = self.iso_day(row["date"])
            if code not in candidates or day > candidates[code][0]:
                candidates[code] = day, {row["sec_name"]}
            elif day == candidates[code][0]:
                candidates[code][1].add(row["sec_name"])
        return {**names, **{code: next(iter(values)) for code, (_, values) in candidates.items() if len(values) == 1}}

    @staticmethod
    def unique_names(rows, codes):
        candidates = {}
        for row in rows:
            code = security_key(row["wind_code"])
            if code in codes and row.get("sec_name"):
                candidates.setdefault(code, set()).add(row["sec_name"])
        return {code: next(iter(names)) for code, names in candidates.items() if len(names) == 1}
