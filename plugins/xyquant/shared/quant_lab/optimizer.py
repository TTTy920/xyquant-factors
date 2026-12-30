"""Bounded, deterministic development-period search over RC10 rule strategies."""

from __future__ import annotations

from copy import deepcopy
from itertools import islice, product
import json
from math import isfinite, prod
import re

import pandas as pd

from .contracts import iso_date, validate_inputs
from .diagnosis import _baseline_strategy, _result, _run_attempt, diagnose_strategy

__all__ = ["diagnose_strategy", "optimize_strategy"]

_SIMPLE_PATHS = {"rule.top", "backtest.frequency", "backtest.every_n", "backtest.delay"}
_COMPONENT_PATH = re.compile(r"rule\.(score|conditions)\.(0|[1-9][0-9]*)\.(\w+)")
_COMPONENT_FIELDS = {"score": {"direction", "weight", "override"}, "conditions": {"op", "value"}}
_OBJECTIVES = {"total_return", "net_sharpe"}
_MAX_CANDIDATES = 30


def _grid_axes(grid, strategy):
    if not isinstance(grid, dict) or not all(isinstance(key, str) for key in grid):
        raise ValueError("parameter_grid must map parameter paths to nonempty lists")
    paths, axes = [], []
    for path, values in sorted(grid.items()):
        if path in _SIMPLE_PATHS:
            keys = path.split(".")
        else:
            match = _COMPONENT_PATH.fullmatch(path)
            if match is None:
                raise ValueError(f"unsupported search parameter: {path}")
            group, index_text, field = match.groups()
            index = int(index_text)
            if field not in _COMPONENT_FIELDS[group] or index >= len(strategy["rule"].get(group, [])):
                raise ValueError(f"unsupported search parameter: {path}")
            keys = ["rule", group, index, field]
        if not isinstance(values, list) or not values or any(
            type(value) not in (str, int, float, bool) for value in values
        ):
            raise ValueError(f"{path} must provide a nonempty list of JSON scalars")
        json.dumps(values, allow_nan=False)
        paths.append((path, keys))
        axes.append(values)
    return paths, axes


def _candidate(strategy, paths, combination):
    trial = deepcopy(strategy)
    changes = {}
    for (path, keys), value in zip(paths, combination):
        target = trial
        for key in keys[:-1]:
            target = target[key]
        target[keys[-1]] = value
        changes[path] = value
    return trial, changes


def _validate_development_scope(spec, inputs):
    period = spec.get("period")
    if period not in ("train", "validation"):
        raise ValueError("optimization requires period=train or period=validation with isolated input tables")
    validate_inputs(inputs)
    if any(name.startswith(("train.", "validation.", "test.")) or name == "test" for name in inputs):
        raise ValueError("optimization requires unprefixed tables from a single development period")
    cutoff = pd.Timestamp(spec["as_of"])
    # A passes E's physically sliced tables. Reject future rows handed directly to
    # this entry; the real calendar may include an extra known session for RC10.
    for name, table in inputs.items():
        if name == "calendar":
            continue
        for column in ("date", "available_date", "return_end_date", "label_end_date", "end_date"):
            if column in table and pd.to_datetime(table[column], errors="raise").gt(cutoff).any():
                raise ValueError(f"{name}.{column} extends beyond development as_of")
    return period


def _evaluation_window(spec):
    bounds = spec.get("evaluation_window")
    if bounds is None:
        return None
    if not isinstance(bounds, dict) or not {"start", "end"} <= bounds.keys() <= {"start", "end", "next_session"}:
        raise ValueError("evaluation_window requires start and end, with an optional known next_session")
    start = iso_date(bounds["start"], "evaluation_window.start")
    end = iso_date(bounds["end"], "evaluation_window.end")
    if not spec["as_of"] < start <= end:
        raise ValueError("evaluation_window must be ordered and strictly after development as_of")
    if "next_session" in bounds and iso_date(bounds["next_session"], "evaluation_window.next_session") <= end:
        raise ValueError("evaluation_window.next_session must be after its end")
    return bounds.copy()


def optimize_strategy(spec, inputs):
    """Compare a preregistered grid with the original on one development period."""
    strategy = _baseline_strategy(spec)
    period = _validate_development_scope(spec, inputs)
    evaluation_window = _evaluation_window(spec)
    paths, axes = _grid_axes(spec.get("parameter_grid", {}), strategy)
    budget = spec.get("max_candidates", _MAX_CANDIDATES)
    if type(budget) is not int or not 0 <= budget <= _MAX_CANDIDATES:
        raise ValueError("max_candidates must be an integer between 0 and 30")
    objective = spec.get("objective", "total_return")
    if objective not in _OBJECTIVES:
        raise ValueError("objective must be total_return or net_sharpe")
    threshold = spec.get("min_improvement", 1e-12)
    if type(threshold) not in (int, float) or not isfinite(threshold) or threshold < 0:
        raise ValueError("min_improvement must be finite and nonnegative")

    attempt, baseline = _run_attempt(spec, inputs, strategy, "baseline", "baseline", "original")
    attempts, runs = [attempt], [baseline]
    grid_size = prod(map(len, axes)) if axes else 0
    winner, best_strategy = "baseline", strategy
    baseline_score = baseline["metrics"][objective] if baseline is not None else None
    best_score = baseline_score
    seen = {attempt["strategy_json"]}
    if baseline is not None and axes:
        combinations = islice(product(*axes), budget)
        for index, combination in enumerate(combinations, 1):
            trial, changes = _candidate(strategy, paths, combination)
            attempt_id = f"candidate-{index}"
            encoded = json.dumps(trial, ensure_ascii=False, sort_keys=True, allow_nan=False)
            if encoded in seen:
                attempt = {
                    "attempt_id": attempt_id, "kind": "candidate", "name": attempt_id,
                    "status": "duplicate", "strategy_json": encoded, "error": None,
                }
                run = None
            else:
                seen.add(encoded)
                attempt, run = _run_attempt(spec, inputs, trial, attempt_id, "candidate", attempt_id, baseline)
            attempt["parameters_json"] = json.dumps(changes, ensure_ascii=False, sort_keys=True)
            attempts.append(attempt)
            runs.append(run)
            score = run["metrics"][objective] if run is not None else None
            if score is not None and baseline_score is not None and score - baseline_score > threshold and score > best_score:
                best_score, winner, best_strategy = score, attempt_id, trial

    status = "baseline_failed"
    if baseline is not None:
        status = "no_improvement"
        comparable_scores = [run["metrics"][objective] for run in runs[1:] if run is not None]
        comparable_scores = [score for score in comparable_scores if score is not None]
        if winner != "baseline":
            status = "improved"
        elif baseline_score is not None and comparable_scores and max(comparable_scores) <= baseline_score:
            status = "original_best"
    frozen_strategy = None
    if baseline is not None:
        frozen_strategy = deepcopy(best_strategy)
        if evaluation_window is not None:
            frozen_strategy["evaluation"] = evaluation_window
    summary = {
        "status": status, "decision": status, "as_of": spec["as_of"], "period": period,
        "strategy": frozen_strategy,
        "development_window": {key: strategy["backtest"][key] for key in ("start", "end")},
        "evaluation_window": evaluation_window,
        "selected_attempt_id": winner if baseline is not None else None,
        "objective": objective, "baseline_score": baseline_score, "selected_score": best_score,
        "min_improvement": threshold, "max_candidates": budget,
        "grid_size": grid_size, "grid_considered": len(attempts) - 1,
        "grid_remaining": grid_size - (len(attempts) - 1),
        "candidate_attempts": sum(row["status"] != "duplicate" for row in attempts[1:]),
    }
    result = _result(summary, attempts, runs, baseline)
    if baseline is not None and baseline_score is None:
        result["warnings"].append("Original objective is undefined. The original strategy was retained.")
    return result
