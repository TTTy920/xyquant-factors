"""XYQuant Factor Lab Data Layer (v1.0).

Authorized MCP factor catalog, bounded export planning/sharding, safe credential-free
transfer & cache reuse, chunked historical loading, point-in-time index snapshots,
data quality auditing, and direct ``FactorLabEngine`` input adaptation.
"""
from __future__ import annotations

from .audit import DataQualityAudit, audit_dataset_bundle
from .cache_store import (
    CachedFactorExport,
    apply_cache_hits,
    discover_cached_exports,
    find_matching_cache,
    locate_managed_factor_cache,
    resolve_managed_cache_record,
    scan_cached_exports,
    validate_account_scope,
    verify_cached_export,
    verify_managed_cache_project,
)
from .catalog import FactorCatalog, FactorCatalogEntry, parse_factor_catalog, validate_authorized_factors
from .contracts import (
    BARRA_STYLE_COLUMNS,
    CANONICAL_INDEX_UNIVERSE_NAMES,
    INDEX_ALIASES,
    DataContractError,
    DatasetProvenance,
    SnapshotMeta,
    canonical_date,
    is_a_share,
    iso_date,
    normalize_code,
    normalize_index_code,
    validate_factor_id,
    validate_sha256,
    validate_version_id,
)
from .engine_adapter import EngineInputs, build_engine_inputs
from .factor_loader import (
    DEFAULT_BATCH_SIZE,
    DEFAULT_MAX_MEMORY_MB,
    DEFAULT_MAX_ROWS,
    FactorSourceSpec,
    iter_factor_chunks,
    load_factor_long,
    prune_parquet_row_groups,
    sha256_file,
)
from .market_loader import (
    FlatDatasetBundle,
    load_calendar,
    load_exposures_long,
    load_market_long,
    verify_flat_datasets,
)
from .planner import (
    DEFAULT_MAX_DAYS_PER_SHARD,
    DEFAULT_MAX_ESTIMATED_BYTES,
    MAX_CODES_PER_EXPORT,
    MAX_FACTORS_PER_EXPORT,
    ExportPlan,
    ExportShard,
    build_export_plan,
    load_plan,
    save_plan,
)
from .transfer import (
    SCOPE_FILE,
    receive_factor_export,
    resume_export_plan,
    save_factor_export,
    scope_from_job,
)
from .universe_snapshots import (
    IndexSnapshotSeries,
    ingest_mcp_index_pages,
    ingest_mcp_industry_pages,
    intersect_watchlist_locally,
)

__all__ = [
    # Contracts
    "DataContractError",
    "SnapshotMeta",
    "DatasetProvenance",
    "BARRA_STYLE_COLUMNS",
    "INDEX_ALIASES",
    "CANONICAL_INDEX_UNIVERSE_NAMES",
    "iso_date",
    "canonical_date",
    "normalize_code",
    "normalize_index_code",
    "is_a_share",
    "validate_factor_id",
    "validate_version_id",
    "validate_sha256",
    # Catalog
    "FactorCatalogEntry",
    "FactorCatalog",
    "parse_factor_catalog",
    "validate_authorized_factors",
    # Planner
    "MAX_FACTORS_PER_EXPORT",
    "MAX_CODES_PER_EXPORT",
    "DEFAULT_MAX_DAYS_PER_SHARD",
    "DEFAULT_MAX_ESTIMATED_BYTES",
    "ExportShard",
    "ExportPlan",
    "build_export_plan",
    "save_plan",
    "load_plan",
    # Transfer & Cache
    "SCOPE_FILE",
    "scope_from_job",
    "save_factor_export",
    "receive_factor_export",
    "resume_export_plan",
    "CachedFactorExport",
    "validate_account_scope",
    "locate_managed_factor_cache",
    "verify_managed_cache_project",
    "resolve_managed_cache_record",
    "verify_cached_export",
    "scan_cached_exports",
    "discover_cached_exports",
    "find_matching_cache",
    "apply_cache_hits",
    # Loaders
    "DEFAULT_BATCH_SIZE",
    "DEFAULT_MAX_ROWS",
    "DEFAULT_MAX_MEMORY_MB",
    "FactorSourceSpec",
    "sha256_file",
    "prune_parquet_row_groups",
    "iter_factor_chunks",
    "load_factor_long",
    "FlatDatasetBundle",
    "verify_flat_datasets",
    "load_calendar",
    "load_market_long",
    "load_exposures_long",
    # Universes & Snapshots
    "IndexSnapshotSeries",
    "ingest_mcp_index_pages",
    "ingest_mcp_industry_pages",
    "intersect_watchlist_locally",
    # Audit & Engine Adapter
    "DataQualityAudit",
    "audit_dataset_bundle",
    "EngineInputs",
    "build_engine_inputs",
]
