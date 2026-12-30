"""Direct adapter producing FactorLabEngine-ready arguments matching factor_lab_engine/API.md."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

import pandas as pd

from .audit import DataQualityAudit, audit_dataset_bundle
from .contracts import DataContractError, DatasetProvenance, SnapshotMeta, iso_date, normalize_code
from .factor_loader import DEFAULT_BATCH_SIZE, DEFAULT_MAX_MEMORY_MB, DEFAULT_MAX_ROWS, FactorSourceSpec, load_factor_long
from .market_loader import load_calendar, load_exposures_long, load_market_long
from .universe_snapshots import IndexSnapshotSeries, intersect_watchlist_locally


def _make_engine_snapshot_meta(
    *,
    as_of_date: str | None,
    snapshot_version: str | None,
    calendar_through: str | None,
    price_through: str | None,
    data_origin: str,
    notes: tuple[str, ...],
) -> Any:
    """Instantiate ``factor_lab_engine.contracts.SnapshotMeta`` when available, else local SnapshotMeta."""
    try:
        from ..factor_lab_engine.contracts import SnapshotMeta as EngineSnapshotMeta

        return EngineSnapshotMeta(
            as_of_date=as_of_date,
            snapshot_version=snapshot_version,
            calendar_through=calendar_through,
            price_through=price_through,
            data_origin=data_origin,
            notes=notes,
        )
    except Exception:
        return SnapshotMeta(
            as_of_date=as_of_date,
            snapshot_version=snapshot_version,
            calendar_through=calendar_through,
            price_through=price_through,
            data_origin=data_origin,
            notes=notes,
        )


@dataclass
class EngineInputs:
    """Normalized, audited data bundle ready for ``FactorLabEngine(**inputs.to_engine_kwargs())``."""

    factor_df: pd.DataFrame
    market_df: pd.DataFrame
    calendar: list[str]
    exposures_df: pd.DataFrame | None
    universes: dict[str, Sequence[str] | pd.DataFrame] | None
    benchmark_df: pd.DataFrame | None
    snapshot_meta: Any
    authorized_codes: tuple[str, ...] | None
    barra_columns: tuple[str, ...]
    audit: DataQualityAudit
    provenance: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_engine_kwargs(self) -> dict[str, Any]:
        """Return exact keyword arguments accepted by ``FactorLabEngine(...)``."""
        return {
            "factor_df": self.factor_df,
            "market_df": self.market_df,
            "calendar": self.calendar,
            "exposures_df": self.exposures_df,
            "universes": self.universes,
            "benchmark_df": self.benchmark_df,
            "snapshot_meta": self.snapshot_meta,
            "authorized_codes": self.authorized_codes,
        }


def build_engine_inputs(
    project: str | Path,
    factor_sources: Sequence[FactorSourceSpec | Path | str],
    *,
    start: str,
    end: str,
    price_end: str | None = None,
    factors: Sequence[str] | None = None,
    watchlist_pools: Mapping[str, Sequence[str]] | None = None,
    index_snapshots: Sequence[IndexSnapshotSeries] = (),
    authorized_codes: Sequence[str] | None = None,
    include_listed: bool = True,
    include_industry: bool = False,
    include_float_cap: bool = False,
    barra_columns: Sequence[str] = (),
    benchmark_df: pd.DataFrame | None = None,
    verify_sha256: bool = False,
    as_of_date: str | None = None,
    snapshot_version: str | None = None,
    data_origin: str = "mcp_factor_export+local_reference_market",
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_rows: int = DEFAULT_MAX_ROWS,
    max_memory_mb: float = DEFAULT_MAX_MEMORY_MB,
    scratch_dir: Path | None = None,
) -> EngineInputs:
    """Assemble and audit all Factor Lab inputs from verified factor artifacts and flat datasets.

    - ``start`` / ``end`` bound the factor observation window.
    - ``price_end`` optionally extends the market/price window past ``end`` so forward holding
      horizons (e.g. +5d/+20d) mature cleanly without lookahead on factors.
    - ``listed`` unknown values are strictly preserved as ``NaN``.
    - Index snapshots strictly enforce ``snapshot_date <= obs_date`` (never backfill future lists).
    """
    start_iso, end_iso = iso_date(start), iso_date(end)
    mkt_end_iso = iso_date(price_end) if price_end is not None else end_iso
    if start_iso > end_iso or mkt_end_iso < end_iso:
        raise DataContractError("Expected start <= end <= price_end")

    auth_tuple = tuple(sorted({normalize_code(c) for c in authorized_codes})) if authorized_codes else None
    warnings: list[str] = []
    provenance: dict[str, Any] = {}

    # 1. Load trading calendar (full coverage through mkt_end_iso for horizon scheduling)
    calendar, cal_prov = load_calendar(project, start=start_iso, end=mkt_end_iso, verify_sha256=verify_sha256)
    provenance["trading-calendar"] = cal_prov

    # 2. Load factor long table (only observation window [start_iso, end_iso])
    factor_df = load_factor_long(
        factor_sources,
        factors=factors,
        start=start_iso,
        end=end_iso,
        codes=auth_tuple,
        batch_size=batch_size,
        max_rows=max_rows,
        max_memory_mb=max_memory_mb,
        scratch_dir=scratch_dir,
    )
    obs_dates = sorted(factor_df["date"].unique().tolist()) if not factor_df.empty else []

    # 3. Load market long table (date, stock_code, adj_close, listed) across [start_iso, mkt_end_iso]
    market_df, mkt_bundle = load_market_long(
        project,
        start=start_iso,
        end=mkt_end_iso,
        codes=auth_tuple,
        include_listed=include_listed,
        verify_sha256=verify_sha256,
        batch_size=batch_size,
        max_rows=max_rows,
        max_memory_mb=max_memory_mb,
    )
    provenance.update(mkt_bundle.provenance)

    # 4. Load optional exposures (industry, float_cap, Barra) aligned to observation dates
    exposures_df: pd.DataFrame | None = None
    barra_tuple = tuple(barra_columns)
    if include_industry or include_float_cap or barra_tuple:
        exposures_df, exp_prov, exp_warnings = load_exposures_long(
            project,
            start=start_iso,
            end=end_iso,
            target_dates=obs_dates or None,
            codes=auth_tuple,
            include_industry=include_industry,
            include_float_cap=include_float_cap,
            barra_columns=barra_tuple,
            verify_sha256=verify_sha256,
            batch_size=batch_size,
            max_rows=max_rows,
            max_memory_mb=max_memory_mb,
        )
        provenance.update(exp_prov)
        warnings.extend(exp_warnings)

    # 5. Build universes (watchlist local intersection + historical index snapshots)
    universes: dict[str, Sequence[str] | pd.DataFrame] = {}
    universe_diags: dict[str, Any] = {}

    if watchlist_pools:
        for pool_name, raw_codes in watchlist_pools.items():
            eff_codes, stats = intersect_watchlist_locally(raw_codes, auth_tuple)
            universes[str(pool_name)] = list(eff_codes)
            universe_diags[str(pool_name)] = stats

    for snap_series in index_snapshots:
        u_df, diag = snap_series.to_universe_dataframe(obs_dates, authorized_codes=auth_tuple)
        universes[snap_series.universe_name] = u_df
        universe_diags[snap_series.universe_name] = diag
        if diag["missing_snapshot_dates"]:
            warnings.append(
                f"Index universe {snap_series.universe_name} ({snap_series.index_code}) has no snapshot "
                f"for {len(diag['missing_snapshot_dates'])} early dates (earliest loaded snapshot: "
                f"{diag['snapshot_dates_loaded'][0] if diag['snapshot_dates_loaded'] else 'none'}); "
                "not backfilled with future constituents"
            )

    # 6. Snapshot metadata & version
    mkt_versions = sorted(set(mkt_bundle.versions.values()))
    resolved_version = snapshot_version or (mkt_versions[0] if len(mkt_versions) == 1 else "+".join(mkt_versions))
    resolved_as_of = iso_date(as_of_date) if as_of_date else (obs_dates[-1] if obs_dates else end_iso)
    notes = tuple(mkt_bundle.known_gaps) + tuple(warnings)
    snap_meta = _make_engine_snapshot_meta(
        as_of_date=resolved_as_of,
        snapshot_version=resolved_version,
        calendar_through=min(mkt_bundle.calendar_through, mkt_end_iso) if mkt_bundle.calendar_through else mkt_end_iso,
        price_through=min(mkt_bundle.price_through, mkt_end_iso) if mkt_bundle.price_through else mkt_end_iso,
        data_origin=data_origin,
        notes=notes,
    )

    # 7. Data quality audit
    local_snap_meta = SnapshotMeta(
        as_of_date=snap_meta.as_of_date,
        snapshot_version=snap_meta.snapshot_version,
        calendar_through=snap_meta.calendar_through,
        price_through=snap_meta.price_through,
        data_origin=snap_meta.data_origin,
        notes=snap_meta.notes,
    )
    audit = audit_dataset_bundle(
        factor_df,
        market_df,
        calendar=calendar,
        exposures_df=exposures_df,
        snapshot_meta=local_snap_meta,
        provenance=provenance,
        universe_diagnostics=universe_diags,
        extra_warnings=warnings,
    )

    return EngineInputs(
        factor_df=factor_df,
        market_df=market_df,
        calendar=calendar,
        exposures_df=exposures_df,
        universes=universes if universes else None,
        benchmark_df=benchmark_df,
        snapshot_meta=snap_meta,
        authorized_codes=auth_tuple,
        barra_columns=barra_tuple,
        audit=audit,
        provenance={k: (v.to_dict() if isinstance(v, DatasetProvenance) else v) for k, v in provenance.items()},
        warnings=warnings,
    )
