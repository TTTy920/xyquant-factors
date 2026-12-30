"""Coordinate one frozen feature-exploration run."""

from importlib import import_module
from itertools import combinations, islice

import numpy as np
import pandas as pd

from ..contracts import json_copy
from .contracts import (
    INPUT_COLUMNS,
    REPORT_OPTIONS,
    SCHEMA_VERSION,
    TABLE_COLUMNS,
    ExploreContractError,
    date_index,
    fingerprint,
    require_table,
    signal_dates,
    validate_config,
)

if __package__ == "quant_lab.explore":
    from report_json_stream import ArtifactSizeLimitExceeded
else:
    from ...report_json_stream import ArtifactSizeLimitExceeded


STAGES = (
    ("data", "load_inputs", ("prices", "factors", "calendar", "data_manifest")),
    ("universe", "build_universe", ("base_members",)),
    ("features", "compute_features", ("feature_values", "feature_manifest")),
    ("returns", "compute_returns", ("forward_returns",)),
    ("evaluation", "evaluate_single", ("single_daily",)),
    ("correlation", "evaluate_correlations", ("correlations",)),
    ("interaction", "evaluate_pairs", ("pair_daily",)),
    ("statistics", "evaluate_statistics", ("statistics", "stability")),
    ("ranking", "rank_features", ("ranking",)),
    ("reporting", "write_report", ("report_paths",)),
)
PRIVATE_KEYS = frozenset({"inputs", "result", "signal_dates", "pair_plan", "retain_single_membership"})
OUTPUT_OWNERS = {key: module for module, _, keys in STAGES for key in keys}
OUTPUT_OWNERS["universe"] = "data"
RELEASE_AFTER = {
    "data": ("inputs",),
    "universe": ("universe",),
    "features": ("factors",),
    "returns": ("prices",),
    "evaluation": ("retain_single_membership",),
    "interaction": ("feature_values",),
}


def _call_stage(module, function, config, state):
    # Resolve only enabled stages. Missing or broken integrations are explicit blockers.
    operations = import_module(f".{module}", package=__package__)
    execute = getattr(operations, function, None)
    if not callable(execute):
        raise ExploreContractError("required stage function is unavailable")
    stage_config = json_copy(config)
    stage_state = state.copy()
    for key in ("data_manifest", "feature_manifest", "pair_plan"):
        if key in state:
            stage_state[key] = json_copy(state[key])
    # Large tables are shared read-only under the module contract.
    patch = execute(stage_config, stage_state)
    if stage_config != config:
        raise ExploreContractError("stage modified the frozen configuration")
    if not isinstance(patch, dict) or any(not isinstance(key, str) for key in patch):
        raise ExploreContractError("stage must return a string-keyed dict")
    payload = patch.copy()
    status = payload.pop("status", "ok")
    warnings = payload.pop("warnings", [])
    if status not in ("ok", "partial", "blocked") or not isinstance(warnings, list) or not all(
        isinstance(item, str) for item in warnings
    ):
        raise ExploreContractError("stage status or warnings violate the contract")
    if payload.keys() & (state.keys() | PRIVATE_KEYS) or any(
        OUTPUT_OWNERS.get(key, module) != module for key in payload
    ):
        raise ExploreContractError("stage attempted to overwrite existing or reserved state")
    return status, warnings, payload


def _capture_manifest(module, payload, manifest):
    for key in ("data_manifest", "feature_manifest"):
        if key not in payload:
            continue
        owner = "data" if key == "data_manifest" else "features"
        if module != owner:
            raise ExploreContractError("stage published a manifest owned by another stage")
        try:
            frozen = json_copy(payload[key])
        except ValueError as exc:
            raise ExploreContractError(f"{key} must be JSON-compatible") from exc
        manifest[key] = frozen
        manifest[f"{key}_sha256"] = fingerprint(frozen)


def _validate_data(config, state):
    for name, columns in INPUT_COLUMNS.items():
        if name != "universe" or name in state:
            table = require_table(state, name, columns)
            if not pd.api.types.is_datetime64_dtype(table["date"].dtype):
                raise ExploreContractError(f"{name}.date must use timezone-naive datetime dtype")
    if not pd.api.types.is_datetime64_dtype(state["factors"]["available_date"].dtype):
        raise ExploreContractError("factors.available_date must use timezone-naive datetime dtype")
    data_manifest = state["data_manifest"]
    if not isinstance(data_manifest, dict) or any(
        not isinstance(data_manifest.get(field), str) or not data_manifest[field].strip()
        for field in ("version", "pit_status")
    ):
        raise ExploreContractError("data_manifest requires version and pit_status")
    return signal_dates(config, state["calendar"])


def _member_keys(table, name, dates):
    index = date_index(table["date"], f"{name}.date")
    codes = table["stock_code"]
    if codes.hasnans or pd.api.types.infer_dtype(codes) not in ("empty", "string", "unicode"):
        raise ExploreContractError(f"{name}.stock_code must contain strings")
    keys = pd.MultiIndex.from_arrays([index, codes])
    if not keys.is_unique or not index.isin(dates).all():
        raise ExploreContractError(f"{name} has duplicate or off-schedule member keys")
    return keys


def _freeze_features(config, state, manifest):
    attempts = state["feature_manifest"]
    if not isinstance(attempts, list) or not attempts or any(
        not isinstance(item, dict) or any(
            not isinstance(item.get(key), str) or not item[key].strip()
            for key in ("feature", "status")
        ) for item in attempts
    ):
        raise ExploreContractError("feature_manifest must record every feature attempt")
    features = [item["feature"] for item in attempts]
    remaining = iter(features)
    for requested in config["features"]:
        if not any(name == requested for name in remaining):
            raise ExploreContractError("feature_manifest omitted or reordered an explicit attempt")
    unique_features = dict.fromkeys(features)
    if {"date", "stock_code"} & unique_features.keys():
        raise ExploreContractError("feature names cannot collide with member keys")
    if set(state["feature_values"].columns) - {"date", "stock_code"} != unique_features.keys():
        raise ExploreContractError("feature_values columns differ from the frozen feature manifest")
    interaction = config["interaction"]
    if interaction["auto"]:
        plan = [list(pair) for pair in islice(combinations(unique_features, 2), interaction["max_pairs"])]
    else:
        plan = interaction["pairs"]
    manifest["pair_plan"] = json_copy(plan)
    manifest["pair_plan_sha256"] = fingerprint(plan)
    return json_copy(plan)


def _accept_patch(module, required, config, state, payload, manifest, members):
    if any(key not in payload for key in required):
        raise ExploreContractError("stage omitted a required output")
    for name in required:
        if name in TABLE_COLUMNS:
            require_table(payload, name, TABLE_COLUMNS[name])
    current = {**state, **payload}
    if module == "data":
        payload["signal_dates"] = _validate_data(config, current)
        calendar = payload["calendar"]
        if not calendar["date"].is_monotonic_increasing:
            payload["calendar"] = calendar.sort_values("date", ignore_index=True)
    if module == "universe":
        members = _member_keys(payload["base_members"], "base_members", state["signal_dates"])
    if module in ("features", "returns"):
        name = required[0]
        keys = _member_keys(payload[name], name, state["signal_dates"])
        if len(keys) != len(members) or not (keys.equals(members) or keys.isin(members).all()):
            raise ExploreContractError(f"{name} must preserve the full A pool")
    if module == "features":
        payload["pair_plan"] = _freeze_features(config, current, manifest)
    if module == "returns":
        labels = payload["forward_returns"]
        valid = labels["return_status"].eq("ok")
        if labels["return_status"].isna().any() or not valid.eq(
            np.isfinite(labels["forward_return"])
        ).all() or labels.loc[~valid, "forward_return"].notna().any():
            raise ExploreContractError("forward return values must agree with their status")
    return members


def _publish_paths(result, paths, config):
    if not isinstance(paths, dict) or not all(
        isinstance(key, str) and isinstance(path, str) and path.strip()
        for key, path in paths.items()
    ):
        raise ExploreContractError("report_paths must map names to path strings")
    if bool(paths) != ("output_dir" in config):
        raise ExploreContractError("report_paths does not match the requested publication mode")
    result["report_paths"] = paths.copy()


def run_feature_exploration(config, inputs):
    """Evaluate fixed B attempts within A and return in-sample results with lineage."""
    return _run_feature_exploration(config, inputs, report_only=False)


def _run_feature_exploration_for_report(config, inputs):
    """Run for a caller that consumes the report instead of member tables."""
    return _run_feature_exploration(config, inputs, report_only=True)


def _run_feature_exploration(config, inputs, *, report_only):
    config = validate_config(config)
    if not isinstance(inputs, dict) or any(not isinstance(key, str) for key in inputs):
        raise ExploreContractError("inputs must be a string-keyed dict")
    frozen = {key: value for key, value in config.items() if key not in REPORT_OPTIONS}
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "config": json_copy(frozen),
        "config_sha256": fingerprint(frozen),
    }
    historical = config["data_mode"] == "historical_observation"
    warnings = ["historical_observation: archive replay without PIT assurance"] if historical else []
    summary = {
        "data_mode": config["data_mode"], "historical_observation": historical,
        "sample_scope": "in_sample", "stage_status": {},
    }
    result = {
        "mode": "explore", "status": "ok", "summary": summary, "warnings": warnings,
        "tables": {}, "manifest": manifest, "report_paths": {},
    }
    if not historical:
        # Local/archive sources and MCP receipts establish bytes and scope.
        # The RC17 distribution has no independent release/revision trust root.
        evidence = {
            "version": "unresolved",
            "pit_status": "unverified",
            "pit_evidence_status": "independent_evidence_unavailable",
        }
        _capture_manifest("data", {"data_manifest": evidence}, manifest)
        result["status"] = "blocked"
        summary.update(
            blocked_stage="data", blocked_reason="independent_pit_evidence_unavailable",
        )
        summary["stage_status"]["data"] = "blocked"
        warnings.append("严格时点需要独立核验披露、修订及输入绑定。当前来源无法提供该证据。")
        return result
    state = {"inputs": inputs.copy()}
    members = None

    for module, function, required in STAGES:
        if module == "interaction" and not config["interaction"]["enabled"]:
            summary["stage_status"][module] = "disabled"
            state.pop("feature_values", None)
            continue
        if module == "reporting":
            state["result"] = result
        if (
            module == "evaluation" and report_only and "output_dir" in config
            and config.get("include_securities") is not True
            and "exposures" not in state and "exposure_manifest" not in state
        ):
            state["retain_single_membership"] = False
        try:
            status, stage_warnings, payload = _call_stage(module, function, config, state)
            warnings.extend(stage_warnings)
            _capture_manifest(module, payload, manifest)
            if status != "blocked":
                members = _accept_patch(module, required, config, state, payload, manifest, members)
                if module == "returns" and not payload["forward_returns"]["return_status"].eq("ok").any():
                    status = "partial"
                    warnings.append("returns: no A-pool member has a usable forward return")
            if module == "reporting" and status != "blocked":
                _publish_paths(result, payload["report_paths"], config)
            for key in ("ranking_diagnostics", "pair_attempt_summary"):
                if key in payload:
                    summary[key] = payload[key]
        except Exception as error:
            if module == "reporting" and isinstance(error, ArtifactSizeLimitExceeded):
                raise
            # Module exceptions may include paths, raw rows, or credentials.
            detail = str(error) if isinstance(error, ExploreContractError) else type(error).__name__
            warnings.append(f"{module}: {detail}")
            payload, status = {}, "blocked"
        summary["stage_status"][module] = status
        if module != "data":
            result["tables"].update({
                key: table for key, table in payload.items()
                if isinstance(table, pd.DataFrame) and key != "feature_values"
            })
        if status == "blocked":
            summary["blocked_stage"] = module
            result["status"] = "blocked"
            break
        if status == "partial":
            result["status"] = "partial"
        state.update(payload)
        for key in RELEASE_AFTER.get(module, ()):
            state.pop(key, None)
    return result
