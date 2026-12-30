"""Physical split isolation, as-of data masking, embargo validation, and rolling window generation."""
from __future__ import annotations

from typing import Any, Mapping, Sequence

import pandas as pd

from ..factor_lab_engine import (
    SnapshotMeta,
    iso_date,
    validate_calendar,
    validate_exposures_df,
    validate_factor_df,
    validate_market_df,
)
from .contracts import RollingSpec, SelectionContractError, SplitSpec


def _trading_gap(calendar: list[str], end_date: str, next_start: str) -> int:
    """Count strictly intervening trading days between end_date and next_start."""
    return sum(1 for d in calendar if end_date < d < next_start)


def validate_split_isolation(
    calendar: Sequence[str],
    split: SplitSpec,
    *,
    target_horizon: int,
    allow_short_embargo: bool = False,
) -> list[str]:
    """Validate strict temporal separation and embargo between train, validation, and test splits."""
    cal = validate_calendar(calendar)
    warnings: list[str] = []

    if split.embargo_days < target_horizon:
        msg = (
            f"embargo_days ({split.embargo_days}) is smaller than target_horizon ({target_horizon}); "
            "return windows near split boundary could overlap if not masked at as-of."
        )
        if not allow_short_embargo:
            raise SelectionContractError(msg)
        warnings.append(msg)

    if split.val_start is not None and split.val_end is not None:
        gap_tv = _trading_gap(cal, split.train_end, split.val_start)
        if gap_tv < split.embargo_days:
            raise SelectionContractError(
                f"Trading-day gap between train_end ({split.train_end}) and val_start ({split.val_start}) "
                f"is {gap_tv}, which is < required embargo_days ({split.embargo_days})."
            )
        gap_vt = _trading_gap(cal, split.val_end, split.test_start)
        if gap_vt < split.embargo_days:
            raise SelectionContractError(
                f"Trading-day gap between val_end ({split.val_end}) and test_start ({split.test_start}) "
                f"is {gap_vt}, which is < required embargo_days ({split.embargo_days})."
            )
    else:
        gap_tt = _trading_gap(cal, split.train_end, split.test_start)
        if gap_tt < split.embargo_days:
            raise SelectionContractError(
                f"Trading-day gap between train_end ({split.train_end}) and test_start ({split.test_start}) "
                f"is {gap_tt}, which is < required embargo_days ({split.embargo_days})."
            )

    train_days = [d for d in cal if split.train_start <= d <= split.train_end]
    test_days = [d for d in cal if split.test_start <= d <= split.test_end]
    if not train_days:
        raise SelectionContractError("No trading days fall inside [train_start, train_end]")
    if not test_days:
        raise SelectionContractError("No trading days fall inside [test_start, test_end]")
    if split.val_start is not None and split.val_end is not None:
        val_days = [d for d in cal if split.val_start <= d <= split.val_end]
        if not val_days:
            raise SelectionContractError("No trading days fall inside [val_start, val_end]")

    return warnings


def slice_as_of(
    as_of_date: str,
    factor_df: pd.DataFrame,
    market_df: pd.DataFrame,
    *,
    calendar: Sequence[str] | None = None,
    exposures_df: pd.DataFrame | None = None,
    universes: Mapping[str, Sequence[str] | pd.DataFrame] | None = None,
    benchmark_df: pd.DataFrame | None = None,
    snapshot_meta: SnapshotMeta | None = None,
    barra_columns: Sequence[str] = (),
) -> dict[str, Any]:
    """Physically slice and canonically sort all inputs to date <= as_of_date.

    Guarantees that zero future rows (date > as_of_date) can ever reach the research engine
    during factor selection, and canonical sorting guarantees row-order/sharding invariance.
    """
    cutoff = iso_date(as_of_date)

    f_val = validate_factor_df(factor_df)
    f_sliced = f_val.loc[f_val["date"] <= cutoff].sort_values(
        ["date", "factor", "stock_code"], kind="mergesort"
    ).reset_index(drop=True)

    m_val = validate_market_df(market_df)
    m_sliced = m_val.loc[m_val["date"] <= cutoff].sort_values(
        ["date", "stock_code"], kind="mergesort"
    ).reset_index(drop=True)

    if calendar is not None:
        cal_all = validate_calendar(calendar)
        cal_sliced = [d for d in cal_all if d <= cutoff]
    else:
        cal_sliced = sorted(m_sliced["date"].unique().tolist())

    exp_sliced: pd.DataFrame | None = None
    if exposures_df is not None:
        e_val = validate_exposures_df(exposures_df, barra_columns=barra_columns)
        assert e_val is not None
        exp_sliced = e_val.loc[e_val["date"] <= cutoff].sort_values(
            ["date", "stock_code"], kind="mergesort"
        ).reset_index(drop=True)

    univ_sliced: dict[str, Sequence[str] | pd.DataFrame] | None = None
    if universes is not None:
        univ_sliced = {}
        for name, spec in sorted(universes.items()):
            if isinstance(spec, pd.DataFrame):
                df = spec.copy()
                df["date"] = [iso_date(v) for v in df["date"].tolist()]
                df = df.loc[df["date"] <= cutoff].sort_values(
                    ["date", "stock_code"], kind="mergesort"
                ).reset_index(drop=True)
                univ_sliced[name] = df
            else:
                univ_sliced[name] = sorted(set(str(c) for c in spec))

    bm_sliced: pd.DataFrame | None = None
    if benchmark_df is not None:
        bm = benchmark_df.copy()
        bm["date"] = [iso_date(v) for v in bm["date"].tolist()]
        bm_sliced = bm.loc[bm["date"] <= cutoff].sort_values("date", kind="mergesort").reset_index(drop=True)

    base_meta = snapshot_meta if snapshot_meta is not None else SnapshotMeta()
    cal_cap = min(cutoff, base_meta.calendar_through) if base_meta.calendar_through else cutoff
    prc_cap = min(cutoff, base_meta.price_through) if base_meta.price_through else cutoff
    meta_sliced = SnapshotMeta(
        as_of_date=cutoff,
        snapshot_version=base_meta.snapshot_version,
        calendar_through=cal_cap,
        price_through=prc_cap,
        data_origin=base_meta.data_origin,
        notes=base_meta.notes,
    )

    return {
        "as_of_date": cutoff,
        "factor_df": f_sliced,
        "market_df": m_sliced,
        "calendar": cal_sliced,
        "exposures_df": exp_sliced,
        "universes": univ_sliced,
        "benchmark_df": bm_sliced,
        "snapshot_meta": meta_sliced,
    }


def generate_rolling_windows(
    calendar: Sequence[str],
    rolling: RollingSpec,
    *,
    start: str | None = None,
    end: str | None = None,
    target_horizon: int = 1,
    allow_short_embargo: bool = False,
) -> list[SplitSpec]:
    """Generate chronologically ordered rolling/expanding SplitSpec windows on trading calendar."""
    cal = validate_calendar(calendar)
    if start is not None:
        s_iso = iso_date(start)
        cal = [d for d in cal if d >= s_iso]
    if end is not None:
        e_iso = iso_date(end)
        cal = [d for d in cal if d <= e_iso]

    if rolling.embargo_days < target_horizon and not allow_short_embargo:
        raise SelectionContractError(
            f"rolling.embargo_days ({rolling.embargo_days}) must be >= target_horizon ({target_horizon}) "
            "unless allow_short_embargo=True."
        )

    n = len(cal)
    windows: list[SplitSpec] = []
    pos = 0
    while True:
        train_start_idx = 0 if rolling.expanding else pos
        train_end_idx = pos + rolling.train_window_days - 1
        if train_end_idx >= n:
            break

        if rolling.val_window_days > 0:
            val_start_idx = train_end_idx + rolling.embargo_days + 1
            val_end_idx = val_start_idx + rolling.val_window_days - 1
            test_start_idx = val_end_idx + rolling.embargo_days + 1
        else:
            val_start_idx = None
            val_end_idx = None
            test_start_idx = train_end_idx + rolling.embargo_days + 1

        test_end_idx = test_start_idx + rolling.test_window_days - 1
        if test_end_idx >= n:
            break

        windows.append(
            SplitSpec(
                train_start=cal[train_start_idx],
                train_end=cal[train_end_idx],
                val_start=cal[val_start_idx] if val_start_idx is not None else None,
                val_end=cal[val_end_idx] if val_end_idx is not None else None,
                test_start=cal[test_start_idx],
                test_end=cal[test_end_idx],
                embargo_days=rolling.embargo_days,
            )
        )
        pos += rolling.step_days

    return windows
