"""Parameter validation and unified logical input contract for factor-lab (aligned with frozen Engine API v1.0)."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import date
import re
from typing import Any

import numpy as np
import pandas as pd

SCHEMA_VERSION = "factor-lab-1.0"
OBS_FREQUENCIES = ("daily", "weekly", "monthly", "quarterly")
REBALANCE_FREQUENCIES = ("daily", "weekly", "biweekly", "monthly", "quarterly", "every_n")
EXECUTION_MODES = ("close_to_close", "next_close_to_close")
NEUTRALIZE_MODES = ("raw", "industry", "market_cap", "industry_cap", "barra", "industry_barra")
KNOWN_POOLS = ("all_a", "hs300", "zz500", "zz1000", "zz2000", "cyb", "kc50", "custom")

FACTOR_REQUIRED_COLS = ("date", "stock_code", "factor", "value")
MARKET_REQUIRED_COLS = ("date", "stock_code", "adj_close", "listed")
MARKET_OPTIONAL_COLS = ("industry", "float_cap")
POOL_REQUIRED_COLS = ("date", "stock_code", "pool")

CODE_RE = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$")


class LabValidationError(ValueError):
    """Raised when CLI parameters, config, or logical input tables violate contract."""


def validate_iso_date(value: Any, field_name: str = "date") -> str:
    if not isinstance(value, str) or not ISO_DATE_RE.fullmatch(value.strip()):
        raise LabValidationError(f"{field_name} 必须为 ISO 日期 YYYY-MM-DD")
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError as exc:
        raise LabValidationError(f"{field_name} 不是合法日历日期: {value}") from exc


def validate_stock_code(value: Any) -> str:
    if not isinstance(value, str):
        raise LabValidationError("stock_code 必须为带交易所后缀的字符串，如 000001.SZ")
    code = value.strip().upper()
    if not CODE_RE.fullmatch(code):
        raise LabValidationError(f"stock_code 必须为带后缀的 6 位 A 股代码 (如 000001.SZ): {value}")
    return code


def validate_safe_id(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not SAFE_ID_RE.fullmatch(value.strip()):
        raise LabValidationError(f"{field_name} 须为 1-160 位非敏感标识 (字母数字及 ._-) ")
    return value.strip()


def normalize_neutralization_mode(mode: str) -> str:
    m = (mode or "").strip().lower()
    if m == "none":
        m = "raw"
    if m not in NEUTRALIZE_MODES:
        raise LabValidationError(f"neutralization_modes 仅支持 {', '.join(NEUTRALIZE_MODES)}")
    return m


@dataclass(frozen=True)
class PoolSpec:
    name: str
    codes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        raw_name = (self.name or "").strip().lower()
        if not raw_name:
            raise LabValidationError("股票池名称不能为空")
        if raw_name not in KNOWN_POOLS and not SAFE_ID_RE.fullmatch(raw_name):
            raise LabValidationError(f"不支持的股票池标识: {self.name}")
        norm_codes = tuple(sorted({validate_stock_code(c) for c in self.codes}))
        if raw_name == "custom" and not norm_codes:
            raise LabValidationError("custom 股票池必须提供至少一只带后缀的股票代码")
        if raw_name != "custom" and norm_codes:
            raise LabValidationError(f"非 custom 股票池 ({raw_name}) 不应附带静态 codes")
        object.__setattr__(self, "name", raw_name)
        object.__setattr__(self, "codes", norm_codes)


@dataclass(frozen=True)
class CostConfig:
    """Aligned with frozen Engine CostModel (buy_fee, sell_fee, stamp_duty, slippage_bps, short_borrow_annual)."""
    buy_fee: float = 0.0003
    sell_fee: float = 0.0003
    stamp_duty: float = 0.0005
    slippage_bps: float = 5.0
    short_borrow_annual: float = 0.0
    note: str = "理论收盘成交叠加按换手比例计提费率；忽略涨跌停、停牌、最小交易单位及市场冲击。"

    def __post_init__(self) -> None:
        for attr, hi in (("buy_fee", 0.05), ("sell_fee", 0.05), ("stamp_duty", 0.05), ("short_borrow_annual", 0.5)):
            val = getattr(self, attr)
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not np.isfinite(val) or val < 0 or val > hi:
                raise LabValidationError(f"{attr} 必须为 [0, {hi}] 内的有限数值")
            object.__setattr__(self, attr, float(val))
        if isinstance(self.slippage_bps, bool) or not isinstance(self.slippage_bps, (int, float)) or not np.isfinite(self.slippage_bps) or not (0 <= self.slippage_bps <= 500):
            raise LabValidationError("slippage_bps 必须在 [0, 500] 范围内")
        object.__setattr__(self, "slippage_bps", float(self.slippage_bps))

    @property
    def buy_total_rate(self) -> float:
        return self.buy_fee + self.slippage_bps / 10000.0

    @property
    def sell_total_rate(self) -> float:
        return self.sell_fee + self.stamp_duty + self.slippage_bps / 10000.0

    @property
    def round_trip_bps(self) -> float:
        return (self.buy_total_rate + self.sell_total_rate) * 10000.0


@dataclass(frozen=True)
class LabCLIConfig:
    """CLI & multi-factor orchestration config mapping 1:1 to frozen Engine LabConfig + SnapshotMeta."""
    factors: tuple[str, ...]
    start: str
    end: str
    obs_freq: str = "monthly"
    rebalance_freq: str = "monthly"
    rebalance_every_n: int | None = None
    closed_natural_periods: bool = True
    execution_mode: str = "close_to_close"
    pools: tuple[PoolSpec, ...] = field(default_factory=lambda: (PoolSpec("all_a"),))
    quantiles: tuple[int, ...] = (5,)
    neutralization_modes: tuple[str, ...] = ("raw", "industry_cap")
    horizons: tuple[int, ...] = (1, 5, 10, 20)
    rolling_window: int = 12
    recent_window: int = 12
    autocorr_lags: tuple[int, ...] = (1, 5, 20)
    min_stocks: int = 20
    same_scope: bool = True
    direction: dict[str, int] = field(default_factory=dict)
    cost: CostConfig = field(default_factory=CostConfig)
    snapshot_version: str | None = None
    as_of_date: str | None = None
    calendar_through: str | None = None
    price_through: str | None = None
    data_origin: str = "local_logical"
    benchmark_name: str | None = None
    barra_columns: tuple[str, ...] = ()
    include_legacy_rankic: bool = False

    def __post_init__(self) -> None:
        start = validate_iso_date(self.start, "start")
        end = validate_iso_date(self.end, "end")
        if start > end:
            raise LabValidationError("start 不能晚于 end")
        object.__setattr__(self, "start", start)
        object.__setattr__(self, "end", end)

        if not self.factors:
            raise LabValidationError("至少需要指定一个因子")
        cleaned_factors = []
        seen = set()
        for f in self.factors:
            if not isinstance(f, str) or not f.strip() or len(f.strip()) > 200:
                raise LabValidationError("因子名必须为 1-200 字符的非空字符串")
            name = f.strip()
            if name not in seen:
                seen.add(name)
                cleaned_factors.append(name)
        object.__setattr__(self, "factors", tuple(cleaned_factors))

        obs_f = (self.obs_freq or "").strip().lower()
        if obs_f not in OBS_FREQUENCIES:
            raise LabValidationError(f"obs_freq 仅支持 {', '.join(OBS_FREQUENCIES)}")
        object.__setattr__(self, "obs_freq", obs_f)

        reb_f = (self.rebalance_freq or "").strip().lower()
        if reb_f not in REBALANCE_FREQUENCIES:
            raise LabValidationError(f"rebalance_freq 仅支持 {', '.join(REBALANCE_FREQUENCIES)}")
        object.__setattr__(self, "rebalance_freq", reb_f)
        if reb_f == "every_n":
            if self.rebalance_every_n is None or isinstance(self.rebalance_every_n, bool) or self.rebalance_every_n < 1:
                raise LabValidationError("rebalance_freq=every_n 时必须指定正整数 rebalance_every_n")

        exec_m = (self.execution_mode or "").strip().lower()
        if exec_m not in EXECUTION_MODES:
            raise LabValidationError(f"execution_mode 仅支持 {', '.join(EXECUTION_MODES)}")
        object.__setattr__(self, "execution_mode", exec_m)

        if not self.pools:
            raise LabValidationError("至少需要指定一个股票池")
        pool_specs = []
        seen_pools = set()
        for p in self.pools:
            spec = p if isinstance(p, PoolSpec) else PoolSpec(name=p["name"], codes=tuple(p.get("codes", ())))
            key = (spec.name, spec.codes)
            if key not in seen_pools:
                seen_pools.add(key)
                pool_specs.append(spec)
        object.__setattr__(self, "pools", tuple(pool_specs))

        q_list = []
        for q in (self.quantiles if isinstance(self.quantiles, (tuple, list)) else (self.quantiles,)):
            if isinstance(q, bool) or not isinstance(q, int) or not (2 <= q <= 20):
                raise LabValidationError("quantiles 每项必须为 2 到 20 之间的整数")
            if q not in q_list:
                q_list.append(q)
        if not q_list:
            q_list = [5]
        object.__setattr__(self, "quantiles", tuple(sorted(q_list)))

        modes = []
        for mode in self.neutralization_modes:
            nm = normalize_neutralization_mode(mode)
            if nm not in modes:
                modes.append(nm)
        if not modes:
            modes = ["raw"]
        object.__setattr__(self, "neutralization_modes", tuple(modes))

        horizons = []
        for h in self.horizons:
            if isinstance(h, bool) or not isinstance(h, int) or h < 1 or h > 252:
                raise LabValidationError("horizons 每项必须为 1 到 252 之间的整数")
            if h not in horizons:
                horizons.append(h)
        if not horizons:
            horizons = [1]
        object.__setattr__(self, "horizons", tuple(sorted(horizons)))

        for attr in ("rolling_window", "recent_window"):
            val = getattr(self, attr)
            if isinstance(val, bool) or not isinstance(val, int) or val < 2:
                raise LabValidationError(f"{attr} 必须为 >= 2 的整数")

        lags = []
        for lg in self.autocorr_lags:
            if isinstance(lg, bool) or not isinstance(lg, int) or lg < 1 or lg > 252:
                raise LabValidationError("autocorr_lags 每项必须为正整数")
            if lg not in lags:
                lags.append(lg)
        object.__setattr__(self, "autocorr_lags", tuple(sorted(lags)) if lags else (1, 5))

        if isinstance(self.min_stocks, bool) or not isinstance(self.min_stocks, int) or self.min_stocks < 3:
            raise LabValidationError("min_stocks 必须为 >= 3 的整数")

        if not isinstance(self.same_scope, bool):
            raise LabValidationError("same_scope 必须为布尔值")

        norm_dir: dict[str, int] = {}
        for k, v in (self.direction or {}).items():
            if v in (1, "+1", "descending", "raw"):
                norm_dir[k] = 1
            elif v in (-1, "-1", "ascending"):
                norm_dir[k] = -1
            else:
                raise LabValidationError(f"因子 {k} 的方向仅支持 1/-1 或 descending/ascending")
        object.__setattr__(self, "direction", norm_dir)

        cost = self.cost if isinstance(self.cost, CostConfig) else CostConfig(**self.cost)
        object.__setattr__(self, "cost", cost)

        if self.snapshot_version is not None:
            object.__setattr__(self, "snapshot_version", validate_safe_id(self.snapshot_version, "snapshot_version"))
        for d_attr in ("as_of_date", "calendar_through", "price_through"):
            d_val = getattr(self, d_attr)
            if d_val is not None:
                object.__setattr__(self, d_attr, validate_iso_date(d_val, d_attr))
        object.__setattr__(self, "barra_columns", tuple(str(c).strip() for c in self.barra_columns if str(c).strip()))

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["factors"] = list(self.factors)
        data["neutralization_modes"] = list(self.neutralization_modes)
        data["quantiles"] = list(self.quantiles)
        data["horizons"] = list(self.horizons)
        data["autocorr_lags"] = list(self.autocorr_lags)
        data["barra_columns"] = list(self.barra_columns)
        data["pools"] = [{"name": p.name, "codes": list(p.codes)} for p in self.pools]
        return data

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "LabCLIConfig":
        if not isinstance(payload, dict):
            raise LabValidationError("配置必须为 JSON 对象")
        raw_factors = payload.get("factors")
        if raw_factors is None and payload.get("factor_name"):
            raw_factors = [payload["factor_name"]]
        if isinstance(raw_factors, str):
            raw_factors = [x.strip() for x in raw_factors.split(",") if x.strip()]

        raw_pools = payload.get("pools") or payload.get("universes")
        if raw_pools is None:
            single_pool = payload.get("pool", "all_a")
            codes = payload.get("codes", ())
            raw_pools = [{"name": single_pool, "codes": codes}]
        parsed_pools = []
        for item in raw_pools:
            if isinstance(item, str):
                parsed_pools.append(PoolSpec(name=item))
            elif isinstance(item, dict):
                parsed_pools.append(PoolSpec(name=item.get("name", ""), codes=tuple(item.get("codes", ()))))
            else:
                raise LabValidationError("pools 元素必须为字符串或包含 name/codes 的对象")

        raw_cost = payload.get("cost") or payload.get("cost_model") or {}
        if isinstance(raw_cost, dict):
            # Support legacy/convenience buy_bps / sell_bps shorthand
            if "buy_bps" in payload or "sell_bps" in payload or "buy_bps" in raw_cost or "sell_bps" in raw_cost:
                b_bps = float(raw_cost.get("buy_bps", payload.get("buy_bps", 0.0)))
                s_bps = float(raw_cost.get("sell_bps", payload.get("sell_bps", 0.0)))
                cost_obj = CostConfig(buy_fee=b_bps / 10000.0, sell_fee=s_bps / 10000.0, stamp_duty=0.0, slippage_bps=0.0)
            else:
                cost_obj = CostConfig(**{k: v for k, v in raw_cost.items() if k in CostConfig.__dataclass_fields__})
        else:
            cost_obj = CostConfig()

        raw_neut = payload.get("neutralization_modes", payload.get("neutralize", ("raw", "industry_cap")))
        if isinstance(raw_neut, str):
            raw_neut = [x.strip() for x in raw_neut.split(",") if x.strip()]

        raw_q = payload.get("quantiles", (5,))
        if isinstance(raw_q, int):
            raw_q = (raw_q,)
        elif isinstance(raw_q, str):
            raw_q = tuple(int(x.strip()) for x in raw_q.split(",") if x.strip())

        raw_horizons = payload.get("horizons", (1, 5, 10, 20))
        if isinstance(raw_horizons, str):
            raw_horizons = [int(x.strip()) for x in raw_horizons.split(",") if x.strip()]

        obs_freq = payload.get("obs_freq", payload.get("frequency", "monthly"))
        rebalance_freq = payload.get("rebalance_freq", obs_freq)

        return cls(
            factors=tuple(raw_factors or ()),
            start=payload.get("start", ""),
            end=payload.get("end", ""),
            obs_freq=obs_freq,
            rebalance_freq=rebalance_freq,
            rebalance_every_n=payload.get("rebalance_every_n"),
            closed_natural_periods=bool(payload.get("closed_natural_periods", True)),
            execution_mode=payload.get("execution_mode", "close_to_close"),
            pools=tuple(parsed_pools),
            quantiles=tuple(int(x) for x in raw_q),
            neutralization_modes=tuple(raw_neut),
            horizons=tuple(int(x) for x in raw_horizons),
            rolling_window=int(payload.get("rolling_window", 12)),
            recent_window=int(payload.get("recent_window", 12)),
            autocorr_lags=tuple(int(x) for x in payload.get("autocorr_lags", (1, 5, 20))),
            min_stocks=int(payload.get("min_stocks", 20)),
            same_scope=bool(payload.get("same_scope", True)),
            direction=dict(payload.get("direction") or {}),
            cost=cost_obj,
            snapshot_version=payload.get("snapshot_version") or None,
            as_of_date=payload.get("as_of_date") or payload.get("snapshot_date") or payload.get("data_as_of"),
            calendar_through=payload.get("calendar_through"),
            price_through=payload.get("price_through"),
            data_origin=str(payload.get("data_origin") or "local_logical"),
            benchmark_name=payload.get("benchmark_name"),
            barra_columns=tuple(payload.get("barra_columns") or ()),
            include_legacy_rankic=bool(payload.get("include_legacy_rankic", False)),
        )


def validate_logical_factor_frame(df: pd.DataFrame) -> dict[str, Any]:
    """Validate long-table factor contract: date, stock_code, factor, value."""
    if not isinstance(df, pd.DataFrame):
        raise LabValidationError("因子输入必须为 DataFrame")
    missing_cols = [c for c in FACTOR_REQUIRED_COLS if c not in df.columns]
    if missing_cols:
        raise LabValidationError(f"因子长表缺少必需列: {', '.join(missing_cols)}")
    if df.empty:
        return {"rows": 0, "factors": [], "missing_value_rows": 0, "duplicate_keys": 0}

    sample_dates = df["date"].dropna().astype(str).unique()
    for d in sample_dates:
        validate_iso_date(d, "factor.date")
    sample_codes = df["stock_code"].dropna().astype(str).unique()
    for c in sample_codes:
        validate_stock_code(c)

    dup_count = int(df.duplicated(subset=["date", "stock_code", "factor"]).sum())
    if dup_count > 0:
        raise LabValidationError(f"因子长表存在 {dup_count} 条重复键 (date, stock_code, factor)")

    vals = pd.to_numeric(df["value"], errors="coerce")
    missing_vals = int((~np.isfinite(vals)).sum())
    return {
        "rows": int(len(df)),
        "factors": sorted(df["factor"].dropna().astype(str).unique().tolist()),
        "date_min": str(min(sample_dates)) if len(sample_dates) else None,
        "date_max": str(max(sample_dates)) if len(sample_dates) else None,
        "missing_value_rows": missing_vals,
        "duplicate_keys": dup_count,
    }


def validate_logical_market_frame(df: pd.DataFrame) -> dict[str, Any]:
    """Validate market contract: date, stock_code, adj_close, listed + optional industry/float_cap/barra."""
    if not isinstance(df, pd.DataFrame):
        raise LabValidationError("行情输入必须为 DataFrame")
    missing_cols = [c for c in MARKET_REQUIRED_COLS if c not in df.columns]
    if missing_cols:
        raise LabValidationError(f"行情表缺少必需列: {', '.join(missing_cols)}")
    if df.empty:
        return {
            "rows": 0,
            "optional_present": [],
            "optional_missing": list(MARKET_OPTIONAL_COLS),
            "barra_columns": [],
            "missing_price_rows": 0,
            "missing_listed_rows": 0,
        }

    sample_dates = df["date"].dropna().astype(str).unique()
    for d in sample_dates:
        validate_iso_date(d, "market.date")
    sample_codes = df["stock_code"].dropna().astype(str).unique()
    for c in sample_codes:
        validate_stock_code(c)

    dup_count = int(df.duplicated(subset=["date", "stock_code"]).sum())
    if dup_count > 0:
        raise LabValidationError(f"行情表存在 {dup_count} 条重复键 (date, stock_code)")

    prices = pd.to_numeric(df["adj_close"], errors="coerce")
    listed = pd.to_numeric(df["listed"], errors="coerce")
    optional_present = [c for c in MARKET_OPTIONAL_COLS if c in df.columns]
    optional_missing = [c for c in MARKET_OPTIONAL_COLS if c not in df.columns]
    barra_cols = [c for c in df.columns if str(c).lower().startswith("barra_")]

    return {
        "rows": int(len(df)),
        "date_min": str(min(sample_dates)) if len(sample_dates) else None,
        "date_max": str(max(sample_dates)) if len(sample_dates) else None,
        "optional_present": optional_present,
        "optional_missing": optional_missing,
        "barra_columns": sorted(barra_cols),
        "missing_price_rows": int((~np.isfinite(prices) | (prices <= 0)).sum()),
        "missing_listed_rows": int((~np.isfinite(listed)).sum()),
        "missing_industry_rows": int(df["industry"].isna().sum()) if "industry" in df.columns else int(len(df)),
        "missing_float_cap_rows": (
            int((~np.isfinite(pd.to_numeric(df["float_cap"], errors="coerce")) | (pd.to_numeric(df["float_cap"], errors="coerce") <= 0)).sum())
            if "float_cap" in df.columns
            else int(len(df))
        ),
    }


def validate_logical_pool_frame(df: pd.DataFrame | None) -> dict[str, Any]:
    if df is None:
        return {"present": False, "rows": 0, "pools": []}
    missing_cols = [c for c in POOL_REQUIRED_COLS if c not in df.columns]
    if missing_cols:
        raise LabValidationError(f"股票池历史成份表缺少必需列: {', '.join(missing_cols)}")
    if df.empty:
        return {"present": True, "rows": 0, "pools": []}
    for d in df["date"].dropna().astype(str).unique():
        validate_iso_date(d, "pool.date")
    for c in df["stock_code"].dropna().astype(str).unique():
        validate_stock_code(c)
    return {
        "present": True,
        "rows": int(len(df)),
        "pools": sorted(df["pool"].dropna().astype(str).str.lower().unique().tolist()),
    }
