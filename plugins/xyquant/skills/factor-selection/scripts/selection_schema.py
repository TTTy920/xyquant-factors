"""Parameter validation and contract schema for factor-selection CLI (aligned with frozen API v1.0)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
import hashlib
import json
import re
from typing import Any

import numpy as np
import pandas as pd

SCHEMA_VERSION = "factor-selection-1.0"
OBS_FREQUENCIES = ("daily", "weekly", "monthly", "quarterly")
REBALANCE_FREQUENCIES = ("daily", "weekly", "biweekly", "monthly", "quarterly", "every_n")
EXECUTION_MODES = ("close_to_close", "next_close_to_close")
NEUTRALIZE_MODES = ("raw", "industry", "market_cap", "industry_cap", "barra", "industry_barra")
WEIGHTING_SCHEMES = ("equal", "ic", "icir")
STANDARDIZE_METHODS = ("rank_zscore", "zscore")

ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CODE_RE = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$")


class SelectionValidationError(ValueError):
    """Raised when selection configuration, split isolation, or logical inputs violate contract."""


def validate_iso_date(value: Any, field_name: str = "date") -> str:
    if not isinstance(value, str) or not ISO_DATE_RE.fullmatch(value.strip()):
        raise SelectionValidationError(f"{field_name} 必须为 ISO 日期 YYYY-MM-DD")
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError as exc:
        raise SelectionValidationError(f"{field_name} 不是合法日历日期: {value}") from exc


def validate_stock_code(value: Any) -> str:
    if not isinstance(value, str) or not CODE_RE.fullmatch(value.strip().upper()):
        raise SelectionValidationError(f"stock_code 必须为带交易所后缀的 6 位 A 股代码: {value}")
    return value.strip().upper()


def _opt_float(value: Any, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not np.isfinite(value):
        raise SelectionValidationError(f"{name} 必须为有限数值或 null")
    return float(value)


def _opt_int(value: Any, name: str, minimum: int = 1) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise SelectionValidationError(f"{name} 必须为 >= {minimum} 的整数或 null")
    return int(value)


@dataclass(frozen=True)
class SplitCLISpec:
    train_start: str
    train_end: str
    test_start: str
    test_end: str
    val_start: str | None = None
    val_end: str | None = None
    embargo_days: int = 5

    def __post_init__(self) -> None:
        tr_s = validate_iso_date(self.train_start, "train_start")
        tr_e = validate_iso_date(self.train_end, "train_end")
        te_s = validate_iso_date(self.test_start, "test_start")
        te_e = validate_iso_date(self.test_end, "test_end")
        if tr_s > tr_e:
            raise SelectionValidationError("train_start 不能晚于 train_end")
        if te_s > te_e:
            raise SelectionValidationError("test_start 不能晚于 test_end")
        vs, ve = self.val_start, self.val_end
        if (vs is None) != (ve is None):
            raise SelectionValidationError("val_start 与 val_end 必须同时提供或同时省略")
        if vs is not None and ve is not None:
            vs = validate_iso_date(vs, "val_start")
            ve = validate_iso_date(ve, "val_end")
            if vs > ve:
                raise SelectionValidationError("val_start 不能晚于 val_end")
            if tr_e >= vs:
                raise SelectionValidationError("物理隔离违规：train_end 必须严格早于 val_start")
            if ve >= te_s:
                raise SelectionValidationError("物理隔离违规：val_end 必须严格早于 test_start")
        else:
            if tr_e >= te_s:
                raise SelectionValidationError("物理隔离违规：train_end 必须严格早于 test_start")
        if isinstance(self.embargo_days, bool) or not isinstance(self.embargo_days, int) or self.embargo_days < 0:
            raise SelectionValidationError("embargo_days 必须为 >= 0 的整数")
        object.__setattr__(self, "train_start", tr_s)
        object.__setattr__(self, "train_end", tr_e)
        object.__setattr__(self, "val_start", vs)
        object.__setattr__(self, "val_end", ve)
        object.__setattr__(self, "test_start", te_s)
        object.__setattr__(self, "test_end", te_e)

    @property
    def selection_as_of(self) -> str:
        return self.val_end or self.train_end


@dataclass(frozen=True)
class RollingCLISpec:
    train_window_days: int = 120
    test_window_days: int = 20
    step_days: int = 20
    embargo_days: int = 5
    expanding: bool = False
    val_window_days: int = 0

    def __post_init__(self) -> None:
        for attr, lo in (
            ("train_window_days", 10),
            ("test_window_days", 5),
            ("step_days", 1),
            ("embargo_days", 0),
            ("val_window_days", 0),
        ):
            val = getattr(self, attr)
            if isinstance(val, bool) or not isinstance(val, int) or val < lo:
                raise SelectionValidationError(f"{attr} 必须为 >= {lo} 的整数")
        if not isinstance(self.expanding, bool):
            raise SelectionValidationError("expanding 必须为布尔值")


@dataclass(frozen=True)
class CriteriaCLISpec:
    allowed_categories: tuple[str, ...] | None = None
    max_per_category: int | None = None
    min_valid_periods: int = 20
    min_coverage: float | None = 0.5
    min_mean_valid_stocks: float | None = None
    min_abs_rank_ic: float | None = 0.01
    min_rank_icir: float | None = 0.1
    min_positive_ratio: float | None = 0.5
    min_nw_tstat: float | None = None
    min_monotonicity: float | None = None
    min_long_net_ann_return: float | None = None
    min_long_net_sharpe: float | None = None
    min_yearly_positive_fraction: float | None = None
    min_yearly_rank_ic: float | None = None
    min_recent_rank_ic: float | None = None
    min_recent_rank_icir: float | None = None
    max_long_turnover: float | None = None
    require_complete_portfolio: bool = True
    max_cs_corr: float | None = 0.7
    max_ret_corr: float | None = 0.7
    min_corr_periods: int = 10
    enable_incremental_test: bool = True
    min_incremental_ic: float | None = 0.005
    min_incremental_icir: float | None = None
    min_incremental_nw_tstat: float | None = None
    max_selected: int | None = None

    def __post_init__(self) -> None:
        if self.allowed_categories is not None:
            cats = tuple(sorted({str(c).strip() for c in self.allowed_categories if str(c).strip()}))
            object.__setattr__(self, "allowed_categories", cats or None)
        object.__setattr__(self, "max_per_category", _opt_int(self.max_per_category, "max_per_category", 1))
        if isinstance(self.min_valid_periods, bool) or not isinstance(self.min_valid_periods, int) or self.min_valid_periods < 2:
            raise SelectionValidationError("min_valid_periods 必须为 >= 2 的整数")
        if isinstance(self.min_corr_periods, bool) or not isinstance(self.min_corr_periods, int) or self.min_corr_periods < 2:
            raise SelectionValidationError("min_corr_periods 必须为 >= 2 的整数")
        object.__setattr__(self, "max_selected", _opt_int(self.max_selected, "max_selected", 1))
        for attr in (
            "min_coverage", "min_mean_valid_stocks", "min_abs_rank_ic", "min_rank_icir",
            "min_positive_ratio", "min_nw_tstat", "min_monotonicity", "min_long_net_ann_return",
            "min_long_net_sharpe", "min_yearly_positive_fraction", "min_yearly_rank_ic",
            "min_recent_rank_ic", "min_recent_rank_icir", "max_long_turnover",
            "max_cs_corr", "max_ret_corr", "min_incremental_ic", "min_incremental_icir",
            "min_incremental_nw_tstat",
        ):
            object.__setattr__(self, attr, _opt_float(getattr(self, attr), attr))


@dataclass(frozen=True)
class SelectionCLIConfig:
    target_horizon: int = 5
    universe: str = "all_a"
    neutralization_mode: str = "raw"
    obs_freq: str = "weekly"
    rebalance_freq: str = "weekly"
    execution_mode: str = "next_close_to_close"
    quantile_groups: int = 5
    min_stocks: int = 20
    rolling_window: int = 20
    recent_window: int = 20
    weighting_scheme: str = "icir"
    standardize_method: str = "rank_zscore"
    min_factor_availability: float = 0.5
    score_weights: tuple[float, float, float] = (0.5, 0.3, 0.2)
    allow_short_embargo: bool = False
    buy_fee: float = 0.0003
    sell_fee: float = 0.0003
    stamp_duty: float = 0.0005
    slippage_bps: float = 5.0
    short_borrow_annual: float = 0.0
    criteria: CriteriaCLISpec = field(default_factory=CriteriaCLISpec)
    split: SplitCLISpec | None = None
    rolling: RollingCLISpec | None = None
    candidate_factors: tuple[str, ...] = ()
    factor_categories: dict[str, str] = field(default_factory=dict)
    baseline_factors: tuple[str, ...] = ()
    fixed_directions: dict[str, int] = field(default_factory=dict)
    snapshot_version: str = "local_logical_unverified"
    data_origin: str = "local_logical"
    barra_columns: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if isinstance(self.target_horizon, bool) or not isinstance(self.target_horizon, int) or not (1 <= self.target_horizon <= 252):
            raise SelectionValidationError("target_horizon 必须为 1-252 的整数")
        nm = (self.neutralization_mode or "raw").strip().lower()
        if nm == "none":
            nm = "raw"
        if nm not in NEUTRALIZE_MODES:
            raise SelectionValidationError(f"neutralization_mode 仅支持 {', '.join(NEUTRALIZE_MODES)}")
        object.__setattr__(self, "neutralization_mode", nm)
        if self.obs_freq not in OBS_FREQUENCIES:
            raise SelectionValidationError(f"obs_freq 仅支持 {', '.join(OBS_FREQUENCIES)}")
        if self.rebalance_freq not in REBALANCE_FREQUENCIES:
            raise SelectionValidationError(f"rebalance_freq 仅支持 {', '.join(REBALANCE_FREQUENCIES)}")
        if self.execution_mode not in EXECUTION_MODES:
            raise SelectionValidationError(f"execution_mode 仅支持 {', '.join(EXECUTION_MODES)}")
        if self.weighting_scheme not in WEIGHTING_SCHEMES:
            raise SelectionValidationError(f"weighting_scheme 仅支持 {', '.join(WEIGHTING_SCHEMES)}")
        if self.standardize_method not in STANDARDIZE_METHODS:
            raise SelectionValidationError(f"standardize_method 仅支持 {', '.join(STANDARDIZE_METHODS)}")
        if not (0.0 < float(self.min_factor_availability) <= 1.0):
            raise SelectionValidationError("min_factor_availability 必须在 (0, 1] 范围内")
        if isinstance(self.min_stocks, bool) or not isinstance(self.min_stocks, int) or self.min_stocks < 3:
            raise SelectionValidationError("min_stocks 必须为 >= 3 的整数")
        if isinstance(self.quantile_groups, bool) or not isinstance(self.quantile_groups, int) or not (2 <= self.quantile_groups <= 20):
            raise SelectionValidationError("quantile_groups 必须为 2-20 的整数")
        if self.split is not None and not self.allow_short_embargo and self.split.embargo_days < self.target_horizon:
            raise SelectionValidationError(
                f"embargo_days ({self.split.embargo_days}) 小于 target_horizon ({self.target_horizon})，请增大 embargo 或显式设置 allow_short_embargo=true"
            )
        if self.rolling is not None and not self.allow_short_embargo and self.rolling.embargo_days < self.target_horizon:
            raise SelectionValidationError(
                f"rolling.embargo_days ({self.rolling.embargo_days}) 小于 target_horizon ({self.target_horizon})"
            )
        norm_dirs: dict[str, int] = {}
        for k, v in (self.fixed_directions or {}).items():
            if v in (1, "+1", "descending"):
                norm_dirs[str(k)] = 1
            elif v in (-1, "-1", "ascending"):
                norm_dirs[str(k)] = -1
            else:
                raise SelectionValidationError(f"fixed_directions[{k}] 仅支持 1/-1")
        object.__setattr__(self, "fixed_directions", norm_dirs)
        object.__setattr__(self, "candidate_factors", tuple(dict.fromkeys(str(f).strip() for f in self.candidate_factors if str(f).strip())))
        object.__setattr__(self, "baseline_factors", tuple(dict.fromkeys(str(f).strip() for f in self.baseline_factors if str(f).strip())))

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["candidate_factors"] = list(self.candidate_factors)
        d["baseline_factors"] = list(self.baseline_factors)
        d["score_weights"] = list(self.score_weights)
        d["barra_columns"] = list(self.barra_columns)
        if d["criteria"]["allowed_categories"] is not None:
            d["criteria"]["allowed_categories"] = list(d["criteria"]["allowed_categories"])
        return d

    def config_digest(self) -> str:
        raw = json.dumps(self.to_dict(), sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "SelectionCLIConfig":
        if not isinstance(payload, dict):
            raise SelectionValidationError("配置必须为 JSON 对象")
        crit_raw = dict(payload.get("criteria") or {})
        if isinstance(crit_raw.get("allowed_categories"), list):
            crit_raw["allowed_categories"] = tuple(crit_raw["allowed_categories"])
        criteria = CriteriaCLISpec(**{k: v for k, v in crit_raw.items() if k in CriteriaCLISpec.__dataclass_fields__})

        split_raw = payload.get("split")
        split = SplitCLISpec(**split_raw) if isinstance(split_raw, dict) else None

        rolling_raw = payload.get("rolling")
        rolling = RollingCLISpec(**rolling_raw) if isinstance(rolling_raw, dict) else None

        cost_raw = payload.get("cost") or payload.get("cost_model") or {}
        buy_fee = float(cost_raw.get("buy_fee", payload.get("buy_fee", 0.0003)))
        sell_fee = float(cost_raw.get("sell_fee", payload.get("sell_fee", 0.0003)))
        stamp_duty = float(cost_raw.get("stamp_duty", payload.get("stamp_duty", 0.0005)))
        slippage_bps = float(cost_raw.get("slippage_bps", payload.get("slippage_bps", 5.0)))
        short_borrow = float(cost_raw.get("short_borrow_annual", payload.get("short_borrow_annual", 0.0)))
        if "buy_bps" in payload or "sell_bps" in payload:
            buy_fee = float(payload.get("buy_bps", 0.0)) / 10000.0
            sell_fee = float(payload.get("sell_bps", 0.0)) / 10000.0
            stamp_duty = 0.0
            slippage_bps = 0.0

        sw = payload.get("score_weights", (0.5, 0.3, 0.2))
        return cls(
            target_horizon=int(payload.get("target_horizon", 5)),
            universe=str(payload.get("universe", "all_a")).strip().lower(),
            neutralization_mode=str(payload.get("neutralization_mode", "raw")),
            obs_freq=str(payload.get("obs_freq", "weekly")).strip().lower(),
            rebalance_freq=str(payload.get("rebalance_freq", payload.get("obs_freq", "weekly"))).strip().lower(),
            execution_mode=str(payload.get("execution_mode", "next_close_to_close")).strip().lower(),
            quantile_groups=int(payload.get("quantile_groups", 5)),
            min_stocks=int(payload.get("min_stocks", 20)),
            rolling_window=int(payload.get("rolling_window", 20)),
            recent_window=int(payload.get("recent_window", 20)),
            weighting_scheme=str(payload.get("weighting_scheme", "icir")).strip().lower(),
            standardize_method=str(payload.get("standardize_method", "rank_zscore")).strip().lower(),
            min_factor_availability=float(payload.get("min_factor_availability", 0.5)),
            score_weights=(float(sw[0]), float(sw[1]), float(sw[2])),
            allow_short_embargo=bool(payload.get("allow_short_embargo", False)),
            buy_fee=buy_fee,
            sell_fee=sell_fee,
            stamp_duty=stamp_duty,
            slippage_bps=slippage_bps,
            short_borrow_annual=short_borrow,
            criteria=criteria,
            split=split,
            rolling=rolling,
            candidate_factors=tuple(payload.get("candidate_factors") or ()),
            factor_categories=dict(payload.get("factor_categories") or {}),
            baseline_factors=tuple(payload.get("baseline_factors") or ()),
            fixed_directions=dict(payload.get("fixed_directions") or {}),
            snapshot_version=str(payload.get("snapshot_version") or "local_logical_unverified"),
            data_origin=str(payload.get("data_origin") or "local_logical"),
            barra_columns=tuple(payload.get("barra_columns") or ()),
        )


def compute_frozen_spec_sha256(spec_dict: dict[str, Any]) -> str:
    canonical = {
        "selected_factors": list(spec_dict.get("selected_factors") or []),
        "directions": {str(k): int(v) for k, v in sorted((spec_dict.get("directions") or {}).items())},
        "weights": {str(k): round(float(v), 12) for k, v in sorted((spec_dict.get("weights") or {}).items())},
        "weighting_scheme": spec_dict.get("weighting_scheme"),
        "standardize_method": spec_dict.get("standardize_method"),
        "target_horizon": int(spec_dict.get("target_horizon", 5)),
        "universe": spec_dict.get("universe"),
        "neutralization_mode": spec_dict.get("neutralization_mode"),
        "selection_as_of": spec_dict.get("selection_as_of"),
        "config_digest": spec_dict.get("config_digest"),
        "data_version_digest": spec_dict.get("data_version_digest"),
    }
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def verify_frozen_spec_dict(spec_dict: dict[str, Any]) -> dict[str, Any]:
    """Verify immutable FrozenSelectionSpec integrity before OOS evaluation."""
    if not isinstance(spec_dict, dict):
        raise SelectionValidationError("frozen_spec 必须为 JSON 对象")
    for req in ("selected_factors", "directions", "weights", "selection_as_of", "spec_sha256", "min_factor_availability"):
        if req not in spec_dict or spec_dict[req] is None:
            raise SelectionValidationError(f"frozen_spec 缺少必需字段 {req}（历史规范请重新冻结或显式迁移，禁止静默默填）")
    validate_iso_date(spec_dict["selection_as_of"], "frozen_spec.selection_as_of")
    # Try real shared.factor_selection_engine.verify_frozen_spec first if available
    try:
        from pathlib import Path
        import importlib
        import sys
        plugin_root = Path(__file__).resolve().parents[3]
        if str(plugin_root) not in sys.path:
            sys.path.insert(0, str(plugin_root))
        sel_mod = importlib.import_module("shared.factor_selection_engine")
        fs = sel_mod.FrozenSelectionSpec(
            selected_factors=tuple(spec_dict["selected_factors"]),
            directions={str(k): int(v) for k, v in (spec_dict["directions"] or {}).items()},
            weights={str(k): float(v) for k, v in (spec_dict["weights"] or {}).items()},
            weighting_scheme=str(spec_dict["weighting_scheme"]),
            standardize_method=str(spec_dict["standardize_method"]),
            target_horizon=int(spec_dict["target_horizon"]),
            universe=str(spec_dict["universe"]),
            neutralization_mode=str(spec_dict["neutralization_mode"]),
            selection_as_of=str(spec_dict["selection_as_of"]),
            train_range=tuple(spec_dict["train_range"]),
            val_range=tuple(spec_dict["val_range"]) if spec_dict.get("val_range") else None,
            config_digest=str(spec_dict["config_digest"]),
            data_version_digest=str(spec_dict["data_version_digest"]),
            spec_sha256=str(spec_dict["spec_sha256"]),
            is_empty=bool(spec_dict.get("is_empty", len(spec_dict["selected_factors"]) == 0)),
            n_candidates_tested=int(spec_dict.get("n_candidates_tested", 0)),
            n_attempts=int(spec_dict.get("n_attempts", 0)),
            baseline_factors=tuple(spec_dict.get("baseline_factors") or ()),
            min_factor_availability=float(spec_dict["min_factor_availability"]),
        )
        sel_mod.verify_frozen_spec(fs)
        return spec_dict
    except ImportError:
        pass
    except Exception as exc:
        raise SelectionValidationError(f"frozen_spec.spec_sha256 引擎校验失败: {exc}") from exc

    expected = compute_frozen_spec_sha256(spec_dict)
    if spec_dict["spec_sha256"] != expected:
        raise SelectionValidationError("frozen_spec.spec_sha256 校验失败，规范可能被篡改")
    return spec_dict


def validate_logical_tables(factor_df: pd.DataFrame, market_df: pd.DataFrame) -> dict[str, Any]:
    for col in ("date", "stock_code", "factor", "value"):
        if col not in factor_df.columns:
            raise SelectionValidationError(f"因子长表缺少必需列: {col}")
    for col in ("date", "stock_code", "adj_close", "listed"):
        if col not in market_df.columns:
            raise SelectionValidationError(f"行情表缺少必需列: {col}")
    return {
        "factor_rows": int(len(factor_df)),
        "market_rows": int(len(market_df)),
        "factors_found": sorted(factor_df["factor"].dropna().astype(str).unique().tolist()) if not factor_df.empty else [],
        "market_date_min": str(market_df["date"].astype(str).min()) if not market_df.empty else None,
        "market_date_max": str(market_df["date"].astype(str).max()) if not market_df.empty else None,
    }
