"""Selection engine contracts, dataclasses, validation, and canonical SHA-256 digests."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
import math
from typing import Any, Mapping, Sequence

import pandas as pd

from ..factor_lab_engine import (
    LabConfig,
    NEUTRALIZATION_MODES,
    SnapshotMeta,
    iso_date,
)


class SelectionContractError(ValueError):
    """Raised when selection inputs, split isolation, or frozen spec checks fail."""


WEIGHTING_SCHEMES = ("equal", "ic", "icir")
STANDARDIZE_METHODS = ("rank_zscore", "zscore")


def _canonicalize(obj: Any) -> Any:
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise SelectionContractError(f"Non-finite float cannot be digested: {obj!r}")
        return round(obj, 12)
    if isinstance(obj, (list, tuple)):
        return [_canonicalize(x) for x in obj]
    if isinstance(obj, dict):
        return {str(k): _canonicalize(v) for k, v in sorted(obj.items(), key=lambda kv: str(kv[0]))}
    if hasattr(obj, "__dataclass_fields__"):
        return _canonicalize(asdict(obj))
    return str(obj)


def canonical_sha256(payload: Any) -> str:
    """Compute deterministic SHA-256 hex digest over a JSON-canonicalized object."""
    raw = json.dumps(_canonicalize(payload), sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class SplitSpec:
    """Physical train / optional validation / independent test split boundaries."""

    train_start: str
    train_end: str
    test_start: str
    test_end: str
    val_start: str | None = None
    val_end: str | None = None
    embargo_days: int = 5

    def __post_init__(self) -> None:
        object.__setattr__(self, "train_start", iso_date(self.train_start))
        object.__setattr__(self, "train_end", iso_date(self.train_end))
        object.__setattr__(self, "test_start", iso_date(self.test_start))
        object.__setattr__(self, "test_end", iso_date(self.test_end))
        if (self.val_start is None) != (self.val_end is None):
            raise SelectionContractError("val_start and val_end must both be set or both be None")
        if self.val_start is not None and self.val_end is not None:
            object.__setattr__(self, "val_start", iso_date(self.val_start))
            object.__setattr__(self, "val_end", iso_date(self.val_end))
            if self.val_start > self.val_end:
                raise SelectionContractError("val_start must be <= val_end")
            if self.train_end >= self.val_start:
                raise SelectionContractError("train_end must be strictly < val_start")
            if self.val_end >= self.test_start:
                raise SelectionContractError("val_end must be strictly < test_start")
        else:
            if self.train_end >= self.test_start:
                raise SelectionContractError("train_end must be strictly < test_start")
        if self.train_start > self.train_end:
            raise SelectionContractError("train_start must be <= train_end")
        if self.test_start > self.test_end:
            raise SelectionContractError("test_start must be <= test_end")
        if type(self.embargo_days) is not int or self.embargo_days < 0:
            raise SelectionContractError("embargo_days must be an integer >= 0")

    @property
    def selection_as_of(self) -> str:
        return self.val_end if self.val_end is not None else self.train_end


@dataclass(frozen=True)
class RollingSpec:
    """Rolling or expanding selection + independent OOS evaluation schedule."""

    train_window_days: int = 120
    test_window_days: int = 20
    step_days: int = 20
    embargo_days: int = 5
    expanding: bool = False
    val_window_days: int = 0

    def __post_init__(self) -> None:
        for name in ("train_window_days", "test_window_days", "step_days"):
            val = getattr(self, name)
            if type(val) is not int or val < 1:
                raise SelectionContractError(f"{name} must be an integer >= 1")
        for name in ("embargo_days", "val_window_days"):
            val = getattr(self, name)
            if type(val) is not int or val < 0:
                raise SelectionContractError(f"{name} must be an integer >= 0")


@dataclass(frozen=True)
class SelectionCriteria:
    """Configurable screening, stability, redundancy, and incremental thresholds."""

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
    # Redundancy & incremental testing
    max_cs_corr: float | None = 0.7
    max_ret_corr: float | None = 0.7
    min_corr_periods: int = 10
    enable_incremental_test: bool = True
    min_incremental_ic: float | None = 0.005
    min_incremental_icir: float | None = None
    min_incremental_nw_tstat: float | None = None
    max_selected: int | None = None

    def __post_init__(self) -> None:
        if type(self.min_valid_periods) is not int or self.min_valid_periods < 1:
            raise SelectionContractError("min_valid_periods must be an integer >= 1")
        if type(self.min_corr_periods) is not int or self.min_corr_periods < 2:
            raise SelectionContractError("min_corr_periods must be an integer >= 2")
        if self.max_per_category is not None and (type(self.max_per_category) is not int or self.max_per_category < 1):
            raise SelectionContractError("max_per_category must be None or integer >= 1")
        if self.max_selected is not None and (type(self.max_selected) is not int or self.max_selected < 1):
            raise SelectionContractError("max_selected must be None or integer >= 1")
        if self.allowed_categories is not None:
            object.__setattr__(self, "allowed_categories", tuple(dict.fromkeys(str(c) for c in self.allowed_categories)))


@dataclass(frozen=True)
class SelectionConfig:
    """Configuration for factor selection and OOS composite evaluation."""

    lab_config: LabConfig
    target_horizon: int = 5
    universe: str = "all_a"
    neutralization_mode: str = "raw"
    quantile_groups: int = 5
    criteria: SelectionCriteria = field(default_factory=SelectionCriteria)
    weighting_scheme: str = "icir"
    standardize_method: str = "rank_zscore"
    min_factor_availability: float = 0.5
    score_weights: tuple[float, float, float] = (0.5, 0.3, 0.2)
    allow_short_embargo: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.lab_config, LabConfig):
            raise SelectionContractError("lab_config must be a LabConfig instance")
        if self.target_horizon not in self.lab_config.horizons:
            raise SelectionContractError(
                f"target_horizon={self.target_horizon} must be included in lab_config.horizons={self.lab_config.horizons}"
            )
        if self.neutralization_mode not in NEUTRALIZATION_MODES:
            raise SelectionContractError(f"invalid neutralization_mode: {self.neutralization_mode}")
        if self.quantile_groups not in self.lab_config.quantiles and self.lab_config.quantiles:
            raise SelectionContractError(
                f"quantile_groups={self.quantile_groups} must be in lab_config.quantiles={self.lab_config.quantiles}"
            )
        if self.weighting_scheme not in WEIGHTING_SCHEMES:
            raise SelectionContractError(f"weighting_scheme must be one of {WEIGHTING_SCHEMES}")
        if self.standardize_method not in STANDARDIZE_METHODS:
            raise SelectionContractError(f"standardize_method must be one of {STANDARDIZE_METHODS}")
        if not (0.0 < float(self.min_factor_availability) <= 1.0):
            raise SelectionContractError("min_factor_availability must be in (0, 1]")
        if len(self.score_weights) != 3 or any(not math.isfinite(w) or w < 0 for w in self.score_weights):
            raise SelectionContractError("score_weights must be 3 finite non-negative floats")


@dataclass(frozen=True)
class FrozenSelectionSpec:
    """Immutable, cryptographically digested selection roster required before OOS evaluation."""

    selected_factors: tuple[str, ...]
    directions: dict[str, int]
    weights: dict[str, float]
    weighting_scheme: str
    standardize_method: str
    target_horizon: int
    universe: str
    neutralization_mode: str
    selection_as_of: str
    train_range: tuple[str, str]
    val_range: tuple[str, str] | None
    config_digest: str
    data_version_digest: str
    spec_sha256: str
    is_empty: bool
    n_candidates_tested: int
    n_attempts: int
    baseline_factors: tuple[str, ...] = ()
    min_factor_availability: float = 0.5

    def to_dict(self) -> dict[str, Any]:
        return {
            "selected_factors": list(self.selected_factors),
            "directions": dict(self.directions),
            "weights": dict(self.weights),
            "weighting_scheme": self.weighting_scheme,
            "standardize_method": self.standardize_method,
            "min_factor_availability": float(self.min_factor_availability),
            "target_horizon": self.target_horizon,
            "universe": self.universe,
            "neutralization_mode": self.neutralization_mode,
            "selection_as_of": self.selection_as_of,
            "train_range": list(self.train_range),
            "val_range": list(self.val_range) if self.val_range is not None else None,
            "config_digest": self.config_digest,
            "data_version_digest": self.data_version_digest,
            "spec_sha256": self.spec_sha256,
            "is_empty": self.is_empty,
            "n_candidates_tested": self.n_candidates_tested,
            "n_attempts": self.n_attempts,
            "baseline_factors": list(self.baseline_factors),
        }


def _spec_digest_payload(
    *,
    selected_factors: tuple[str, ...],
    directions: Mapping[str, int],
    weights: Mapping[str, float],
    weighting_scheme: str,
    standardize_method: str,
    min_factor_availability: float,
    target_horizon: int,
    universe: str,
    neutralization_mode: str,
    selection_as_of: str,
    train_range: tuple[str, str],
    val_range: tuple[str, str] | None,
    config_digest: str,
    data_version_digest: str,
    baseline_factors: tuple[str, ...],
) -> dict[str, Any]:
    return {
        "selected_factors": list(selected_factors),
        "directions": {str(k): int(v) for k, v in sorted(directions.items())},
        "weights": {str(k): round(float(v), 12) for k, v in sorted(weights.items())},
        "weighting_scheme": weighting_scheme,
        "standardize_method": standardize_method,
        "min_factor_availability": round(float(min_factor_availability), 12),
        "target_horizon": int(target_horizon),
        "universe": universe,
        "neutralization_mode": neutralization_mode,
        "selection_as_of": selection_as_of,
        "train_range": list(train_range),
        "val_range": list(val_range) if val_range is not None else None,
        "config_digest": config_digest,
        "data_version_digest": data_version_digest,
        "baseline_factors": list(baseline_factors),
    }


def build_frozen_spec(
    *,
    selected_factors: Sequence[str],
    directions: Mapping[str, int],
    weights: Mapping[str, float],
    config: SelectionConfig,
    selection_as_of: str,
    train_range: tuple[str, str],
    val_range: tuple[str, str] | None,
    data_version_digest: str,
    n_candidates_tested: int,
    n_attempts: int,
    baseline_factors: Sequence[str] = (),
) -> FrozenSelectionSpec:
    """Create and sign an immutable FrozenSelectionSpec."""
    factors = tuple(str(f) for f in selected_factors)
    dirs = {str(f): int(directions[f]) for f in factors}
    wts = {str(f): float(weights[f]) for f in factors}
    if factors:
        if any(d not in (1, -1) for d in dirs.values()):
            raise SelectionContractError("Frozen directions must be +1 or -1")
        w_sum = sum(wts.values())
        if not math.isfinite(w_sum) or abs(w_sum - 1.0) > 1e-6 or any(w < 0.0 for w in wts.values()):
            raise SelectionContractError("Frozen weights must be non-negative and sum to 1.0")

    cfg_digest = canonical_sha256(config)
    base_t = tuple(sorted(set(str(b) for b in baseline_factors)))
    spec_hash = canonical_sha256(
        _spec_digest_payload(
            selected_factors=factors,
            directions=dirs,
            weights=wts,
            weighting_scheme=config.weighting_scheme,
            standardize_method=config.standardize_method,
            min_factor_availability=float(config.min_factor_availability),
            target_horizon=config.target_horizon,
            universe=config.universe,
            neutralization_mode=config.neutralization_mode,
            selection_as_of=iso_date(selection_as_of),
            train_range=(iso_date(train_range[0]), iso_date(train_range[1])),
            val_range=(iso_date(val_range[0]), iso_date(val_range[1])) if val_range is not None else None,
            config_digest=cfg_digest,
            data_version_digest=data_version_digest,
            baseline_factors=base_t,
        )
    )
    return FrozenSelectionSpec(
        selected_factors=factors,
        directions=dirs,
        weights=wts,
        weighting_scheme=config.weighting_scheme,
        standardize_method=config.standardize_method,
        target_horizon=config.target_horizon,
        universe=config.universe,
        neutralization_mode=config.neutralization_mode,
        selection_as_of=iso_date(selection_as_of),
        train_range=(iso_date(train_range[0]), iso_date(train_range[1])),
        val_range=(iso_date(val_range[0]), iso_date(val_range[1])) if val_range is not None else None,
        config_digest=cfg_digest,
        data_version_digest=data_version_digest,
        spec_sha256=spec_hash,
        is_empty=(len(factors) == 0),
        n_candidates_tested=int(n_candidates_tested),
        n_attempts=int(n_attempts),
        baseline_factors=base_t,
        min_factor_availability=float(config.min_factor_availability),
    )


def verify_frozen_spec(spec: FrozenSelectionSpec) -> None:
    """Verify integrity of FrozenSelectionSpec before OOS evaluation or downstream export."""
    if not isinstance(spec, FrozenSelectionSpec):
        raise SelectionContractError("OOS evaluation requires a FrozenSelectionSpec instance")
    if not (0.0 < float(spec.min_factor_availability) <= 1.0):
        raise SelectionContractError("FrozenSelectionSpec min_factor_availability must be in (0, 1]")
    expected = canonical_sha256(
        _spec_digest_payload(
            selected_factors=spec.selected_factors,
            directions=spec.directions,
            weights=spec.weights,
            weighting_scheme=spec.weighting_scheme,
            standardize_method=spec.standardize_method,
            min_factor_availability=float(spec.min_factor_availability),
            target_horizon=spec.target_horizon,
            universe=spec.universe,
            neutralization_mode=spec.neutralization_mode,
            selection_as_of=spec.selection_as_of,
            train_range=spec.train_range,
            val_range=spec.val_range,
            config_digest=spec.config_digest,
            data_version_digest=spec.data_version_digest,
            baseline_factors=spec.baseline_factors,
        )
    )
    if spec.spec_sha256 != expected:
        raise SelectionContractError(
            "FrozenSelectionSpec integrity check failed (spec_sha256 mismatch); cannot evaluate unfrozen/modified spec."
        )


def compute_data_version_digest(
    factor_df_sliced: pd.DataFrame,
    market_df_sliced: pd.DataFrame,
    as_of_date: str,
    snapshot_meta: SnapshotMeta | None = None,
) -> str:
    """Order-invariant data version digest computed strictly over physically as-of sliced data."""
    meta = snapshot_meta if snapshot_meta is not None else SnapshotMeta()
    f_dates = sorted(factor_df_sliced["date"].unique().tolist()) if not factor_df_sliced.empty else []
    m_dates = sorted(market_df_sliced["date"].unique().tolist()) if not market_df_sliced.empty else []
    f_names = sorted(factor_df_sliced["factor"].unique().tolist()) if not factor_df_sliced.empty else []
    payload = {
        "as_of_date": iso_date(as_of_date),
        "snapshot_version": meta.snapshot_version,
        "data_origin": meta.data_origin,
        "factor_count": len(f_names),
        "factors": f_names,
        "factor_rows": int(len(factor_df_sliced)),
        "factor_date_bounds": [f_dates[0], f_dates[-1]] if f_dates else None,
        "market_rows": int(len(market_df_sliced)),
        "market_date_bounds": [m_dates[0], m_dates[-1]] if m_dates else None,
    }
    return canonical_sha256(payload)
