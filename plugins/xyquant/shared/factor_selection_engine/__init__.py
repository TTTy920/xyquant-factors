"""Modular, physically isolated factor selection engine for XYQuantPlugin (Frozen Public API v1.0)."""
from .contracts import (
    FrozenSelectionSpec,
    RollingSpec,
    STANDARDIZE_METHODS,
    SelectionConfig,
    SelectionContractError,
    SelectionCriteria,
    SplitSpec,
    WEIGHTING_SCHEMES,
    build_frozen_spec,
    canonical_sha256,
    compute_data_version_digest,
    verify_frozen_spec,
)
from .correlation import (
    cluster_and_deduplicate,
    compute_cross_section_corr_matrix,
    compute_factor_return_corr_matrix,
    orthogonalize_factor_panel,
    run_stepwise_incremental_test,
)
from .evaluator import (
    OOSEvaluationResult,
    build_composite_factor_df,
    evaluate_frozen_selection,
)
from .isolation import (
    generate_rolling_windows,
    slice_as_of,
    validate_split_isolation,
)
from .rolling import (
    RollingSelectionResult,
    RollingWindowResult,
    export_downstream_rules,
    run_rolling_selection,
)
from .selector import SelectionResult, run_selection

__all__ = [
    "SelectionContractError",
    "WEIGHTING_SCHEMES",
    "STANDARDIZE_METHODS",
    "SplitSpec",
    "RollingSpec",
    "SelectionCriteria",
    "SelectionConfig",
    "FrozenSelectionSpec",
    "canonical_sha256",
    "build_frozen_spec",
    "verify_frozen_spec",
    "compute_data_version_digest",
    "slice_as_of",
    "validate_split_isolation",
    "generate_rolling_windows",
    "compute_cross_section_corr_matrix",
    "compute_factor_return_corr_matrix",
    "cluster_and_deduplicate",
    "orthogonalize_factor_panel",
    "run_stepwise_incremental_test",
    "SelectionResult",
    "run_selection",
    "OOSEvaluationResult",
    "build_composite_factor_df",
    "evaluate_frozen_selection",
    "RollingWindowResult",
    "RollingSelectionResult",
    "run_rolling_selection",
    "export_downstream_rules",
]
