# Factor Lab Data Layer Public API (v1.0)

Package path: `plugins/xyquant/shared/factor_lab_data`
Runtime dependencies: Python 3.10+, `numpy`, `pandas`, `pyarrow`.
Reuses existing validation chain: `xyquant_data`, `xyquant_catalog`, `xyquant_flat`, `factor-download/scripts/download.py`, `factor-download/scripts/mcp_receive.py`.

---

## 1. Authorized MCP Catalog (`catalog.py`)
- `parse_factor_catalog(payload) -> FactorCatalog`
- `validate_authorized_factors(catalog, factors, *, start=None, end=None, strict_window=True) -> list[FactorCatalogEntry]`

## 2. Export Planning & Resumable Sharding (`planner.py`)
- Hard limits: `MAX_FACTORS_PER_EXPORT = 10`, `MAX_CODES_PER_EXPORT = 200`.
- Privacy rule: when `private_pool=True` (default) or `len(codes) > 200`, `upload_codes = ()` (authorized full-market export) and `local_filter_codes` is applied locally; private watchlists are never uploaded.
- `build_export_plan(factors, start, end, *, codes=None, private_pool=True, catalog=None, expected_version=None, max_factors_per_shard=10, max_codes_per_request=200, max_days_per_shard=90, max_estimated_bytes=64*1024*1024) -> ExportPlan`
- `save_plan(plan, path, *, include_local_codes=False) -> Path`
- `load_plan(path) -> ExportPlan`

## 3. Safe Reception & Cache Reuse (`transfer.py`, `cache_store.py`)
- Credentials (`download.ticket`, download URL) are never persisted to disk, logs, scope files, or return payloads.
- `save_factor_export(project, job_id, raw_job, *, expected_version=None) -> dict`
- `receive_factor_export(project, job_id, *, wait_seconds=120, expected_version=None) -> dict`
- `resume_export_plan(plan, project, fetch_shard, *, plan_path=None, stop_on_error=False) -> ExportPlan`
- `discover_cached_exports(project, *, verify_sha256=True) -> list[CachedFactorExport]` (read-only verification & reuse of `.xyquant-lab-scope.json`, `.xyquant-rankic-scope.json`, `.xyquant-synthesis-scope.json`, `.xyquant-diagnosis-scope.json`)
- `apply_cache_hits(plan, project, *, verify_sha256=True) -> tuple[ExportPlan, list[CachedFactorExport]]`

## 4. Chunked Historical Loading (`factor_loader.py`, `market_loader.py`)
- `iter_factor_chunks(sources, *, factors=None, start=None, end=None, selected_dates=None, codes=None, batch_size=100000)` -> yields unified `date, stock_code, factor, value` DataFrames using Parquet row-group date pruning and `ignore_metadata=True`.
- `load_factor_long(sources, ..., max_rows=5_000_000, max_memory_mb=512.0) -> pd.DataFrame`
- `verify_flat_datasets(project, *, datasets=..., verify_sha256=False, require_same_version=True) -> FlatDatasetBundle`
- `load_calendar(project, *, start=None, end=None, verify_sha256=False) -> tuple[list[str], DatasetProvenance]`
- `load_market_long(project, *, start, end, ...) -> tuple[pd.DataFrame, FlatDatasetBundle]` (`date, stock_code, adj_close, listed`; unknown `listed` preserved as `NaN`, never coerced to 0)
- `load_exposures_long(project, *, start, end, target_dates=None, include_industry=True, include_float_cap=True, barra_columns=()) -> tuple[pd.DataFrame, dict, list[str]]`

## 5. Point-in-Time Universes & Snapshots (`universe_snapshots.py`)
- Supports `CSI300` (`000300.SH`), `CSI500` (`000905.SH`), `CSI1000` (`000852.SH`), `all_a`, and local-intersection custom watchlists.
- `ingest_mcp_index_pages(pages_payload, *, index_name_or_code, expected_version=None) -> IndexSnapshotSeries`
- `ingest_mcp_industry_pages(pages, *, scheme="sw1", expected_version=None) -> tuple[pd.DataFrame, str]`
- `intersect_watchlist_locally(watchlist_codes, authorized_codes=None) -> tuple[tuple[str, ...], dict]`
- Strict anti-lookahead: `snapshot_as_of(obs_date)` uses only `snapshot_date <= obs_date`; dates before earliest snapshot are never backfilled with future lists.

## 6. Quality Audit & Engine Bridge (`audit.py`, `engine_adapter.py`)
- `audit_dataset_bundle(factor_df, market_df, *, calendar=None, exposures_df=None, snapshot_meta=None, provenance=None, universe_diagnostics=None) -> DataQualityAudit`
- `build_engine_inputs(project, factor_sources, *, start, end, price_end=None, ...) -> EngineInputs`
  - `inputs.to_engine_kwargs()` unpacks directly into `FactorLabEngine(**inputs.to_engine_kwargs())` per `plugins/xyquant/shared/factor_lab_engine/API.md`.
