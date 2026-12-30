"""Common validation for the Quant Lab orchestration boundary."""

import json
import re
from datetime import date

import pandas as pd


PERIODS = ("train", "validation", "test")
TABLE_COLUMNS = {
    "prices": {"date", "stock_code", "adj_close", "listed"},
    "factors": {"date", "stock_code", "factor", "value", "available_date"},
    "calendar": {"date"},
    "universe": {"date", "stock_code"},
    "selections": {"date", "stock_code"},
}


def json_copy(value):
    """Copy JSON-compatible data and reject implicit coercion of object keys."""
    def validate(item):
        if isinstance(item, dict):
            for key, nested in item.items():
                if not isinstance(key, str):
                    raise ValueError("JSON object keys must be strings")
                validate(nested)
        elif isinstance(item, list):
            for nested in item:
                validate(nested)
        elif item is not None and not isinstance(item, (str, int, float, bool)):
            raise ValueError("value must be JSON-compatible")

    try:
        validate(value)
        return json.loads(json.dumps(value, allow_nan=False))
    except (OverflowError, RecursionError, TypeError, ValueError) as exc:
        raise ValueError("value must be JSON-compatible with finite numbers") from exc


def identifier(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", value):
        raise ValueError(f"{label} must be a 1–80 character ASCII identifier")
    return value


def iso_date(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError(f"{label} must be YYYY-MM-DD")
    try:
        parsed = date.fromisoformat(value)
        pd.Timestamp(parsed).as_unit("ns")
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"{label} must be a valid pandas date") from exc
    return value


def validate_inputs(inputs):
    """Check table structure without scanning values, including test data."""
    if not isinstance(inputs, dict):
        raise ValueError("inputs must be a table dictionary")
    for name, table in inputs.items():
        if not isinstance(name, str) or not isinstance(table, pd.DataFrame):
            raise ValueError("inputs must map table names to pandas DataFrames")
        if not table.columns.is_unique or not all(isinstance(col, str) for col in table.columns):
            raise ValueError(f"{name}: columns must have distinct string names")
        for column in TABLE_COLUMNS.get(name, set()):
            if column not in table:
                raise ValueError(f"{name}: missing column {column}")


def validate_result(result):
    if not isinstance(result, dict):
        raise ValueError("operation must return a result dictionary")
    if not isinstance(result.get("summary"), dict):
        raise ValueError("operation must return a summary dictionary")
    if not isinstance(result.get("warnings"), list) or not all(
        isinstance(warning, str) for warning in result["warnings"]
    ):
        raise ValueError("operation must return a list of warning strings")
    if not isinstance(result.get("tables"), dict) or not all(
        isinstance(name, str) and isinstance(table, pd.DataFrame)
        for name, table in result["tables"].items()
    ):
        raise ValueError("operation must return a dictionary of pandas tables")
    return result
