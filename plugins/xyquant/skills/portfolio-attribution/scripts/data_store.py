"""One read-only, date-filtered data layer for both attribution engines."""
from pathlib import Path
import hashlib
import json
import sys
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from xyquant_flat import Dataset
sys.path.pop(0)

FACTORS = ["Size", "Beta", "Momentum", "ResidualVolatility", "NonlinearSize", "BookToPrice",
           "Liquidity", "EarningsYield", "Growth", "Leverage"]
FREQUENCIES = {"daily": "daily", "日频": "daily", "日": "daily", "weekly": "weekly", "周频": "weekly", "周": "weekly",
               "monthly": "monthly", "月频": "monthly", "月": "monthly"}


class DataError(ValueError):
    def __init__(self, message, **details):
        super().__init__(message)
        self.details = details


def require(condition, message, **details):
    if not condition:
        raise DataError(message, **details)


def fingerprint(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1024*1024), b""):
            h.update(block)
    return {"path": str(path), "bytes": Path(path).stat().st_size, "sha256": h.hexdigest()}


def schedule(calendar, start, end, frequency):
    d = pd.DatetimeIndex(calendar)
    require(len(d)>2 and d.is_monotonic_increasing and not d.has_duplicates, "交易日历需完整、升序、无重复")
    require(start <= end, "起始日期不能晚于结束日期")
    require(d.min() < start and d.max() > end, "交易日历需要覆盖请求起点之前和终点之后")
    if frequency == "daily":
        return [(d[i-1], d[i]) for i in range(1, len(d)) if start <= d[i] <= end]
    code = "W-SUN" if frequency == "weekly" else "M"
    labels = d.to_period(code)
    require(labels[0] < start.to_period(code) and labels[-1] > end.to_period(code),
            "周/月日历需覆盖请求前后各一周期，以确认完整周期")
    groups = [(key, d[labels == key]) for key in labels.unique()]
    result = [(groups[i-1][1][-1], groups[i][1][-1]) for i in range(1, len(groups)-1)
              if start <= groups[i][1][0] and groups[i][1][-1] <= end]
    require(result, "区间内没有完整周期")
    return result


class Store:
    def __init__(self, root, *, flat_project=None, holdings_only=False):
        self.sources = {}
        self.flat_project = flat_project
        self.foundation = {}
        if root is None:
            require(flat_project is not None and not holdings_only, "无持仓模式需要提供基础数据项目")
        else:
            self.root = Path(root).resolve()
            p = self.path("catalog.json")
            self.catalog = json.loads(p.read_text(encoding="utf-8-sig"))
            require(self.catalog.get("schema_version") == 1, "不支持的数据清单版本")
            self.sources[str(p)] = fingerprint(p)
        if not holdings_only:
            calendar = (self.read_flat(self.dataset("trading-calendar"))
                        if flat_project is not None else self.read(self.catalog["calendar"]))
            self.calendar = pd.DatetimeIndex(calendar["date"])

    def dataset(self, name):
        dataset = Dataset(self.flat_project, name)
        self.foundation[name] = dataset.pin()
        return dataset

    def path(self, relative):
        p = (self.root / relative).resolve()
        require(p.is_relative_to(self.root), "数据路径越界", path=str(relative))
        require(p.is_file(), "缺少数据文件", path=str(relative))
        return p

    def read(self, relative, start=None, end=None, columns=None):
        return self.read_path(self.path(relative), start, end, columns)

    def read_flat(self, dataset, name=None, start=None, end=None, columns=None):
        path, expected = dataset.file(name)
        return self.read_path(path, start, end, columns, expected)

    def read_path(self, p, start=None, end=None, columns=None, expected=None):
        require(p.suffix == ".parquet", "统一数据层只读取 Parquet", path=str(p))
        before = fingerprint(p)
        if expected is not None:
            require(all(before[k] == expected[k] for k in ("bytes", "sha256")), "inputs/datasets 文件校验失败", path=str(p))
        if str(p) in self.sources:
            require(before == self.sources[str(p)], "运行期间源文件发生变化", path=str(p))
        filters = []
        if start is not None:
            filters.append(("date", ">=", pd.Timestamp(start)))
        if end is not None:
            filters.append(("date", "<=", pd.Timestamp(end)))
        frame = pd.read_parquet(p, columns=columns, filters=filters or None)
        require(before == fingerprint(p), "读取期间源文件发生变化", path=str(p))
        self.sources[str(p)] = before
        if "date" in frame:
            frame["date"] = pd.to_datetime(frame["date"])
        return frame

    def panel(self, files, start, end, columns):
        frames = [self.read(f, start, end, ["date", "stock_code", *columns]) for f in files]
        frames = [f for f in frames if len(f)>0]
        require(frames,"请求范围没有面板数据")
        f = pd.concat(frames, ignore_index=True)
        require(not f.duplicated(["date", "stock_code"]).any(), "面板日期/股票重复")
        require(len(f)>0, "请求范围没有面板数据")
        return f

    def flat_panel(self, dataset, start, end, columns):
        files = dataset.years(start.date().isoformat(), end.date().isoformat())
        frames = [self.read_flat(dataset, name, start, end, ["date", "stock_code", *columns]) for name in files]
        frame = pd.concat(frames, ignore_index=True)
        require(len(frame) > 0 and not frame.duplicated(["date", "stock_code"]).any(), "基础数据面板为空或日期/股票重复")
        return frame

    def resolve(self, kind, requested, frequency):
        entries = self.catalog[kind]
        target = str(requested).strip().casefold()
        found = [name for name, spec in entries.items()
                 if target in {str(x).strip().casefold() for x in [name, *spec.get("aliases", [])]}]
        require(len(found)==1, "名称不存在或不唯一", requested=requested, available=list(entries))
        name = found[0]
        spec = entries[name]
        require(frequency in spec.get("frequencies", ["daily", "weekly", "monthly"]),
                "组合没有该频率的真实持仓", name=name, available=spec.get("frequencies"))
        return name, spec

    def load_market(self, low, high, barra):
        market_columns = ["return", "float_cap"] if barra else ["return"]
        if self.flat_project is not None:
            self.market = self.flat_panel(self.dataset("attribution-market"), low, high, market_columns)
        else:
            self.market = self.panel(self.catalog["market"], low, high, market_columns + (["eligible"] if barra else []))
        require(set(self.calendar[(self.calendar>=low)&(self.calendar<=high)]).issubset(set(self.market.date)),
                "日收益面板缺少交易日")
        self.daily_returns = self.market.pivot(index="date", columns="stock_code", values="return").astype(float)
        require(not np.isinf(self.daily_returns.to_numpy()).any() and not (self.daily_returns < -1).any().any(), "日收益数值无效")

    def prepare(self, portfolio, benchmark, start, end, frequency, barra=False, brinson=False):
        self.periods = schedule(self.calendar, start, end, frequency)
        require(self.periods, "没有可分析的周期")
        self.portfolio, ps = self.resolve("portfolios", portfolio, frequency)
        self.benchmark, bs = self.resolve("benchmarks", benchmark, frequency)
        low, high = self.periods[0][0], self.periods[-1][1]
        self.snapshots = self.read(self.catalog["snapshots"], low, high)
        self.holdings = {"portfolio": self.read(ps["path"], low, high), "benchmark": self.read(bs["path"], low, high)}
        self.load_market(low, high, barra)
        self.method_errors = {}
        if barra:
            try:
                self.exposures = (self.flat_panel(self.dataset("barra-exposures"), low, self.periods[-1][0], FACTORS)
                                  if self.flat_project is not None else self.panel(self.catalog["exposures"], low, high, FACTORS))
            except (DataError, KeyError, ValueError) as e:
                self.method_errors["barra"] = {"message": str(e), "details": getattr(e,"details",{})}
        if brinson:
            try:
                if self.flat_project is not None:
                    industry = self.dataset("industry-classification")
                    require(industry.start <= low.date().isoformat(), "历史行业未覆盖首个期初")
                    last = pd.Timestamp(industry.end).to_period("M") + 1
                    require(self.periods[-1][0].to_period("M") <= last, "历史行业截至日期过早，不能用旧分类填补")
                    self.industry = self.read_flat(industry, end=high)
                else:
                    self.industry = self.read(self.catalog["industry"], end=high)
                require(not self.industry.duplicated(["date", "stock_code"]).any(), "行业日期/股票重复")
                g = self.industry.pivot(index="date", columns="stock_code", values="industry").replace("", np.nan)
                targets = pd.DatetimeIndex([p[0] for p in self.periods])
                self.industry_aligned = g.reindex(g.index.union(targets)).sort_index().ffill().reindex(targets)
            except (DataError, KeyError, ValueError) as e:
                self.method_errors["brinson"] = {"message": str(e), "details": getattr(e,"details",{})}

    def weights(self, kind, date):
        name = self.portfolio if kind == "portfolio" else self.benchmark
        snapshots = self.snapshots
        snap = snapshots[(snapshots.kind==kind)&(snapshots.name==name)&(snapshots.date==date)]
        require(len(snap)==1 and bool(snap.iloc[0].valid), "缺少有效期初权重快照", kind=kind, name=name, date=str(date.date()))
        f = self.holdings[kind]
        row = f[f.date==date].set_index("stock_code").weight.astype(float)
        require(not row.index.has_duplicates and len(row)>0 and np.isfinite(row).all() and (row>0).all(), "权重快照异常")
        require(np.isclose(row.sum(), snap.iloc[0].total, rtol=1e-10, atol=1e-12), "稀疏权重合计与快照不符")
        return row/row.sum(), {"kind": kind, "date": str(date.date()), "raw_equity_sum": float(row.sum()), "removed_cash": float(snap.iloc[0].cash)}

    def period_return(self, t0, t1):
        expected = self.calendar[(self.calendar>t0)&(self.calendar<=t1)]
        raw = self.daily_returns.reindex(expected)
        require(len(expected)>0, "区间没有交易日")
        # skipna=False preserves missing daily observations, including delisting gaps.
        return (1+raw).prod(axis=0, skipna=False)-1

    def barra_inputs(self, date):
        f = self.exposures
        x = f[f.date==date].set_index("stock_code")[FACTORS].astype(float)
        m = self.market[self.market.date==date].set_index("stock_code")
        require(len(x)>0 and len(m)>0, "缺少期初风格或市场快照", date=str(date.date()))
        return x, m.float_cap.astype(float), m.eligible.astype(float) if self.flat_project is None else None

    def verify_unchanged(self):
        for p, fp in self.sources.items():
            require(fingerprint(Path(p))==fp, "计算期间输入发生变化", path=p)
