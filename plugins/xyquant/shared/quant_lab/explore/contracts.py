"""Public request validation and table contracts for Quant Lab explore."""

from hashlib import sha256
import json

import pandas as pd

from ..contracts import iso_date, json_copy


SCHEMA_VERSION = "explore/v1"
REPORT_OPTIONS = frozenset({"output_dir", "project_root", "include_securities"})
INPUT_COLUMNS = {
    "prices": ("date", "stock_code", "adj_close", "listed"),
    "factors": ("date", "stock_code", "factor", "value", "available_date"),
    "calendar": ("date",),
    "universe": ("date", "stock_code"),
}
TABLE_COLUMNS = {
    "base_members": ("date", "stock_code"),
    "feature_values": ("date", "stock_code"),
    "forward_returns": (
        "date", "stock_code", "entry_date", "exit_date", "forward_return", "return_status",
    ),
    "single_daily": (
        "date", "feature", "group", "count", "mean_return", "matched_base_return",
        "original_base_return", "excess_return",
    ),
    "correlations": (),
    "pair_daily": (
        "date", "feature_a", "feature_b", "group_a", "group_b", "count", "mean_return",
        "matched_base_return",
    ),
    "statistics": ("feature", "metric", "estimate", "n_obs", "p_value", "p_adjusted"),
    "stability": ("feature", "metric", "period", "estimate", "n_obs"),
    "ranking": ("feature", "rank", "status"),
}
DEFAULTS = {
    "universe": "all_listed",
    "frequency": "daily",
    "base_combine": "intersection",
    "feature_groups": [],
    "features": [],
    "entry_lag": 1,
    "holding_period": 5,
    "group_count": 5,
    "data_mode": "strict_pit",
}
INTERACTION_DEFAULTS = {
    "enabled": False, "pairs": [], "auto": False, "max_pairs": 10, "group_count": 3,
}


class ExploreContractError(ValueError):
    """An explore contract violation with a public-safe diagnostic."""


def fingerprint(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(encoded.encode("utf-8")).hexdigest()


def _name(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _name_list(value, label):
    if not isinstance(value, list) or not all(_name(item) for item in value):
        raise ExploreContractError(f"{label} must be a list of non-empty strings")


def _integer(value, label, minimum):
    if type(value) is not int or value < minimum:
        raise ExploreContractError(f"{label} must be an integer >= {minimum}")


def _validate_universe(universe):
    if universe in ("all_listed", "provided"):
        return
    if not isinstance(universe, dict):
        raise ExploreContractError("universe must identify a supported historical pool")
    if set(universe) == {"type", "code"} and universe["type"] == "index" and _name(universe["code"]):
        return
    if set(universe) == {"type", "stock_codes"} and universe["type"] == "custom":
        _name_list(universe["stock_codes"], "universe.stock_codes")
        if universe["stock_codes"]:
            return
    raise ExploreContractError("universe needs an index code or a non-empty custom stock list")


def _validate_conditions(conditions):
    if not isinstance(conditions, list):
        raise ExploreContractError("base_conditions must be an explicit list")
    for condition in conditions:
        if not isinstance(condition, dict) or set(condition) != {"factor", "op", "value"}:
            raise ExploreContractError("each base condition requires factor, op and value")
        factor, op, value = condition["factor"], condition["op"], condition["value"]
        if not _name(factor) or op not in ("top_pct", "bottom_pct", "gt", "ge", "lt", "le", "eq"):
            raise ExploreContractError("invalid base condition factor or operator")
        if type(value) not in (int, float):
            raise ExploreContractError("base condition value must be a number")
        if op in ("top_pct", "bottom_pct") and not 0 < value <= 1:
            raise ExploreContractError("base percentile must be in (0, 1]")


def _validate_interaction(request):
    if not isinstance(request, dict) or request.keys() - INTERACTION_DEFAULTS.keys():
        raise ExploreContractError("unsupported interaction configuration")
    interaction = {**json_copy(INTERACTION_DEFAULTS), **request}
    for flag in ("enabled", "auto"):
        if type(interaction[flag]) is not bool:
            raise ExploreContractError(f"interaction.{flag} must be a boolean")
    _integer(interaction["max_pairs"], "interaction.max_pairs", 1)
    _integer(interaction["group_count"], "interaction.group_count", 3)
    if interaction["group_count"] != 3:
        raise ExploreContractError("interaction.group_count must equal 3")
    pairs = interaction["pairs"]
    if not isinstance(pairs, list) or any(
        not isinstance(pair, list) or len(pair) != 2 or not all(_name(item) for item in pair)
        for pair in pairs
    ):
        raise ExploreContractError("interaction.pairs must be a list of two-feature lists")
    if len(pairs) > interaction["max_pairs"]:
        raise ExploreContractError("interaction.pairs exceeds max_pairs")
    if interaction["enabled"]:
        if bool(pairs) == interaction["auto"]:
            raise ExploreContractError("enabled interaction requires exactly one of pairs or auto")
    elif pairs or interaction["auto"]:
        raise ExploreContractError("interaction pair requests require enabled=true")
    return interaction


def validate_config(config):
    """Return a JSON-safe normalized copy without modifying the caller's request."""
    if not isinstance(config, dict):
        raise ExploreContractError("config must be a dict")
    date_keys = ("start_date", "end_date", "as_of")
    required = {*date_keys, "base_conditions"}
    allowed = required | DEFAULTS.keys() | REPORT_OPTIONS | {"interaction"}
    if required - config.keys():
        raise ExploreContractError("start_date, end_date, as_of and base_conditions are required")
    if config.keys() - allowed:
        raise ExploreContractError("unsupported explore config key")
    result = {**json_copy(DEFAULTS), **json_copy(config)}
    for key in date_keys:
        iso_date(result[key], key)
    if not result["start_date"] <= result["end_date"] <= result["as_of"]:
        raise ExploreContractError("require start_date <= end_date <= as_of")
    if result["frequency"] not in ("daily", "weekly", "monthly"):
        raise ExploreContractError("unsupported frequency")
    if result["data_mode"] not in ("strict_pit", "historical_observation"):
        raise ExploreContractError("unsupported data_mode")
    if result["base_combine"] not in ("intersection", "union"):
        raise ExploreContractError("base_combine must be intersection or union")
    _validate_universe(result["universe"])
    _validate_conditions(result["base_conditions"])
    for key in ("feature_groups", "features"):
        _name_list(result[key], key)
    if not (result["feature_groups"] or result["features"]):
        raise ExploreContractError("explicit feature_groups or features are required")
    _integer(result["entry_lag"], "entry_lag", 0)
    _integer(result["holding_period"], "holding_period", 1)
    _integer(result["group_count"], "group_count", 2)
    result["interaction"] = _validate_interaction(result.get("interaction", {}))
    for key in ("output_dir", "project_root"):
        if key in result and not _name(result[key]):
            raise ExploreContractError(f"{key} must be a non-empty path string")
    if "include_securities" in result and type(result["include_securities"]) is not bool:
        raise ExploreContractError("include_securities must be a boolean")
    return result


def require_table(state, name, columns):
    table = state.get(name)
    if not isinstance(table, pd.DataFrame):
        raise ExploreContractError(f"{name} must be a DataFrame")
    if not table.columns.is_unique or not set(columns).issubset(table.columns):
        raise ExploreContractError(f"{name} has duplicate or missing columns")
    return table


def date_index(series, label, *, nullable=False):
    if not pd.api.types.is_datetime64_dtype(series.dtype):
        raise ExploreContractError(f"{label} must use timezone-naive datetime dtype")
    index = pd.DatetimeIndex(series)
    valid = index.dropna() if index.hasnans else index
    if (not nullable and index.hasnans) or not valid.equals(valid.normalize()):
        raise ExploreContractError(f"{label} must contain normalized dates")
    return index


def signal_dates(config, calendar):
    dates = date_index(calendar["date"], "calendar.date")
    if not dates.is_unique:
        raise ExploreContractError("calendar.date must be unique")
    as_of = pd.Timestamp(config["as_of"])
    dates = dates[dates <= as_of].sort_values()
    frequency = config["frequency"]
    if frequency != "daily":
        periods = dates.to_period("W-SUN" if frequency == "weekly" else "M")
        period_end = ~periods.duplicated(keep="last")
        dates, periods = dates[period_end], periods[period_end]
        if len(periods) and periods[-1].end_time.normalize() > as_of:
            dates = dates[:-1]
    dates = dates[(dates >= config["start_date"]) & (dates <= config["end_date"])]
    if dates.empty:
        raise ExploreContractError("calendar has no eligible signal dates")
    return dates
