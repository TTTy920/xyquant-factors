"""Validate ordered Quant Lab plans and their data-access boundaries."""

from .contracts import PERIODS, identifier, iso_date, json_copy


OPERATIONS = {
    "hypothesis": ("hypothesis", "run_hypothesis"),
    "patterns": ("pattern", "learn_patterns"),
    "diagnose": ("optimizer", "diagnose_strategy"),
    "optimize": ("optimizer", "optimize_strategy"),
    "split": ("isolation", "split_inputs"),
    "freeze": ("freeze", "freeze_spec"),
    "verify": ("freeze", "verify_spec"),
    "load": ("adapters", "load_inputs"),
    "evaluate_frozen": ("adapters", "evaluate_frozen"),
    "screen_frozen": ("adapters", "screen_frozen"),
}
PARTITIONED = {"hypothesis", "patterns", "diagnose", "optimize", "evaluate_frozen", "screen_frozen"}
FROZEN_OPERATIONS = {"verify", "evaluate_frozen", "screen_frozen"}
MANAGED_PARAMETERS = {
    "as_of", "split", "period", "periods", "frozen", "expected_freeze_id", "data_version", "embargo_sessions",
}


def _validate_split(split, as_of):
    if (
        not isinstance(split, dict) or not set(PERIODS).issubset(split)
        or set(split) - {*PERIODS, "embargo_sessions", "endpoint_columns"}
    ):
        raise ValueError("split must specify train, validation and test")
    last_end = ""
    for period in PERIODS:
        bounds = split[period]
        if not isinstance(bounds, dict) or set(bounds) != {"start", "end"}:
            raise ValueError(f"{period} requires start and end")
        start = iso_date(bounds["start"], f"{period}.start")
        end = iso_date(bounds["end"], f"{period}.end")
        if not last_end < start <= end <= as_of:
            raise ValueError("split periods must be ordered, disjoint and at or before as_of")
        last_end = end
    if "embargo_sessions" in split and (
        type(split["embargo_sessions"]) is not int or split["embargo_sessions"] < 0
    ):
        raise ValueError("split.embargo_sessions must be a non-negative integer")
    if "endpoint_columns" in split:
        endpoints = split["endpoint_columns"]
        if not isinstance(endpoints, dict) or any(
            not name or not isinstance(columns, list) or not columns or any(
                not isinstance(col, str) or not col or col == "date" for col in columns
            )
            for name, columns in endpoints.items()
        ):
            raise ValueError("split.endpoint_columns requires lists of endpoint column names")


def _validate_links(step, previous, split):
    op = step["operation"]
    period = step.get("period")
    if "from_step" in step:
        source = previous.get(identifier(step["from_step"], "from_step"))
        if (source is None or source["operation"] not in PARTITIONED - FROZEN_OPERATIONS
                or op not in PARTITIONED - FROZEN_OPERATIONS or source.get("period") != period):
            raise ValueError("from_step must connect prior research output from the same period")
    if "strategy_from" in step:
        source = previous.get(identifier(step["strategy_from"], "strategy_from"))
        if (op != "freeze" or source is None or source["operation"] not in PARTITIONED - FROZEN_OPERATIONS
                or source.get("period") == "test" or "strategy" in step["spec"]):
            raise ValueError("strategy_from requires prior research summary and no explicit strategy")
    if op == "freeze" and "strategy_from" not in step and not isinstance(step["spec"].get("strategy"), dict):
        raise ValueError("freeze requires strategy or strategy_from")

    has_local = "frozen_from" in step
    has_record = "frozen_ref" in step
    if op not in FROZEN_OPERATIONS:
        if has_local or has_record:
            raise ValueError("frozen references are only for frozen operations")
        return
    if has_local == has_record:
        raise ValueError("provide exactly one of frozen_from and frozen_ref")
    if has_local:
        source = previous.get(identifier(step["frozen_from"], "frozen_from"))
        if source is None or source["operation"] != "freeze":
            raise ValueError("frozen_from must reference an earlier freeze step")
    if has_record:
        reference = step["frozen_ref"]
        if not isinstance(reference, dict) or set(reference) != {"experiment_id", "attempt_id", "step_id"}:
            raise ValueError("frozen_ref requires experiment_id, attempt_id and step_id")
        for key, value in reference.items():
            identifier(value, key)
    if op == "verify" and step["spec"]:
        raise ValueError("verify parameters must come from the frozen record")
    if split and op == "evaluate_frozen" and period == "test" and step["spec"]:
        raise ValueError("test evaluation parameters must be part of the frozen strategy")


def validate_plan(plan):
    if not isinstance(plan, dict):
        raise ValueError("plan must be a dictionary")
    plan = json_copy(plan)
    if set(plan) - {"as_of", "steps", "split", "data_version", "embargo_sessions"}:
        raise ValueError("unknown plan fields")
    as_of = iso_date(plan.get("as_of"), "as_of")
    split = plan.get("split")
    if "split" in plan:
        _validate_split(split, as_of)
    if "data_version" in plan and (
        not isinstance(plan["data_version"], str) or not plan["data_version"].strip()
    ):
        raise ValueError("data_version must be a non-empty string")
    if "embargo_sessions" in plan and (
        split is None or type(plan["embargo_sessions"]) is not int or plan["embargo_sessions"] < 0
    ):
        raise ValueError("embargo_sessions must be a non-negative integer for a split plan")
    if split and "embargo_sessions" in split and "embargo_sessions" in plan:
        if split["embargo_sessions"] != plan["embargo_sessions"]:
            raise ValueError("conflicting embargo_sessions values")
    steps = plan.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("plan requires a non-empty steps list")

    previous = {}
    seen_split = False
    for index, step in enumerate(steps):
        if not isinstance(step, dict) or set(step) - {
            "id", "operation", "spec", "period", "from_step", "frozen_from", "frozen_ref", "strategy_from",
        }:
            raise ValueError("invalid step fields")
        step_id = identifier(step.get("id"), "step id")
        operation = step.get("operation")
        if step_id in previous or not isinstance(operation, str) or operation not in OPERATIONS:
            raise ValueError("duplicate step id or unknown operation")
        spec = step.setdefault("spec", {})
        if not isinstance(spec, dict) or MANAGED_PARAMETERS.intersection(spec):
            raise ValueError("step spec cannot override managed parameters")
        period = step.get("period")
        if "period" in step and (operation not in PARTITIONED or period not in PERIODS or not split):
            raise ValueError("period is only valid for partitioned operations in a split plan")
        if split and operation in PARTITIONED and period is None:
            raise ValueError(f"{operation} requires a period")
        if operation in {"diagnose", "optimize"} and period not in {"train", "validation"}:
            raise ValueError(f"{operation} requires train or validation")
        if operation == "evaluate_frozen" and period != "test":
            raise ValueError("project evaluation requires the declared test period")
        if operation == "load" and (index != 0 or split):
            raise ValueError("load must be first and is only for plans without a split")
        if operation == "split":
            if not split or seen_split or index == len(steps) - 1:
                raise ValueError("split requires one explicit split plan and a downstream step")
            if index != 0:
                raise ValueError("split must be the first step of a split plan")
            if spec:
                raise ValueError("split parameters must be on the plan")
            seen_split = True
        elif split and operation != "load" and not seen_split:
            raise ValueError("split must run before research, freeze, or verify")
        if period == "test" and (operation != "evaluate_frozen" or index != len(steps) - 1):
            raise ValueError("test requires terminal evaluate_frozen")
        _validate_links(step, previous, split)
        previous[step_id] = step
    return plan
