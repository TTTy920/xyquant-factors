"""Single-round point-in-time investment idea validation (0.5.0-rc.12).

Supports three default modes reusing quant_lab.hypothesis on the exact same
historical universe, signal dates, and holding horizons:
- condition: condition A vs contemporaneous pool
- compare: condition A vs condition B (with pool references)
- incremental: condition A vs A+B (combined) incremental effect

Optional industry & market-cap matching, event deduplication sensitivity, and
structured risk/stability diagnostics are built on strict point-in-time data.
"""
from __future__ import annotations

from math import isfinite

import numpy as np
import pandas as pd

from factor_lab_engine.calendar import select_rebalance_dates

from .contracts import identifier, iso_date, json_copy, validate_inputs
from .hypothesis import _disclosed, _finite, _run_hypothesis, _snapshot, _table
from .matching import match_controls
from .robustness import stability
from .statistics import date_statistics


IDEA_MODES = ("condition", "compare", "incremental")
DEDUP_MODES = ("edge", "non_overlap", "cooldown")
_MODE_LABELS = {
    "condition": "条件验证",
    "compare": "对比研究",
    "incremental": "增量研究",
}
_PRIMARY_CONTRASTS = {
    "condition": "A_minus_pool",
    "compare": "A_minus_B",
    "incremental": "AB_minus_A",
}

_ALLOWED_TOP_KEYS = {
    "mode", "idea_id", "title", "as_of", "start", "end", "frequency",
    "horizons", "combine", "conditions", "matching", "dedup", "return_clip",
    "calendar_through", "statistics", "stability", "sources",
}
_FORBIDDEN_TOP_KEYS = {
    "parameter_grid", "search_space", "auto_expand", "expand_ideas", "sweep",
    "grid", "optimize", "train", "learn", "backtest", "recommend",
    "recommendation", "strategy", "steps", "split",
}
_ALLOWED_CONDITION_KEYS = {
    "factor", "technical", "transform", "lookback", "rank_direction",
    "max_age_days", "op", "threshold",
}
_FORBIDDEN_CONDITION_KEYS = {
    "thresholds", "groups", "factors", "candidates", "grid", "sweep",
    "auto_tune", "pool_override", "universe_override",
}
_OPERATORS = {"gt", "ge", "lt", "le", "eq", "ne", "between"}
_TRANSFORMS = {"value", "rank", "change", "change_rank", "rank_change"}
_TECHNICALS = {"momentum", "close_to_sma", "pullback"}

_HEADLINE_COLUMNS = [
    "horizon", "contrast", "signal_dates", "valid_dates", "mean_return",
    "median_return", "date_sd", "win_rate", "worst_date_return",
    "best_date_return", "hac_se", "ci_low", "ci_high", "p_value",
    "holm_p_value", "stat_status", "significant", "matched_contrast",
    "matched_valid_dates", "matched_mean_return",
]
_CONTRAST_COLUMNS = [
    "date", "horizon", "entry_date", "return_end_date", "contrast",
    "denominator_n", "valid_n", "return",
]
_STATISTICS_COLUMNS = [
    "hypothesis", "contrast", "horizon", "n_dates", "mean_return", "date_sd",
    "standardized_mean", "hac_lags", "status", "hac_se", "ci_low", "ci_high",
    "p_value", "holm_p_value", "significant",
]
_DEDUP_COLUMNS = [
    "dedup_mode", "horizon", "contrast", "raw_event_n", "retained_event_n",
    "suppressed_event_n", "retention_rate", "raw_valid_dates",
    "dedup_valid_dates", "raw_mean_return", "dedup_mean_return",
    "mean_return_delta", "sign_consistent",
]
_RISK_SUMMARY_COLUMNS = [
    "horizon", "target", "valid_dates", "zero_member_dates", "avg_member_n",
    "min_member_n", "unique_stocks", "top1_stock_event_share",
    "condition_missing_rate", "immature_rate", "missing_price_rate",
    "mean_return", "median_return", "date_sd", "win_rate",
    "worst_date_return", "best_date_return", "p05_date_return",
    "mean_max_adverse_change", "worst_max_adverse_change", "complete_windows",
    "positive_window_share", "worst_window_mean", "leave_one_window_out_low",
    "leave_one_window_out_high", "years", "positive_year_share",
    "worst_year_return",
]
_RISK_FLAG_COLUMNS = [
    "flag_id", "severity", "horizon", "message", "metric", "value",
]
_MATCH_COLUMNS = [
    "contrast", "date", "treated_code", "control_code", "industry",
    "treated_cap", "control_cap", "log_cap_distance",
]
_MATCH_DIAG_COLUMNS = [
    "contrast", "date", "treated_n", "matched_n", "matched_rate",
    "unmatched_no_control_n", "outside_cap_caliper_n", "missing_covariate_n",
]


class IdeaClarificationError(ValueError):
    """Raised when an idea spec is missing required fields, ambiguous, or violates guardrails."""

    def __init__(self, message: str, clarifications: list[dict] | None = None):
        super().__init__(message)
        self.clarifications = list(clarifications or [])

    def to_dict(self) -> dict:
        return {"error": str(self), "clarifications": list(self.clarifications)}


def _is_number(value) -> bool:
    return type(value) in (int, float) and isfinite(value)


def _is_nonempty_str(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _issue(field: str, issue: str, message: str, options=None) -> dict:
    item = {"field": field, "issue": issue, "message": message}
    if options is not None:
        item["options"] = list(options)
    return item


def _valid_threshold(value, operator: str) -> bool:
    if operator != "between":
        return _is_number(value)
    return (
        isinstance(value, list)
        and len(value) == 2
        and all(_is_number(bound) for bound in value)
        and value[0] <= value[1]
    )


def _validate_condition_item(name: str, condition, issues: list[dict]) -> dict | None:
    prefix = f"conditions.{name}"
    if not isinstance(condition, dict):
        issues.append(_issue(prefix, "invalid_type", f"{prefix} 必须是 JSON 对象。"))
        return None

    forbidden = sorted(set(condition) & _FORBIDDEN_CONDITION_KEYS)
    if forbidden:
        issues.append(_issue(
            prefix, "forbidden_single_round",
            f"{prefix} 包含默认单轮验证禁止的字段：{', '.join(forbidden)}。"
            "单轮验证不支持多阈值扫描、自动分组寻优、换因子或覆盖股票池。",
        ))
    unknown = sorted(set(condition) - _ALLOWED_CONDITION_KEYS - _FORBIDDEN_CONDITION_KEYS)
    if unknown:
        issues.append(_issue(prefix, "unknown_field", f"{prefix} 包含未识别字段：{', '.join(unknown)}。"))

    has_factor = "factor" in condition and condition["factor"] is not None
    has_technical = "technical" in condition and condition["technical"] is not None
    if has_factor and has_technical:
        issues.append(_issue(
            prefix, "ambiguous_signal_source",
            f"{prefix} 同时指定了 factor 与 technical，请二选一明确条件来源。",
            options=["factor", "technical"],
        ))
    elif not has_factor and not has_technical:
        issues.append(_issue(
            prefix, "missing_required",
            f"{prefix} 必须显式指定 factor 或 technical 之一。",
            options=["factor", "technical"],
        ))

    if has_factor and not _is_nonempty_str(condition["factor"]):
        issues.append(_issue(f"{prefix}.factor", "invalid_value", f"{prefix}.factor 必须是非空字符串。"))
    if has_technical and condition["technical"] not in _TECHNICALS:
        issues.append(_issue(
            f"{prefix}.technical", "invalid_value",
            f"{prefix}.technical 须为 {', '.join(sorted(_TECHNICALS))} 之一。",
            options=sorted(_TECHNICALS),
        ))

    transform = condition.get("transform", "value")
    if transform not in _TRANSFORMS:
        issues.append(_issue(
            f"{prefix}.transform", "invalid_value",
            f"{prefix}.transform 须为 {', '.join(sorted(_TRANSFORMS))} 之一。",
            options=sorted(_TRANSFORMS),
        ))
    elif has_technical and transform not in {"value", "rank"}:
        issues.append(_issue(
            f"{prefix}.transform", "invalid_value",
            f"技术指标条件 {prefix}.transform 仅支持 value 或 rank。",
            options=["value", "rank"],
        ))

    needs_lookback = has_technical or transform in {"change", "change_rank", "rank_change"}
    if needs_lookback:
        lookback = condition.get("lookback")
        if type(lookback) is not int or lookback < 1:
            issues.append(_issue(
                f"{prefix}.lookback", "missing_required" if "lookback" not in condition else "invalid_value",
                f"{prefix}.lookback 必须是显式的正整数（交易日数）。",
            ))
    elif "lookback" in condition and condition["lookback"] is not None:
        if type(condition["lookback"]) is not int or condition["lookback"] < 1:
            issues.append(_issue(f"{prefix}.lookback", "invalid_value", f"{prefix}.lookback 必须是正整数。"))

    needs_rank_dir = transform in {"rank", "change_rank", "rank_change"}
    if needs_rank_dir:
        if "rank_direction" not in condition or condition["rank_direction"] is None:
            issues.append(_issue(
                f"{prefix}.rank_direction", "ambiguous_direction",
                f"{prefix} 使用分位变换 {transform}，请显式指定 rank_direction（high 或 low），不静默猜测方向。",
                options=["high", "low"],
            ))
        elif condition["rank_direction"] not in {"high", "low"}:
            issues.append(_issue(
                f"{prefix}.rank_direction", "invalid_value",
                f"{prefix}.rank_direction 须为 high 或 low。",
                options=["high", "low"],
            ))
    elif "rank_direction" in condition and condition["rank_direction"] is not None:
        if condition["rank_direction"] not in {"high", "low"}:
            issues.append(_issue(
                f"{prefix}.rank_direction", "invalid_value",
                f"{prefix}.rank_direction 须为 high 或 low。",
                options=["high", "low"],
            ))

    if "max_age_days" in condition and condition["max_age_days"] is not None:
        age = condition["max_age_days"]
        if has_technical or type(age) is not int or age < 0:
            issues.append(_issue(
                f"{prefix}.max_age_days", "invalid_value",
                f"{prefix}.max_age_days 仅适用于因子条件且须为非负整数。",
            ))

    operator = condition.get("op")
    if operator is None:
        issues.append(_issue(
            f"{prefix}.op", "missing_required",
            f"{prefix}.op 必须显式指定比较符，不静默猜测。",
            options=sorted(_OPERATORS),
        ))
    elif operator not in _OPERATORS:
        issues.append(_issue(
            f"{prefix}.op", "invalid_value",
            f"{prefix}.op 须为 {', '.join(sorted(_OPERATORS))} 之一。",
            options=sorted(_OPERATORS),
        ))

    if "threshold" not in condition or condition["threshold"] is None:
        issues.append(_issue(f"{prefix}.threshold", "missing_required", f"{prefix}.threshold 必须显式提供有限数值。"))
    elif operator in _OPERATORS and not _valid_threshold(condition["threshold"], operator):
        if operator == "between":
            issues.append(_issue(
                f"{prefix}.threshold", "invalid_value",
                f"{prefix}.threshold 在 op=between 时须为升序有限二元区间 [low, high]。",
            ))
        else:
            issues.append(_issue(
                f"{prefix}.threshold", "invalid_value",
                f"{prefix}.threshold 须为单个有限数值（不支持多阈值数组）。",
            ))

    if issues:
        return None
    normalized = {k: v for k, v in condition.items() if v is not None}
    normalized["transform"] = transform
    return normalized


def validate_idea_spec(spec: dict, *, cli_mode: str | None = None) -> dict:
    """Validate and normalize a single-round idea validation specification.

    Raises IdeaClarificationError on missing required parameters, ambiguous
    inputs, mode conflicts, or forbidden multi-round/optimization fields.
    """
    if not isinstance(spec, dict):
        raise IdeaClarificationError(
            "投资想法验证规范必须是 JSON 对象。",
            [_issue("spec", "invalid_type", "顶层配置必须是 JSON 对象。")],
        )
    try:
        raw = json_copy(spec)
    except ValueError as exc:
        raise IdeaClarificationError(
            f"投资想法验证规范不是合法的有限数值 JSON：{exc}",
            [_issue("spec", "invalid_json", str(exc))],
        ) from exc

    issues: list[dict] = []

    forbidden = sorted(set(raw) & _FORBIDDEN_TOP_KEYS)
    if forbidden:
        issues.append(_issue(
            "spec", "forbidden_single_round",
            f"默认单轮投资想法验证禁止包含扩题、寻优、训练、推荐或回测字段：{', '.join(forbidden)}。"
            "名单学习与显式策略优化请使用 stock-selection，或显式调用保留的旧命令。",
        ))

    unknown = sorted(set(raw) - _ALLOWED_TOP_KEYS - _FORBIDDEN_TOP_KEYS)
    if unknown:
        issues.append(_issue("spec", "unknown_field", f"未识别的配置字段：{', '.join(unknown)}。"))

    spec_mode = raw.get("mode")
    if cli_mode is not None:
        if cli_mode not in IDEA_MODES:
            issues.append(_issue("mode", "invalid_value", f"--mode 须为 {', '.join(IDEA_MODES)} 之一。", options=IDEA_MODES))
        elif spec_mode is not None and spec_mode != cli_mode:
            issues.append(_issue(
                "mode", "mode_conflict",
                f"命令行 --mode={cli_mode} 与配置内 mode={spec_mode} 冲突，请明确统一模式。",
                options=[cli_mode, spec_mode],
            ))
        mode = cli_mode if cli_mode in IDEA_MODES else None
    else:
        if spec_mode is None:
            issues.append(_issue(
                "mode", "missing_required",
                "请显式指定研究模式 mode：condition（条件验证）、compare（对比研究）或 incremental（增量研究）。",
                options=IDEA_MODES,
            ))
            mode = None
        elif spec_mode not in IDEA_MODES:
            issues.append(_issue("mode", "invalid_value", f"mode 须为 {', '.join(IDEA_MODES)} 之一。", options=IDEA_MODES))
            mode = None
        else:
            mode = spec_mode

    idea_id = raw.get("idea_id")
    if idea_id is not None:
        try:
            identifier(idea_id, "idea_id")
        except ValueError as exc:
            issues.append(_issue("idea_id", "invalid_value", str(exc)))

    title = raw.get("title")
    if title is not None and not _is_nonempty_str(title):
        issues.append(_issue("title", "invalid_value", "title 必须是非空字符串或省略。"))

    parsed_dates: dict[str, str] = {}
    for field in ("as_of", "start", "end"):
        val = raw.get(field)
        if val is None:
            issues.append(_issue(field, "missing_required", f"请显式指定 {field}（YYYY-MM-DD），不静默推断日期区间。"))
        else:
            try:
                parsed_dates[field] = iso_date(val, field)
            except ValueError as exc:
                issues.append(_issue(field, "invalid_value", str(exc)))
    if {"as_of", "start", "end"} <= set(parsed_dates):
        if parsed_dates["start"] > parsed_dates["end"]:
            issues.append(_issue("start", "invalid_range", "start 必须早于或等于 end。"))
        if parsed_dates["end"] > parsed_dates["as_of"]:
            issues.append(_issue(
                "end", "strict_pit_violation",
                "end 晚于 as_of；严格时点模式不静默截断区间，请明确调整 end 或 as_of。",
            ))

    calendar_through = raw.get("calendar_through")
    if calendar_through is not None:
        try:
            calendar_through = iso_date(calendar_through, "calendar_through")
            if "as_of" in parsed_dates and calendar_through > parsed_dates["as_of"]:
                issues.append(_issue("calendar_through", "strict_pit_violation", "calendar_through 必须早于或等于 as_of。"))
        except ValueError as exc:
            issues.append(_issue("calendar_through", "invalid_value", str(exc)))

    frequency = raw.get("frequency")
    if frequency is None:
        issues.append(_issue(
            "frequency", "missing_required",
            "请显式指定信号频率 frequency（monthly 或 daily），不静默猜测。",
            options=["monthly", "daily"],
        ))
    elif frequency not in {"monthly", "daily"}:
        issues.append(_issue(
            "frequency", "invalid_value",
            "frequency 须为 monthly 或 daily。",
            options=["monthly", "daily"],
        ))

    horizons = raw.get("horizons")
    normalized_horizons = None
    if horizons is None:
        issues.append(_issue("horizons", "missing_required", "请显式指定持有期列表 horizons（正整数交易日数）。"))
    elif not isinstance(horizons, list) or not horizons or any(type(h) is not int or h < 1 for h in horizons):
        issues.append(_issue("horizons", "invalid_value", "horizons 必须是非空正整数列表。"))
    else:
        normalized_horizons = sorted(set(horizons))

    combine = raw.get("combine")
    normalized_combine = None
    if mode == "incremental":
        if combine is None:
            normalized_combine = "all"
        elif combine not in {"all", "any"}:
            issues.append(_issue("combine", "invalid_value", "incremental 模式的 combine 须为 all 或 any。", options=["all", "any"]))
        else:
            normalized_combine = combine
    elif combine is not None:
        issues.append(_issue(
            "combine", "ambiguous_field",
            f"{mode or '非 incremental'} 模式不接受 combine 参数；若要验证 A+B 叠加增量，请改用 mode=incremental。",
            options=["incremental"],
        ))

    conditions = raw.get("conditions")
    normalized_conditions: dict[str, dict] = {}
    if not isinstance(conditions, dict) or not conditions:
        issues.append(_issue("conditions", "missing_required", "请显式提供 conditions 对象。"))
    else:
        keys = set(conditions)
        if mode == "condition":
            if "B" in keys:
                issues.append(_issue(
                    "conditions", "ambiguous_mode_for_conditions",
                    "condition 模式仅验证单个条件 A，但配置中提供了 B；请明确是否应改用 compare（A/B 对比）或 incremental（A 与 A+B 增量）。",
                    options=["compare", "incremental"],
                ))
            elif keys != {"A"}:
                issues.append(_issue("conditions", "invalid_keys", "condition 模式要求 conditions 仅包含键 A。"))
        elif mode in {"compare", "incremental"}:
            if keys != {"A", "B"}:
                issues.append(_issue(
                    "conditions", "invalid_keys",
                    f"{mode} 模式要求 conditions 精确包含键 A 与 B。",
                ))
        elif keys not in ({"A"}, {"A", "B"}):
            issues.append(_issue("conditions", "invalid_keys", "conditions 仅支持键 A 或 A、B。"))

        for name in sorted(k for k in keys if k in {"A", "B"}):
            cond_issues: list[dict] = []
            cleaned = _validate_condition_item(name, conditions[name], cond_issues)
            issues.extend(cond_issues)
            if cleaned is not None:
                normalized_conditions[name] = cleaned

    matching = raw.get("matching")
    normalized_matching = None
    if matching is not None and matching is not False:
        if matching is True:
            issues.append(_issue(
                "matching", "missing_required",
                "启用行业市值匹配时，matching 须为包含 cap_factor（市值因子名）的对象，且需提供含 available_date 的 industries 表。",
            ))
        elif not isinstance(matching, dict):
            issues.append(_issue("matching", "invalid_type", "matching 须为 JSON 对象或 null。"))
        else:
            allowed_m = {"cap_factor", "max_cap_ratio", "max_age_days"}
            extra_m = sorted(set(matching) - allowed_m)
            if extra_m:
                issues.append(_issue("matching", "unknown_field", f"matching 包含未识别字段：{', '.join(extra_m)}。"))
            if not _is_nonempty_str(matching.get("cap_factor")):
                issues.append(_issue("matching.cap_factor", "missing_required", "matching.cap_factor 须为非空市值因子名。"))
            ratio = matching.get("max_cap_ratio", 1.5)
            if not _is_number(ratio) or ratio < 1:
                issues.append(_issue("matching.max_cap_ratio", "invalid_value", "matching.max_cap_ratio 须为 >= 1 的有限数值。"))
            age = matching.get("max_age_days", 0)
            if type(age) is not int or age < 0:
                issues.append(_issue("matching.max_age_days", "invalid_value", "matching.max_age_days 须为非负整数。"))
            if not extra_m and _is_nonempty_str(matching.get("cap_factor")) and _is_number(ratio) and ratio >= 1 and type(age) is int and age >= 0:
                normalized_matching = {
                    "cap_factor": matching["cap_factor"].strip(),
                    "max_cap_ratio": float(ratio),
                    "max_age_days": age,
                }

    dedup = raw.get("dedup")
    normalized_dedup = {"enabled": True, "modes": ["edge", "non_overlap"], "cooldown_sessions": 0}
    if dedup is not None:
        if not isinstance(dedup, dict):
            issues.append(_issue("dedup", "invalid_type", "dedup 须为 JSON 对象。"))
        else:
            allowed_d = {"enabled", "modes", "cooldown_sessions"}
            extra_d = sorted(set(dedup) - allowed_d)
            if extra_d:
                issues.append(_issue("dedup", "unknown_field", f"dedup 包含未识别字段：{', '.join(extra_d)}。"))
            enabled = dedup.get("enabled", True)
            if type(enabled) is not bool:
                issues.append(_issue("dedup.enabled", "invalid_value", "dedup.enabled 须为布尔值。"))
                enabled = True
            cooldown = dedup.get("cooldown_sessions", 0)
            if type(cooldown) is not int or cooldown < 0:
                issues.append(_issue("dedup.cooldown_sessions", "invalid_value", "dedup.cooldown_sessions 须为非负整数。"))
                cooldown = 0
            modes_explicit = "modes" in dedup and dedup["modes"] is not None
            if not enabled:
                modes_list: list[str] = []
            elif modes_explicit:
                raw_modes = dedup["modes"]
                if (
                    not isinstance(raw_modes, list)
                    or not raw_modes
                    or any(m not in DEDUP_MODES for m in raw_modes)
                    or len(set(raw_modes)) != len(raw_modes)
                ):
                    issues.append(_issue(
                        "dedup.modes", "invalid_value",
                        f"dedup.modes 须为 {', '.join(DEDUP_MODES)} 的非空无重复子集。",
                        options=DEDUP_MODES,
                    ))
                    modes_list = []
                else:
                    modes_list = list(raw_modes)
                    if "cooldown" in modes_list and cooldown < 1:
                        issues.append(_issue(
                            "dedup.cooldown_sessions", "missing_required",
                            "dedup.modes 包含 cooldown 时，必须指定正整数 cooldown_sessions。",
                        ))
                    if cooldown > 0 and "cooldown" not in modes_list:
                        issues.append(_issue(
                            "dedup", "ambiguous_field",
                            "已设置 cooldown_sessions > 0，但 dedup.modes 未包含 cooldown，请明确是否启用冷却期去重。",
                        ))
            else:
                modes_list = ["edge", "non_overlap", *(["cooldown"] if cooldown > 0 else [])]
            normalized_dedup = {
                "enabled": enabled,
                "modes": modes_list,
                "cooldown_sessions": cooldown,
            }

    return_clip = raw.get("return_clip")
    if return_clip is not None:
        if (
            not isinstance(return_clip, list)
            or len(return_clip) != 2
            or not all(_is_number(v) for v in return_clip)
            or return_clip[0] >= return_clip[1]
        ):
            issues.append(_issue("return_clip", "invalid_value", "return_clip 须为严格递增的有限二元数组 [low, high]。"))

    stats_raw = raw.get("statistics") or {}
    normalized_stats = {"min_dates": 20, "alpha": 0.05, "hac_lags": None}
    if not isinstance(stats_raw, dict):
        issues.append(_issue("statistics", "invalid_type", "statistics 须为 JSON 对象。"))
    else:
        extra_s = sorted(set(stats_raw) - {"min_dates", "alpha", "hac_lags"})
        if extra_s:
            issues.append(_issue("statistics", "unknown_field", f"statistics 包含未识别字段：{', '.join(extra_s)}。"))
        min_dates = stats_raw.get("min_dates", 20)
        if type(min_dates) is not int or min_dates < 3:
            issues.append(_issue("statistics.min_dates", "invalid_value", "statistics.min_dates 须为 >= 3 的整数。"))
        alpha = stats_raw.get("alpha", 0.05)
        if not _is_number(alpha) or not 0 < alpha < 1:
            issues.append(_issue("statistics.alpha", "invalid_value", "statistics.alpha 须在 (0, 1) 之间。"))
        hac_lags = stats_raw.get("hac_lags")
        if hac_lags is not None and (type(hac_lags) is not int or hac_lags < 0):
            issues.append(_issue("statistics.hac_lags", "invalid_value", "statistics.hac_lags 须为非负整数或 null。"))
        normalized_stats = {"min_dates": min_dates, "alpha": float(alpha) if _is_number(alpha) else 0.05, "hac_lags": hac_lags}

    stab_raw = raw.get("stability") or {}
    normalized_stab = {"window_dates": 20, "min_windows": 2}
    if not isinstance(stab_raw, dict):
        issues.append(_issue("stability", "invalid_type", "stability 须为 JSON 对象。"))
    else:
        extra_st = sorted(set(stab_raw) - {"window_dates", "min_windows"})
        if extra_st:
            issues.append(_issue("stability", "unknown_field", f"stability 包含未识别字段：{', '.join(extra_st)}。"))
        window_dates = stab_raw.get("window_dates", 20)
        if type(window_dates) is not int or window_dates < 1:
            issues.append(_issue("stability.window_dates", "invalid_value", "stability.window_dates 须为正整数。"))
        min_windows = stab_raw.get("min_windows", 2)
        if type(min_windows) is not int or min_windows < 2:
            issues.append(_issue("stability.min_windows", "invalid_value", "stability.min_windows 须为 >= 2 的整数。"))
        normalized_stab = {"window_dates": window_dates, "min_windows": min_windows}

    sources = raw.get("sources")
    if sources is not None and not isinstance(sources, dict):
        issues.append(_issue("sources", "invalid_type", "sources 须为 JSON 对象。"))

    if issues:
        headline_msg = "；".join(item["message"] for item in issues[:3])
        if len(issues) > 3:
            headline_msg += f"（另有 {len(issues) - 3} 项需澄清）"
        raise IdeaClarificationError(headline_msg, issues)

    normalized = {
        "mode": mode,
        "idea_id": idea_id,
        "title": title.strip() if isinstance(title, str) else None,
        "as_of": parsed_dates["as_of"],
        "start": parsed_dates["start"],
        "end": parsed_dates["end"],
        "frequency": frequency,
        "horizons": normalized_horizons,
        "combine": normalized_combine,
        "conditions": normalized_conditions,
        "matching": normalized_matching,
        "dedup": normalized_dedup,
        "return_clip": [float(return_clip[0]), float(return_clip[1])] if return_clip is not None else None,
        "calendar_through": calendar_through,
        "statistics": normalized_stats,
        "stability": normalized_stab,
    }
    if sources is not None:
        normalized["sources"] = sources
    return normalized


def _scheduled_dates(spec: dict, calendar: pd.DataFrame) -> list[str]:
    as_of = pd.Timestamp(spec["as_of"])
    axis = pd.DatetimeIndex(calendar["date"]).sort_values()
    if axis.empty:
        raise ValueError("calendar has no sessions at or before as_of")
    dates = axis.strftime("%Y-%m-%d").tolist()
    through = axis[-1]
    if spec.get("calendar_through") is not None:
        through = pd.Timestamp(spec["calendar_through"])
        if not axis[-1] <= through <= as_of:
            raise ValueError("calendar_through must cover the last visible session and be at or before as_of")
    else:
        month_end = axis[-1] + pd.offsets.MonthEnd(0)
        if month_end <= as_of and axis[-1] >= pd.offsets.BDay().rollback(month_end):
            through = month_end
    return select_rebalance_dates(
        dates, spec["start"], spec["end"], spec["frequency"],
        calendar_through=through.date().isoformat(),
    )


def _check_strict_pit_inputs(spec: dict, inputs: dict) -> tuple[pd.DataFrame, list[str]]:
    validate_inputs(inputs)
    as_of = pd.Timestamp(spec["as_of"])
    for req in ("calendar", "prices", "universe"):
        if req not in inputs:
            raise ValueError(f"缺少必填输入表 {req}；严格时点模式不自动补全或降级。")
    needs_factors = (
        any("factor" in rule for rule in spec["conditions"].values())
        or spec["matching"] is not None
    )
    if needs_factors and "factors" not in inputs:
        raise ValueError("条件或匹配需要 factors 表（须含 available_date 列）；严格时点模式不降级。")
    if spec["matching"] is not None and "industries" not in inputs:
        raise ValueError("启用行业市值匹配需要 industries 表（须含 date, stock_code, industry, available_date 列）；严格时点模式不降级。")

    calendar = _table(inputs, "calendar", ["date"], as_of, unique=["date"])
    scheduled = _scheduled_dates(spec, calendar)

    if "universe_status" in inputs and scheduled:
        status_df = _table(inputs, "universe_status", ["date", "known"], as_of, unique=["date"])
        status_map = status_df.set_index("date")["known"]
        unknown_days = []
        for day_str in scheduled:
            ts = pd.Timestamp(day_str)
            if ts not in status_map.index:
                unknown_days.append(day_str)
            else:
                val = status_map.loc[ts]
                if pd.isna(val) or not bool(val):
                    unknown_days.append(day_str)
        if unknown_days:
            sample = ", ".join(unknown_days[:5])
            raise ValueError(
                f"计划信号日存在未知的历史股票池覆盖（{sample} 等共 {len(unknown_days)} 日）；"
                "严格时点缺证据不降级。"
            )
    return calendar, scheduled


def _safe_float(value) -> float | None:
    if value is None or pd.isna(value):
        return None
    val = float(value)
    return val if isfinite(val) else None


def _build_mode_contrasts(mode: str, combine: str | None, periods: pd.DataFrame) -> pd.DataFrame:
    if periods.empty:
        return pd.DataFrame(columns=_CONTRAST_COLUMNS)

    rows = []
    key_cols = ["date", "horizon", "entry_date", "return_end_date"]
    for key, grp in periods.groupby(key_cols, sort=True, dropna=False):
        by_cohort = {row.cohort: row for row in grp.itertuples(index=False)}
        pool = by_cohort["pool"]
        pool_mean = pool.mean_return

        def add_diff(contrast_name: str, left_name: str, right_name: str, *, use_min_counts: bool):
            left = by_cohort[left_name]
            right = by_cohort[right_name]
            denom = min(int(left.member_n), int(right.member_n)) if use_min_counts else int(left.member_n)
            valid = min(int(left.valid_n), int(right.valid_n)) if use_min_counts else int(left.valid_n)
            diff = (
                float(left.mean_return - right.mean_return)
                if pd.notna(left.mean_return) and pd.notna(right.mean_return)
                else np.nan
            )
            rows.append((*key, contrast_name, denom, valid, diff))

        if mode == "condition":
            add_diff("A_minus_pool", "A", "pool", use_min_counts=False)
            add_diff("neither_minus_pool", "neither", "pool", use_min_counts=False)
        elif mode == "compare":
            add_diff("A_minus_B", "A", "B", use_min_counts=True)
            add_diff("A_minus_pool", "A", "pool", use_min_counts=False)
            add_diff("B_minus_pool", "B", "pool", use_min_counts=False)
        else:  # incremental
            add_diff("AB_minus_A", "combined", "A", use_min_counts=True)
            if combine == "all":
                add_diff("AB_minus_A_only", "intersection", "A_only", use_min_counts=True)
            else:
                add_diff("B_only_minus_A", "B_only", "A", use_min_counts=True)
            add_diff("AB_minus_pool", "combined", "pool", use_min_counts=False)
            add_diff("A_minus_pool", "A", "pool", use_min_counts=False)
            add_diff("B_minus_pool", "B", "pool", use_min_counts=False)
            cells = ["intersection", "A_only", "B_only", "neither"]
            denom = min(int(by_cohort[c].member_n) for c in cells)
            valid = min(int(by_cohort[c].valid_n) for c in cells)
            vals = [by_cohort[c].mean_return for c in cells]
            inter = (
                float(vals[0] - vals[1] - vals[2] + vals[3])
                if all(pd.notna(v) for v in vals)
                else np.nan
            )
            rows.append((*key, "interaction", denom, valid, inter))

    frame = pd.DataFrame(rows, columns=_CONTRAST_COLUMNS)
    frame["date"] = pd.to_datetime(frame["date"])
    return frame


def _run_mode_matching(
    spec: dict,
    inputs: dict,
    signals: pd.DataFrame,
    observations: pd.DataFrame,
    periods: pd.DataFrame,
    warnings: list[str],
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict]:
    """Run strict PIT industry+cap matching appropriate for the selected mode."""
    matching_cfg = spec["matching"]
    as_of = pd.Timestamp(spec["as_of"])
    mode = spec["mode"]
    combine = spec["combine"]

    cap_factor = matching_cfg["cap_factor"]
    max_cap_ratio = matching_cfg["max_cap_ratio"]
    max_age_days = matching_cfg["max_age_days"]

    factors = _table(inputs, "factors", ["date", "stock_code", "factor", "value", "available_date"], as_of)
    cap_rows = factors.loc[factors["factor"].eq(cap_factor)].copy()
    cap_panel, cap_unknown = _disclosed(cap_rows, "factors", as_of)
    if cap_unknown:
        warnings.append(f"Matching excluded {cap_unknown} cap factor rows with unknown availability.")
    cap_panel["value"] = _finite(cap_panel["value"])

    ind_rows = _table(inputs, "industries", ["date", "stock_code", "industry", "available_date"], as_of)
    ind_panel, ind_unknown = _disclosed(ind_rows, "industries", as_of)
    if ind_unknown:
        warnings.append(f"Matching excluded {ind_unknown} industry rows with unknown availability.")

    if mode == "condition":
        specs = [("matched_spread", "A", "neither")]
    elif mode == "compare":
        specs = [
            ("A_vs_B_matched_spread", "A_only", "B_only"),
            ("A_matched_spread", "A", "not_A"),
            ("B_matched_spread", "B", "not_B"),
        ]
    else:  # incremental
        if combine == "all":
            specs = [
                ("incremental_matched_spread", "intersection", "A_only"),
                ("matched_spread", "combined", "neither"),
            ]
        else:
            specs = [
                ("incremental_matched_spread", "B_only", "A"),
                ("matched_spread", "combined", "neither"),
            ]

    def cohort_masks(day_signals: pd.DataFrame) -> dict[str, pd.Series]:
        a = day_signals["A"].astype("boolean")
        out = {"A": a, "not_A": ~a}
        if "B" in day_signals:
            b = day_signals["B"].astype("boolean")
            both = a.notna() & b.notna()
            out["B"] = b
            out["not_B"] = ~b
            out["intersection"] = (a & b).where(both)
            out["A_only"] = (a & ~b).where(both)
            out["B_only"] = (~a & b).where(both)
            out["neither"] = (~a & ~b).where(both)
            out["combined"] = ((a | b) if combine == "any" else (a & b)).where(both)
        else:
            out["neither"] = ~a
        return out

    schedule_keys = (
        periods[["date", "horizon", "entry_date", "return_end_date"]]
        .drop_duplicates()
        .sort_values(["horizon", "date"])
    )
    obs_by_key = {
        (date, horizon): grp.set_index("stock_code")["return"]
        for (date, horizon), grp in observations.groupby(["date", "horizon"])
    }

    match_frames = []
    diag_rows = []
    contrast_rows = []
    pairs_by_contrast: dict[str, int] = {}
    matched_rate_by_contrast: dict[str, float | None] = {}

    grouped_signals = (
        {date: grp.set_index("stock_code") for date, grp in signals.groupby("date", sort=True)}
        if not signals.empty
        else {}
    )

    candidates_by_contrast = {name: [] for name, _, _ in specs}
    for date, day_sig in grouped_signals.items():
        masks = cohort_masks(day_sig)
        snapshots = None
        for contrast_name, treated_key, control_key in specs:
            t_mask = masks[treated_key].fillna(False)
            c_mask = masks[control_key].fillna(False)
            # Disjointness is guaranteed by construction; enforce defensively.
            c_mask = c_mask & ~t_mask
            selected_codes = day_sig.index[t_mask | c_mask]
            if len(selected_codes) == 0:
                continue
            if snapshots is None:
                snapshots = (
                    _snapshot(ind_panel, date, "industry", None),
                    _snapshot(cap_panel, date, "value", max_age_days),
                )
            cand = pd.DataFrame({"role": np.where(t_mask.loc[selected_codes], "treated", "control")}, index=selected_codes)
            industry, cap = snapshots
            cand["industry"] = industry.reindex(selected_codes)
            cand["cap"] = cap.reindex(selected_codes)
            candidates_by_contrast[contrast_name].append(cand.assign(date=date).reset_index())

    for contrast_name, _, _ in specs:
        candidate_frames = candidates_by_contrast.pop(contrast_name)
        all_cands = (
            pd.concat(candidate_frames, ignore_index=True)
            if candidate_frames
            else pd.DataFrame(columns=["date", "stock_code", "role", "industry", "cap"])
        )
        matched = match_controls(
            {"as_of": spec["as_of"], "max_cap_ratio": max_cap_ratio},
            {"candidates": all_cands},
        )["tables"]
        pairs_df = matched["matches"]
        diag_df = matched["matching_candidates"]
        if not pairs_df.empty:
            match_frames.append(pairs_df.assign(contrast=contrast_name)[_MATCH_COLUMNS])

        pairs_by_contrast[contrast_name] = int(len(pairs_df))
        total_treated = int(diag_df["role"].eq("treated").sum()) if not diag_df.empty else 0
        matched_rate_by_contrast[contrast_name] = (
            float(len(pairs_df) / total_treated) if total_treated > 0 else None
        )

        if not diag_df.empty:
            for date, day_diag in diag_df.groupby("date", sort=True):
                treated_diag = day_diag.loc[day_diag["role"].eq("treated")]
                t_n = len(treated_diag)
                m_n = int(treated_diag["status"].eq("matched").sum())
                no_ctrl = int(treated_diag["status"].eq("no_available_control").sum())
                caliper = int(treated_diag["status"].eq("outside_cap_caliper").sum())
                missing_cov = int(
                    treated_diag["status"].isin(["missing_industry", "missing_cap", "missing_industry_and_cap"]).sum()
                )
                diag_rows.append((
                    contrast_name, date, t_n, m_n,
                    float(m_n / t_n) if t_n > 0 else np.nan,
                    no_ctrl, caliper, missing_cov,
                ))

        pairs_by_date = {
            date: grp for date, grp in pairs_df.groupby("date")
        } if not pairs_df.empty else {}
        empty_pairs = pd.DataFrame(columns=["treated_code", "control_code"])
        for row in schedule_keys.itertuples(index=False):
            day_pairs = pairs_by_date.get(row.date, empty_pairs)
            ret_series = obs_by_key.get((row.date, row.horizon), pd.Series(dtype=float))
            if len(day_pairs) == 0:
                contrast_rows.append((
                    row.date, row.horizon, row.entry_date, row.return_end_date,
                    contrast_name, 0, 0, np.nan,
                ))
            else:
                t_ret = ret_series.reindex(day_pairs["treated_code"]).to_numpy(dtype=float)
                c_ret = ret_series.reindex(day_pairs["control_code"]).to_numpy(dtype=float)
                spread = pd.Series(t_ret - c_ret)
                contrast_rows.append((
                    row.date, row.horizon, row.entry_date, row.return_end_date,
                    contrast_name, len(day_pairs), int(spread.count()),
                    float(spread.mean()) if spread.count() > 0 else np.nan,
                ))

    matches_table = (
        pd.concat(match_frames, ignore_index=True)
        if match_frames
        else pd.DataFrame(columns=_MATCH_COLUMNS)
    )
    diag_table = pd.DataFrame(diag_rows, columns=_MATCH_DIAG_COLUMNS)
    if not diag_table.empty:
        diag_table["date"] = pd.to_datetime(diag_table["date"])
    matched_contrasts = pd.DataFrame(contrast_rows, columns=_CONTRAST_COLUMNS)
    if not matched_contrasts.empty:
        matched_contrasts["date"] = pd.to_datetime(matched_contrasts["date"])

    matching_summary = {
        "max_cap_ratio": max_cap_ratio,
        "cap_factor": cap_factor,
        "max_age_days": max_age_days,
        "pairs_by_contrast": pairs_by_contrast,
        "matched_rate_by_contrast": matched_rate_by_contrast,
    }
    return matches_table, diag_table, matched_contrasts, matching_summary


def _enrich_observations_adverse(
    observations: pd.DataFrame,
    wide: pd.DataFrame,
) -> pd.DataFrame:
    obs = observations.copy()
    adverse = np.full(len(obs), np.nan, dtype=float)
    if not obs.empty:
        array = wide.to_numpy(dtype=float, copy=False)
        columns = wide.columns.get_indexer(obs["stock_code"])
        valid = np.flatnonzero(obs["status"].eq("valid").to_numpy() & (columns >= 0))
        windows = obs.iloc[valid].groupby(["entry_date", "return_end_date"], sort=False)
        for (entry, exit_), positions in windows.indices.items():
            start, end = wide.index.get_indexer([entry, exit_])
            if start < 0 or end < start:
                continue
            # Batch stocks sharing a window and bound the temporary matrix
            # even when a holding period spans a long price history.
            row_count = end - start + 1
            batch_size = max(1, 262_144 // row_count)
            for offset in range(0, len(positions), batch_size):
                rows = valid[positions[offset:offset + batch_size]]
                window = array[start:end + 1, columns[rows]]
                known = np.isfinite(window).all(axis=0) & (window[0] > 0)
                closes = window[:, known]
                adverse[rows[known]] = np.min(closes / closes[0] - 1.0, axis=0)
    obs["max_adverse_change"] = adverse
    return obs


def _dedup_mask_for_cohort(
    cohort_col: pd.Series,
    stock_ids: np.ndarray,
    calendar_positions: np.ndarray,
    edge_starts: np.ndarray,
    min_gap: int | None,
) -> np.ndarray:
    """Select retained events from rows sorted by stock and session."""
    active = cohort_col.to_numpy(dtype=bool, na_value=False)
    if min_gap is None:
        # An unknown flag leaves the last known state in effect. A new
        # stock or a skipped scheduled session starts a fresh state.
        rows = np.arange(len(active))
        last_known = np.maximum.accumulate(np.where(cohort_col.notna(), rows, -1))
        kept = active.copy()
        prior = last_known[:-1]
        kept[1:] &= ~((prior >= edge_starts[1:]) & active[prior])
        return kept

    kept = np.zeros(len(active), dtype=bool)
    last_stock = -1
    last_kept = 0
    for row in np.flatnonzero(active):
        stock, position = stock_ids[row], calendar_positions[row]
        if stock != last_stock or position - last_kept >= min_gap:
            kept[row] = True
            last_stock, last_kept = stock, position
    return kept


def _compute_dedup_sensitivity(
    spec: dict,
    signals: pd.DataFrame,
    observations: pd.DataFrame,
    periods: pd.DataFrame,
    contrasts: pd.DataFrame,
    calendar: pd.DataFrame,
) -> tuple[pd.DataFrame, list[dict]]:
    dedup_cfg = spec["dedup"]
    if not dedup_cfg["enabled"] or not dedup_cfg["modes"] or periods.empty:
        return pd.DataFrame(columns=_DEDUP_COLUMNS), []

    mode = spec["mode"]
    combine = spec["combine"]
    axis = pd.DatetimeIndex(calendar["date"]).sort_values()
    scheduled_dates = pd.DatetimeIndex(periods["date"].unique()).sort_values()
    signal_dates = pd.to_datetime(signals["date"])
    calendar_positions = axis.get_indexer(signal_dates)
    stock_ids = pd.factorize(signals["stock_code"])[0]
    order = np.lexsort((calendar_positions, stock_ids))
    calendar_positions, stock_ids = calendar_positions[order], stock_ids[order]
    scheduled_positions = scheduled_dates.get_indexer(signal_dates.iloc[order])
    new_edge = np.ones(len(order), dtype=bool)
    new_edge[1:] = (stock_ids[1:] != stock_ids[:-1]) | (np.diff(scheduled_positions) != 1)
    edge_starts = np.maximum.accumulate(np.where(new_edge, np.arange(len(order)), 0))

    a_series = signals["A"].astype("boolean") if "A" in signals else pd.Series(dtype="boolean")
    cohort_series: dict[str, pd.Series] = {"A": a_series}
    if mode in {"compare", "incremental"} and "B" in signals:
        b_series = signals["B"].astype("boolean")
        cohort_series["B"] = b_series
        if mode == "incremental":
            both = a_series.notna() & b_series.notna()
            cohort_series["combined"] = (
                (a_series | b_series) if combine == "any" else (a_series & b_series)
            ).where(both)

    pool_means = (
        periods.loc[periods["cohort"].eq("pool")]
        .set_index(["horizon", "date"])["mean_return"]
    )
    raw_contrast_stats = {}
    for (horizon, cname), grp in contrasts.groupby(["horizon", "contrast"]):
        valid_vals = grp["return"].dropna()
        raw_contrast_stats[(horizon, cname)] = (
            int(len(valid_vals)),
            float(valid_vals.mean()) if len(valid_vals) > 0 else None,
        )

    ordered_cohorts = {name: flags.iloc[order] for name, flags in cohort_series.items()}
    rows = []
    for dedup_mode in dedup_cfg["modes"]:
        for horizon in spec["horizons"]:
            min_gap = {
                "edge": None,
                "non_overlap": horizon,
                "cooldown": dedup_cfg["cooldown_sessions"] + 1,
            }[dedup_mode]
            h_obs = observations.loc[observations["horizon"].eq(horizon)]
            ret_map = h_obs.set_index(["date", "stock_code"])["return"] if not h_obs.empty else pd.Series(dtype=float)

            def cohort_dedup_daily(cname: str):
                flags = ordered_cohorts[cname]
                kept = _dedup_mask_for_cohort(
                    flags, stock_ids, calendar_positions, edge_starts, min_gap,
                )
                raw_n = int(flags.sum())
                ret_n = int(kept.sum())
                # Preserve original row order for the daily floating-point mean.
                sub = signals.iloc[np.sort(order[kept])][["date", "stock_code"]].copy()
                if sub.empty:
                    daily_mean = pd.Series(dtype=float)
                else:
                    sub["date"] = pd.to_datetime(sub["date"])
                    idx = pd.MultiIndex.from_frame(sub[["date", "stock_code"]])
                    sub["ret"] = ret_map.reindex(idx).to_numpy(dtype=float)
                    daily_mean = sub.groupby("date")["ret"].mean()
                return raw_n, ret_n, daily_mean

            daily_by_cohort = {}
            counts_by_cohort = {}
            needed_cohorts = ["A"] if mode == "condition" else (["A", "B"] if mode == "compare" else ["A", "combined"])
            for cname in needed_cohorts:
                raw_n, ret_n, daily_mean = cohort_dedup_daily(cname)
                counts_by_cohort[cname] = (raw_n, ret_n)
                daily_by_cohort[cname] = daily_mean

            pool_h = pool_means.loc[horizon] if horizon in pool_means.index.get_level_values(0) else pd.Series(dtype=float)

            if mode == "condition":
                contrast_defs = [("A_minus_pool", "A", "pool")]
            elif mode == "compare":
                contrast_defs = [
                    ("A_minus_B", "A", "B"),
                    ("A_minus_pool", "A", "pool"),
                    ("B_minus_pool", "B", "pool"),
                ]
            else:
                contrast_defs = [
                    ("AB_minus_A", "combined", "A"),
                    ("AB_minus_pool", "combined", "pool"),
                    ("A_minus_pool", "A", "pool"),
                ]

            for contrast_name, left_c, right_c in contrast_defs:
                left_s = daily_by_cohort[left_c]
                right_s = pool_h if right_c == "pool" else daily_by_cohort[right_c]
                aligned = pd.DataFrame({"left": left_s, "right": right_s}).dropna()
                dedup_diff = aligned["left"] - aligned["right"]
                dedup_valid_dates = int(len(dedup_diff))
                dedup_mean = float(dedup_diff.mean()) if dedup_valid_dates > 0 else None

                if right_c == "pool":
                    raw_n, ret_n = counts_by_cohort[left_c]
                elif contrast_name == "A_minus_B":
                    raw_n = counts_by_cohort["A"][0] + counts_by_cohort["B"][0]
                    ret_n = counts_by_cohort["A"][1] + counts_by_cohort["B"][1]
                else:
                    raw_n, ret_n = counts_by_cohort[left_c]

                suppressed_n = raw_n - ret_n
                retention_rate = float(ret_n / raw_n) if raw_n > 0 else None
                raw_valid_dates, raw_mean = raw_contrast_stats.get((horizon, contrast_name), (0, None))
                delta = (
                    float(dedup_mean - raw_mean)
                    if dedup_mean is not None and raw_mean is not None
                    else None
                )
                if raw_mean is None or dedup_mean is None or raw_mean == 0.0 or dedup_mean == 0.0:
                    sign_consistent = None
                else:
                    sign_consistent = bool((raw_mean > 0) == (dedup_mean > 0))

                rows.append((
                    dedup_mode, horizon, contrast_name, raw_n, ret_n, suppressed_n,
                    retention_rate, raw_valid_dates, dedup_valid_dates,
                    raw_mean, dedup_mean, delta, sign_consistent,
                ))

    frame = pd.DataFrame(rows, columns=_DEDUP_COLUMNS)
    primary = _PRIMARY_CONTRASTS[mode]
    primary_rows = frame.loc[frame["contrast"].eq(primary)]
    summary_list = [
        {
            "dedup_mode": row.dedup_mode,
            "horizon": int(row.horizon),
            "contrast": row.contrast,
            "raw_event_n": int(row.raw_event_n),
            "retained_event_n": int(row.retained_event_n),
            "retention_rate": _safe_float(row.retention_rate),
            "raw_mean_return": _safe_float(row.raw_mean_return),
            "dedup_mean_return": _safe_float(row.dedup_mean_return),
            "mean_return_delta": _safe_float(row.mean_return_delta),
            "sign_consistent": None if pd.isna(row.sign_consistent) else bool(row.sign_consistent),
        }
        for row in primary_rows.itertuples(index=False)
    ]
    return frame, summary_list


def _annual(frame: pd.DataFrame, key: str, value: str, denominator: str) -> pd.DataFrame:
    if frame.empty:
        return pd.DataFrame(columns=["year", "horizon", key, "mean_return", "signal_dates", "valid_dates", "denominator_n", "valid_n"])
    return frame.assign(year=frame["date"].dt.year).groupby(
        ["year", "horizon", key], as_index=False, sort=True,
    ).agg(
        mean_return=(value, "mean"),
        signal_dates=("date", "size"),
        valid_dates=(value, "count"),
        denominator_n=(denominator, "sum"),
        valid_n=("valid_n", "sum"),
    )


def _compute_statistics(spec: dict, contrasts: pd.DataFrame, calendar: pd.DataFrame, warnings: list[str]) -> pd.DataFrame:
    if contrasts.empty:
        return pd.DataFrame(columns=_STATISTICS_COLUMNS)
    sample = contrasts.assign(
        hypothesis=contrasts["contrast"] + "/h" + contrasts["horizon"].astype(str)
    )[["date", "return", "hypothesis", "return_end_date"]]
    stat_cfg = spec["statistics"]
    stat_spec = {
        "as_of": spec["as_of"],
        "hypotheses": sorted(sample["hypothesis"].unique()),
        "min_dates": stat_cfg["min_dates"],
        "alpha": stat_cfg["alpha"],
    }
    if stat_cfg["hac_lags"] is not None:
        stat_spec["hac_lags"] = stat_cfg["hac_lags"]
    res = date_statistics(stat_spec, {"returns": sample, "calendar": calendar})
    warnings.extend(res["warnings"])
    stats_df = res["tables"]["statistics"].copy()
    parsed = stats_df["hypothesis"].str.rsplit("/h", n=1, expand=True)
    stats_df["contrast"] = parsed[0]
    stats_df["horizon"] = parsed[1].astype(int)
    return stats_df[_STATISTICS_COLUMNS].sort_values(["horizon", "contrast"]).reset_index(drop=True)


def _compute_risk_and_headline(
    spec: dict,
    periods: pd.DataFrame,
    contrasts: pd.DataFrame,
    stats_df: pd.DataFrame,
    annual_contrasts: pd.DataFrame,
    dedup_df: pd.DataFrame,
    signals: pd.DataFrame,
    observations: pd.DataFrame,
    calendar: pd.DataFrame,
    matching_summary: dict | None,
    warnings: list[str],
) -> tuple[pd.DataFrame, list[dict], pd.DataFrame, pd.DataFrame, list[dict]]:
    mode = spec["mode"]
    primary = _PRIMARY_CONTRASTS[mode]
    matched_primary = (
        None if spec["matching"] is None
        else {"condition": "matched_spread", "compare": "A_vs_B_matched_spread", "incremental": "incremental_matched_spread"}[mode]
    )

    stats_lookup = {
        (int(row.horizon), row.contrast): row
        for row in stats_df.itertuples(index=False)
    }

    # Headline table (one row per horizon for primary_contrast)
    headline_rows = []
    headline_summary = []
    signal_dates_n = int(periods["date"].nunique()) if not periods.empty else 0

    for horizon in spec["horizons"]:
        c_rows = contrasts.loc[contrasts["horizon"].eq(horizon) & contrasts["contrast"].eq(primary)]
        vals = c_rows["return"].dropna().to_numpy(dtype=float)
        valid_dates = int(len(vals))
        mean_ret = float(np.mean(vals)) if valid_dates else None
        med_ret = float(np.median(vals)) if valid_dates else None
        date_sd = float(np.std(vals, ddof=1)) if valid_dates >= 2 else None
        win_rate = float(np.mean(vals > 0)) if valid_dates else None
        worst_ret = float(np.min(vals)) if valid_dates else None
        best_ret = float(np.max(vals)) if valid_dates else None
        st = stats_lookup.get((horizon, primary))

        m_valid_dates = None
        m_mean_ret = None
        if matched_primary is not None:
            m_rows = contrasts.loc[contrasts["horizon"].eq(horizon) & contrasts["contrast"].eq(matched_primary)]
            m_vals = m_rows["return"].dropna().to_numpy(dtype=float)
            m_valid_dates = int(len(m_vals))
            m_mean_ret = float(np.mean(m_vals)) if m_valid_dates else None

        row_dict = {
            "horizon": horizon,
            "contrast": primary,
            "signal_dates": signal_dates_n,
            "valid_dates": valid_dates,
            "mean_return": mean_ret,
            "median_return": med_ret,
            "date_sd": date_sd,
            "win_rate": win_rate,
            "worst_date_return": worst_ret,
            "best_date_return": best_ret,
            "hac_se": _safe_float(st.hac_se) if st is not None else None,
            "ci_low": _safe_float(st.ci_low) if st is not None else None,
            "ci_high": _safe_float(st.ci_high) if st is not None else None,
            "p_value": _safe_float(st.p_value) if st is not None else None,
            "holm_p_value": _safe_float(st.holm_p_value) if st is not None else None,
            "stat_status": st.status if st is not None else "insufficient_dates",
            "significant": None if st is None or pd.isna(st.significant) else bool(st.significant),
            "matched_contrast": matched_primary,
            "matched_valid_dates": m_valid_dates,
            "matched_mean_return": m_mean_ret,
        }
        headline_rows.append(row_dict)
        headline_summary.append({
            "horizon": horizon,
            "contrast": primary,
            "signal_dates": signal_dates_n,
            "valid_dates": valid_dates,
            "mean_return": mean_ret,
            "median_return": med_ret,
            "win_rate": win_rate,
            "hac_se": row_dict["hac_se"],
            "p_value": row_dict["p_value"],
            "holm_p_value": row_dict["holm_p_value"],
            "stat_status": row_dict["stat_status"],
            "matched_contrast": matched_primary,
            "matched_valid_dates": m_valid_dates,
            "matched_mean_return": m_mean_ret,
        })
    headline_df = pd.DataFrame(headline_rows, columns=_HEADLINE_COLUMNS)

    # Stability on primary contrast across horizons
    stab_lookup = {}
    if not contrasts.empty:
        prim_contrasts = contrasts.loc[contrasts["contrast"].eq(primary)].copy()
        if not prim_contrasts.empty:
            stab_input = prim_contrasts.assign(
                hypothesis=prim_contrasts["contrast"] + "/h" + prim_contrasts["horizon"].astype(str)
            )[["date", "return", "hypothesis", "return_end_date"]]
            stab_res = stability(
                {
                    "as_of": spec["as_of"],
                    "window_dates": spec["stability"]["window_dates"],
                    "min_windows": spec["stability"]["min_windows"],
                },
                {"returns": stab_input, "calendar": calendar},
            )
            for row in stab_res["summary"]["hypotheses"]:
                stab_lookup[row["hypothesis"]] = row

    # Cohort membership helpers for stock concentration & adverse path stats
    cohort_stock_events: dict[str, pd.DataFrame] = {}
    if not signals.empty:
        a = signals["A"].astype("boolean")
        cohort_stock_events["A"] = signals.loc[a.fillna(False), ["date", "stock_code"]]
        if "B" in signals:
            b = signals["B"].astype("boolean")
            cohort_stock_events["B"] = signals.loc[b.fillna(False), ["date", "stock_code"]]
            both = a.notna() & b.notna()
            comb = ((a | b) if spec["combine"] == "any" else (a & b)).where(both)
            cohort_stock_events["combined"] = signals.loc[comb.fillna(False), ["date", "stock_code"]]

    main_cohorts = ["A"] if mode == "condition" else (["A", "B"] if mode == "compare" else ["A", "combined"])
    primary_cohort = "A" if mode == "condition" else ("combined" if mode == "incremental" else "A")

    risk_rows = []
    flags: list[dict] = []

    def add_flag(flag_id: str, severity: str, horizon, message: str, metric: str | None = None, value=None):
        flags.append({
            "flag_id": flag_id,
            "severity": severity,
            "horizon": horizon,
            "message": message,
            "metric": metric,
            "value": value,
        })

    for horizon in spec["horizons"]:
        h_obs = observations.loc[observations["horizon"].eq(horizon)] if not observations.empty else pd.DataFrame()
        obs_adv = h_obs.set_index(["date", "stock_code"])["max_adverse_change"] if not h_obs.empty else pd.Series(dtype=float)

        # Primary contrast row + main cohort rows in risk_summary
        targets = [(primary, True)] + [(c, False) for c in main_cohorts]
        for target_name, is_contrast in targets:
            if is_contrast:
                sub = contrasts.loc[contrasts["horizon"].eq(horizon) & contrasts["contrast"].eq(target_name)]
                vals = sub["return"].dropna().to_numpy(dtype=float)
                if mode == "compare":
                    p_a = periods.loc[periods["horizon"].eq(horizon) & periods["cohort"].eq("A")].set_index("date")
                    p_b = periods.loc[periods["horizon"].eq(horizon) & periods["cohort"].eq("B")].set_index("date")
                    p_comb = periods.loc[periods["horizon"].eq(horizon) & periods["cohort"].eq("combined")].set_index("date")
                    min_m = np.minimum(p_a["member_n"], p_b["member_n"]) if not p_a.empty else pd.Series(dtype=int)
                    p_ref = p_comb.assign(
                        member_n=min_m,
                        rate_denom_n=p_a["member_n"] + p_b["member_n"],
                        immature_n=p_a["immature_n"] + p_b["immature_n"],
                        missing_entry_n=p_a["missing_entry_n"] + p_b["missing_entry_n"],
                        missing_exit_n=p_a["missing_exit_n"] + p_b["missing_exit_n"],
                        missing_path_n=p_a["missing_path_n"] + p_b["missing_path_n"],
                    ).reset_index() if not p_comb.empty else p_comb.reset_index()
                    ev_df = pd.concat(
                        [cohort_stock_events.get("A", pd.DataFrame(columns=["date", "stock_code"])),
                         cohort_stock_events.get("B", pd.DataFrame(columns=["date", "stock_code"]))],
                        ignore_index=True,
                    )
                else:
                    p_ref = periods.loc[periods["horizon"].eq(horizon) & periods["cohort"].eq(primary_cohort)]
                    ev_df = cohort_stock_events.get(primary_cohort, pd.DataFrame(columns=["date", "stock_code"]))
                yr_df = annual_contrasts.loc[
                    annual_contrasts["horizon"].eq(horizon) & annual_contrasts["contrast"].eq(target_name)
                ]
                stab = stab_lookup.get(f"{target_name}/h{horizon}")
            else:
                p_ref = periods.loc[periods["horizon"].eq(horizon) & periods["cohort"].eq(target_name)]
                vals = p_ref["mean_return"].dropna().to_numpy(dtype=float)
                ev_df = cohort_stock_events.get(target_name, pd.DataFrame(columns=["date", "stock_code"]))
                yr_df = pd.DataFrame()
                stab = None

            valid_dates = int(len(vals))
            zero_member_dates = int(p_ref["member_n"].eq(0).sum()) if not p_ref.empty else 0
            avg_member_n = float(p_ref["member_n"].mean()) if not p_ref.empty else None
            min_member_n = int(p_ref["member_n"].min()) if not p_ref.empty else None

            total_eligible = int(p_ref["eligible_n"].sum()) if not p_ref.empty else 0
            total_cond_missing = int(p_ref["condition_missing_n"].sum()) if not p_ref.empty else 0
            total_members = (
                int(p_ref["rate_denom_n"].sum())
                if "rate_denom_n" in p_ref and not p_ref.empty
                else (int(p_ref["member_n"].sum()) if not p_ref.empty else 0)
            )
            total_immature = int(p_ref["immature_n"].sum()) if not p_ref.empty else 0
            total_missing_price = (
                int((p_ref["missing_entry_n"] + p_ref["missing_exit_n"] + p_ref["missing_path_n"]).sum())
                if not p_ref.empty else 0
            )
            cond_missing_rate = float(total_cond_missing / total_eligible) if total_eligible > 0 else None
            immature_rate = float(total_immature / total_members) if total_members > 0 else None
            missing_price_rate = float(total_missing_price / total_members) if total_members > 0 else None

            unique_stocks = int(ev_df["stock_code"].nunique()) if not ev_df.empty else 0
            top1_share = (
                float(ev_df["stock_code"].value_counts().iloc[0] / len(ev_df))
                if len(ev_df) > 0 else None
            )

            mean_adv = None
            worst_adv = None
            if not ev_df.empty and not obs_adv.empty:
                idx = pd.MultiIndex.from_frame(ev_df.assign(date=pd.to_datetime(ev_df["date"]))[["date", "stock_code"]])
                adv_vals = obs_adv.reindex(idx).dropna().to_numpy(dtype=float)
                if len(adv_vals) > 0:
                    mean_adv = float(np.mean(adv_vals))
                    worst_adv = float(np.min(adv_vals))

            yr_vals = yr_df["mean_return"].dropna().to_numpy(dtype=float) if not yr_df.empty else np.array([], dtype=float)
            risk_rows.append({
                "horizon": horizon,
                "target": target_name,
                "valid_dates": valid_dates,
                "zero_member_dates": zero_member_dates,
                "avg_member_n": avg_member_n,
                "min_member_n": min_member_n,
                "unique_stocks": unique_stocks,
                "top1_stock_event_share": top1_share,
                "condition_missing_rate": cond_missing_rate,
                "immature_rate": immature_rate,
                "missing_price_rate": missing_price_rate,
                "mean_return": float(np.mean(vals)) if valid_dates else None,
                "median_return": float(np.median(vals)) if valid_dates else None,
                "date_sd": float(np.std(vals, ddof=1)) if valid_dates >= 2 else None,
                "win_rate": float(np.mean(vals > 0)) if valid_dates else None,
                "worst_date_return": float(np.min(vals)) if valid_dates else None,
                "best_date_return": float(np.max(vals)) if valid_dates else None,
                "p05_date_return": float(np.percentile(vals, 5)) if valid_dates >= 5 else None,
                "mean_max_adverse_change": mean_adv,
                "worst_max_adverse_change": worst_adv,
                "complete_windows": stab["complete_windows"] if stab is not None else None,
                "positive_window_share": stab["positive_window_share"] if stab is not None else None,
                "worst_window_mean": stab["worst_window_mean"] if stab is not None else None,
                "leave_one_window_out_low": stab["leave_one_window_out_low"] if stab is not None else None,
                "leave_one_window_out_high": stab["leave_one_window_out_high"] if stab is not None else None,
                "years": int(len(yr_vals)) if is_contrast else None,
                "positive_year_share": float(np.mean(yr_vals > 0)) if len(yr_vals) > 0 else None,
                "worst_year_return": float(np.min(yr_vals)) if len(yr_vals) > 0 else None,
            })

            if is_contrast:
                if valid_dates < spec["statistics"]["min_dates"]:
                    add_flag(
                        "small_sample_dates", "high", horizon,
                        f"持有期 {horizon} 有效日期仅 {valid_dates} 期（低于统计推断门槛 {spec['statistics']['min_dates']} 期），无法支持显著性推断。",
                        "valid_dates", valid_dates,
                    )
                if valid_dates > 0 and float(np.mean(vals)) <= 0:
                    add_flag(
                        "negative_primary_effect", "info", horizon,
                        f"持有期 {horizon} 主对照 {primary} 日期均值为 {float(np.mean(vals)):.6f}（非正收益，如实保留负结果）。",
                        "mean_return", float(np.mean(vals)),
                    )
                if zero_member_dates > 0 or (avg_member_n is not None and avg_member_n < 5):
                    add_flag(
                        "low_cross_section", "medium", horizon,
                        f"持有期 {horizon} 目标组平均样本 {avg_member_n:.2f} 只，空入选日 {zero_member_dates} 期，截面代表性有限。"
                        if avg_member_n is not None else f"持有期 {horizon} 缺少截面成员。",
                        "avg_member_n", avg_member_n,
                    )
                if cond_missing_rate is not None and cond_missing_rate > 0.20:
                    add_flag(
                        "high_condition_missing", "high", horizon,
                        f"持有期 {horizon} 条件缺失率达 {cond_missing_rate:.1%}，需核查点时因子披露与价格覆盖。",
                        "condition_missing_rate", cond_missing_rate,
                    )
                if total_immature > 0:
                    add_flag(
                        "immature_outcomes", "medium", horizon,
                        f"持有期 {horizon} 有 {total_immature} 条未成熟观察，已留空不以 0 代填。",
                        "immature_rows", total_immature,
                    )
                if total_missing_price > 0:
                    add_flag(
                        "missing_price_outcomes", "medium", horizon,
                        f"持有期 {horizon} 有 {total_missing_price} 条缺价/路径残缺观察，已排除不以 0 代填。",
                        "missing_price_rows", total_missing_price,
                    )
                if top1_share is not None and len(ev_df) >= 4 and top1_share > 0.25:
                    add_flag(
                        "high_stock_concentration", "medium", horizon,
                        f"持有期 {horizon} 单只股票占事件比重 {top1_share:.1%}，存在个股集中风险。",
                        "top1_stock_event_share", top1_share,
                    )

        # Dedup sensitivity flip check per horizon
        if not dedup_df.empty:
            h_dedup = dedup_df.loc[dedup_df["horizon"].eq(horizon) & dedup_df["contrast"].eq(primary)]
            flipped = h_dedup.loc[h_dedup["sign_consistent"].eq(False)]
            if not flipped.empty:
                modes_str = ", ".join(flipped["dedup_mode"].tolist())
                add_flag(
                    "dedup_sensitivity_flip", "high", horizon,
                    f"持有期 {horizon} 在事件去重（{modes_str}）后主对照方向翻转，原结果对重复触发高度敏感。",
                    "flipped_modes", len(flipped),
                )

    if any("unknown availability" in w for w in warnings):
        add_flag(
            "unknown_availability_excluded", "medium", None,
            "存在缺少 available_date 披露时间的记录，已按严格时点口径排除，未用观察日替代。",
            None, None,
        )

    if matching_summary is None:
        add_flag(
            "unmatched_observational_only", "info", None,
            "本次未启用行业与市值匹配，结果为原始同期股票池对照，未剔除行业与规模暴露差异。",
            None, None,
        )
    else:
        for cname, rate in matching_summary["matched_rate_by_contrast"].items():
            if rate is not None and rate < 0.5:
                add_flag(
                    "low_matching_coverage", "medium", None,
                    f"行业市值匹配 {cname} 的成功配对率仅 {rate:.1%}，匹配后样本覆盖偏低。",
                    "matched_rate", rate,
                )

    add_flag(
        "observational_study_limit", "info", None,
        "本结果为单轮历史观察验证，不构成交易推荐、策略优化或实盘回测结论。",
        None, None,
    )

    risk_summary_df = pd.DataFrame(risk_rows, columns=_RISK_SUMMARY_COLUMNS)
    risk_flags_df = pd.DataFrame(flags, columns=_RISK_FLAG_COLUMNS)
    return headline_df, headline_summary, risk_summary_df, risk_flags_df, flags


def run_idea(spec: dict, inputs: dict) -> dict:
    """Run single-round investment idea validation in condition, compare, or incremental mode."""
    normalized = validate_idea_spec(spec)
    calendar, _ = _check_strict_pit_inputs(normalized, inputs)

    hyp_spec = {
        "as_of": normalized["as_of"],
        "start": normalized["start"],
        "end": normalized["end"],
        "frequency": normalized["frequency"],
        "horizons": normalized["horizons"],
        "conditions": normalized["conditions"],
        "combine": normalized["combine"] if normalized["mode"] == "incremental" else "all",
    }
    if normalized["return_clip"] is not None:
        hyp_spec["return_clip"] = normalized["return_clip"]
    if normalized["calendar_through"] is not None:
        hyp_spec["calendar_through"] = normalized["calendar_through"]

    hyp_result, prices = _run_hypothesis(hyp_spec, inputs, calendar=calendar)
    warnings = list(hyp_result["warnings"])
    periods = hyp_result["tables"]["periods"]
    signals = hyp_result["tables"]["signals"]
    observations = _enrich_observations_adverse(hyp_result["tables"]["observations"], prices)
    del prices

    contrasts = _build_mode_contrasts(normalized["mode"], normalized["combine"], periods)

    matches_table = None
    match_diag_table = None
    matching_summary = None
    if normalized["matching"] is not None:
        matches_table, match_diag_table, matched_contrasts, matching_summary = _run_mode_matching(
            normalized, inputs, signals, observations, periods, warnings,
        )
        if not matched_contrasts.empty:
            contrasts = pd.concat([contrasts, matched_contrasts], ignore_index=True)

    annual = _annual(periods, "cohort", "mean_return", "member_n")
    annual_contrasts = _annual(contrasts, "contrast", "return", "denominator_n")
    stats_df = _compute_statistics(normalized, contrasts, calendar, warnings)
    dedup_df, dedup_summary = _compute_dedup_sensitivity(
        normalized, signals, observations, periods, contrasts, calendar,
    )
    headline_df, headline_summary, risk_summary_df, risk_flags_df, risk_flags = _compute_risk_and_headline(
        normalized, periods, contrasts, stats_df, annual_contrasts, dedup_df,
        signals, observations, calendar, matching_summary, warnings,
    )

    pool = periods.loc[periods["cohort"].eq("pool")] if not periods.empty else pd.DataFrame()
    cond_cov_cohort = "A" if normalized["mode"] == "condition" else "combined"
    cohort_ref = periods.loc[periods["cohort"].eq(cond_cov_cohort)] if not periods.empty else pd.DataFrame()
    coverage = []
    for horizon in normalized["horizons"]:
        p_days = pool.loc[pool["horizon"].eq(horizon)] if not pool.empty else pd.DataFrame()
        c_days = cohort_ref.loc[cohort_ref["horizon"].eq(horizon)] if not cohort_ref.empty else pd.DataFrame()
        coverage.append({
            "horizon": horizon,
            "dates_with_returns": int(p_days["valid_n"].gt(0).sum()) if not p_days.empty else 0,
            "eligible_rows": int(p_days["eligible_n"].sum()) if not p_days.empty else 0,
            "valid_rows": int(p_days["valid_n"].sum()) if not p_days.empty else 0,
            "immature_rows": int(p_days["immature_n"].sum()) if not p_days.empty else 0,
            "missing_price_rows": int(
                (p_days["missing_entry_n"] + p_days["missing_exit_n"] + p_days["missing_path_n"]).sum()
            ) if not p_days.empty else 0,
            "condition_missing_rows": int(c_days["condition_missing_n"].sum()) if not c_days.empty else 0,
        })

    signal_dates_n = int(hyp_result["summary"]["signal_dates"])
    total_eligible = sum(item["eligible_rows"] for item in coverage)
    status = "no_result" if signal_dates_n == 0 or total_eligible == 0 else "ok"
    if status == "no_result" and "No completed signal dates in study interval." not in warnings:
        warnings.append("研究区间内无有效信号日或历史股票池无在市成员，返回 no_result。")

    tables = {
        "headline": headline_df,
        "periods": periods,
        "contrasts": contrasts,
        "statistics": stats_df,
        "annual": annual,
        "annual_contrasts": annual_contrasts,
        "dedup_sensitivity": dedup_df,
        "risk_summary": risk_summary_df,
        "risk_flags": risk_flags_df,
        "signals": signals,
        "observations": observations,
    }
    if matches_table is not None:
        tables["matches"] = matches_table
        tables["matching_diagnostics"] = match_diag_table

    summary = {
        "schema_version": "idea-v1",
        "status": status,
        "mode": normalized["mode"],
        "mode_label": _MODE_LABELS[normalized["mode"]],
        "idea_id": normalized["idea_id"],
        "title": normalized["title"],
        "primary_contrast": _PRIMARY_CONTRASTS[normalized["mode"]],
        "as_of": normalized["as_of"],
        "start": normalized["start"],
        "end": normalized["end"],
        "frequency": normalized["frequency"],
        "horizons": normalized["horizons"],
        "combine": normalized["combine"],
        "conditions": normalized["conditions"],
        "matching": normalized["matching"],
        "dedup": normalized["dedup"],
        "return_clip": normalized["return_clip"],
        "alignment": {
            "same_pool": True,
            "same_dates": True,
            "same_horizons": True,
            "signal_dates": signal_dates_n,
            "horizons": normalized["horizons"],
            "execution": "next_close_to_close",
        },
        "guardrails": {
            "single_round": True,
            "auto_expand": False,
            "auto_sweep_thresholds": False,
            "auto_switch_universe_or_factor": False,
            "training_or_optimization": False,
            "backtest_or_recommendation": False,
            "strict_pit_no_degrade": True,
        },
        "headline": headline_summary,
        "coverage": coverage,
        "matching_summary": matching_summary,
        "dedup_summary": dedup_summary,
        "risk_flags": risk_flags,
    }
    return {"summary": summary, "tables": tables, "warnings": warnings}


def _run_specific_mode(expected_mode: str, spec: dict, inputs: dict) -> dict:
    if not isinstance(spec, dict):
        return run_idea(spec, inputs)
    normalized = validate_idea_spec(spec, cli_mode=expected_mode)
    return run_idea(normalized, inputs)


def run_condition_idea(spec: dict, inputs: dict) -> dict:
    """Run single-condition validation (A vs contemporaneous pool)."""
    return _run_specific_mode("condition", spec, inputs)


def run_compare_idea(spec: dict, inputs: dict) -> dict:
    """Run A vs B comparison study on the same pool, dates, and horizons."""
    return _run_specific_mode("compare", spec, inputs)


def run_incremental_idea(spec: dict, inputs: dict) -> dict:
    """Run A vs A+B incremental study on the same pool, dates, and horizons."""
    return _run_specific_mode("incremental", spec, inputs)
