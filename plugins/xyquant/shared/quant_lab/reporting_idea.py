"""Five-section reader report and Excel appendix for 0.5.0-rc.12 idea verification."""

from __future__ import annotations

import html
import json
import math
import tempfile
from pathlib import Path

import pandas as pd


IDEA_MODES = ("condition", "compare", "incremental")

_MODE_META = {
    "condition": {
        "mode_label": "条件验证",
        "default_primary_contrast": "A_minus_pool",
        "direction_label": "条件 A − 同期股票池 (A_minus_pool)",
        "direction_short": "A − pool",
        "left_cohort": "A",
        "right_cohort": "pool",
        "left_label": "条件 A",
        "right_label": "同期股票池",
        "question": "满足条件 A 的股票相对同期股票池，在同池、同日期、同期限口径下是否存在收益差异？",
        "cohort_order": ("pool", "A", "neither"),
    },
    "compare": {
        "mode_label": "对比研究",
        "default_primary_contrast": "A_minus_B",
        "direction_label": "条件 A − 条件 B (A_minus_B)",
        "direction_short": "A − B",
        "left_cohort": "A",
        "right_cohort": "B",
        "left_label": "条件 A",
        "right_label": "条件 B",
        "question": "同池、同日期、同期限口径下，条件 A 与条件 B 哪个表现更优（对比方向：A − B）？",
        "cohort_order": ("pool", "A", "B", "intersection", "A_only", "B_only", "neither"),
    },
    "incremental": {
        "mode_label": "增量研究",
        "default_primary_contrast": "AB_minus_A",
        "direction_label": "叠加条件 A+B − 基础条件 A (AB_minus_A)",
        "direction_short": "A+B − A",
        "left_cohort": "combined",
        "right_cohort": "A",
        "left_label": "叠加条件 A+B",
        "right_label": "基础条件 A",
        "question": "在基础条件 A 上叠加条件 B（A+B）相对单独条件 A，在同池、同日期、同期限口径下是否带来正向增量（对比方向：A+B − A）？",
        "cohort_order": ("pool", "A", "B", "combined", "intersection", "A_only", "B_only", "neither"),
    },
}

_CONTRAST_LABELS = {
    "A_minus_pool": "条件 A − 同期股票池",
    "B_minus_pool": "条件 B − 同期股票池",
    "neither_minus_pool": "不满足组 − 同期股票池",
    "A_minus_B": "条件 A − 条件 B",
    "AB_minus_A": "叠加条件 A+B − 基础条件 A",
    "AB_minus_A_only": "叠加条件 A+B − 仅满足 A",
    "B_only_minus_A": "仅满足 B − 基础条件 A",
    "AB_minus_pool": "叠加条件 A+B − 同期股票池",
    "interaction": "交互项 (A∩B − A_only − B_only + neither)",
    "matched_spread": "行业市值匹配对照差",
    "A_vs_B_matched_spread": "A 对 B 行业市值匹配差",
    "A_matched_spread": "条件 A 行业市值匹配差",
    "B_matched_spread": "条件 B 行业市值匹配差",
    "incremental_matched_spread": "增量 A+B 对仅 A 行业市值匹配差",
}

_STAT_STATUS_LABELS = {
    "ok": "可检验",
    "insufficient_dates": "样本日数不足",
    "unknown_overlap": "重叠期限未知",
    "degenerate_variance": "收益方差退化",
}

_OP_LABELS = {
    "gt": ">",
    "ge": ">=",
    "lt": "<",
    "le": "<=",
    "eq": "=",
    "ne": "!=",
    "between": "介于",
}

_TRANSFORM_LABELS = {
    "value": "原始值",
    "rank": "截面分位",
    "change": "区间变化",
    "change_rank": "变化截面分位",
    "rank_change": "分位变化",
}

_TECHNICAL_LABELS = {
    "momentum": "区间动量",
    "close_to_sma": "收盘偏离均线",
    "pullback": "峰值回调",
}

_PLACEMENT_LABELS = {
    "main_core": "正文-核心结果",
    "main_stability": "正文-稳定性",
    "main_risk": "正文-风险与限制",
    "appendix_technical": "附录-技术检验",
    "appendix_process": "附录-过程明细",
}

_TABLE_PLACEMENT = {
    "headline": "main_core",
    "annual_contrasts": "main_stability",
    "annual": "main_stability",
    "dedup_sensitivity": "main_stability",
    "risk_summary": "main_risk",
    "risk_flags": "main_risk",
    "statistics": "appendix_technical",
    "matching_diagnostics": "appendix_technical",
    "periods": "appendix_process",
    "contrasts": "appendix_process",
    "signals": "appendix_process",
    "observations": "appendix_process",
    "matches": "appendix_process",
}

_IDEA_LIMITATIONS = (
    "空白、null 或 — 表示缺失值或无法估计，绝不用 0 代填。未成熟收益按原状态保留缺失。",
    "有效可得时间严格以 available_date 为准；历史观察日期不能证明披露时间，缺失披露日的记录计入条件缺失而不降级替代。",
    "负结果、样本不足与未通过统计检验的期限均如实披露；历史观察差异不构成未来收益承诺或投资建议。",
    "本报告对应单轮预设条件的同池、同日期、同期限观察研究，未执行自动扩题、多阈值扫描、参数寻优或交易回测。",
    "完整统计检验参数（HAC 标准误、置信区间、p 值、Holm 校正 p 值、滞后阶数）与逐期过程明细见 Excel 附录及对应 CSV。",
)


def is_idea_result(result):
    """Return True if result matches the 0.5.0-rc.12 idea-v1 contract."""
    if not isinstance(result, dict):
        return False
    summary = result.get("summary")
    if not isinstance(summary, dict):
        return False
    if summary.get("schema_version") == "idea-v1":
        return True
    return summary.get("command") == "idea" and summary.get("mode") in IDEA_MODES


def _finite_float(value):
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, bool):
        return None
    if hasattr(value, "item"):
        try:
            value = value.item()
        except Exception:
            return None
    if isinstance(value, (int, float)):
        val = float(value)
        return val if math.isfinite(val) else None
    return None


def _opt_int(value):
    if value is None or value is pd.NA or value is pd.NaT or isinstance(value, bool):
        return None
    if hasattr(value, "item"):
        try:
            value = value.item()
        except Exception:
            return None
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    return None


def _opt_bool(value):
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if hasattr(value, "item"):
        try:
            value = value.item()
        except Exception:
            return None
    if isinstance(value, bool):
        return value
    return None


def _opt_str(value):
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    text = str(value).strip()
    return text if text else None


def _iso_day(value):
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, pd.Timestamp):
        return value.strftime("%Y-%m-%d")
    if hasattr(value, "isoformat"):
        return str(value.isoformat())[:10]
    text = str(value).strip()
    return text[:10] if len(text) >= 10 else (text or None)


def _mean_finite(values):
    nums = [v for v in (_finite_float(x) for x in values) if v is not None]
    if not nums:
        return None
    return sum(nums) / len(nums)


def _ratio(numerator, denominator):
    num = _finite_float(numerator)
    den = _finite_float(denominator)
    if num is None or den is None or den <= 0:
        return None
    return num / den


def _pct_text(value):
    num = _finite_float(value)
    if num is None:
        return "—"
    if abs(num) < 1e-12:
        return "0.00%"
    return f"{num * 100:+.2f}%"


def _rate_text(value):
    num = _finite_float(value)
    if num is None:
        return "—"
    return f"{num * 100:.2f}%"


def _num_text(value, digits=4):
    num = _finite_float(value)
    if num is None:
        return "—"
    return f"{num:.{digits}f}"


def _int_text(value):
    num = _opt_int(value)
    return "—" if num is None else str(num)


def _table_frame(raw_tables, name):
    frame = raw_tables.get(name)
    if isinstance(frame, pd.DataFrame):
        return frame
    return None


def _mode_info(summary):
    mode = summary.get("mode")
    if mode not in _MODE_META:
        mode = "condition"
    base = dict(_MODE_META[mode])
    combine = summary.get("combine")
    if mode == "incremental" and combine == "any":
        base["direction_label"] = "组合条件 A或B − 基础条件 A (AB_minus_A)"
        base["direction_short"] = "(A或B) − A"
        base["left_label"] = "组合条件 A或B"
        base["question"] = (
            "在基础条件 A 上放宽叠加条件 B（A 或 B）相对单独条件 A，"
            "在同池、同日期、同期限口径下是否带来正向增量（对比方向：(A或B) − A）？"
        )
    primary = _opt_str(summary.get("primary_contrast")) or base["default_primary_contrast"]
    base["mode"] = mode
    base["primary_contrast"] = primary
    if _opt_str(summary.get("mode_label")):
        base["mode_label"] = str(summary["mode_label"])
    title = _opt_str(summary.get("title"))
    if title:
        base["question"] = f"针对「{title}」：{base['question']}"
    return base


def _contrast_label(contrast, combine=None):
    if contrast == "AB_minus_A" and combine == "any":
        return "组合条件 A或B − 基础条件 A"
    if contrast == "AB_minus_pool" and combine == "any":
        return "组合条件 A或B − 同期股票池"
    return _CONTRAST_LABELS.get(contrast, str(contrast))


def _stage_label(cohort, combine=None):
    if cohort == "combined" and combine == "any":
        return "组合条件 A或B (combined)"
    labels = {
        "pool": "同期股票池 (pool)",
        "A": "条件 A",
        "B": "条件 B",
        "combined": "叠加条件 A+B (combined)",
        "intersection": "A∩B 交集 (intersection)",
        "A_only": "仅满足 A (A_only)",
        "B_only": "仅满足 B (B_only)",
        "neither": "对照组/均不满足 (neither)",
    }
    return labels.get(cohort, str(cohort))


def _collect_horizons(summary, raw_tables):
    horizons = []
    raw_h = summary.get("horizons")
    if isinstance(raw_h, (list, tuple)):
        for item in raw_h:
            val = _opt_int(item)
            if val is not None:
                horizons.append(val)
    for item in summary.get("headline") or []:
        if isinstance(item, dict):
            val = _opt_int(item.get("horizon"))
            if val is not None:
                horizons.append(val)
    for name in ("headline", "periods", "contrasts", "risk_summary"):
        frame = _table_frame(raw_tables, name)
        if frame is not None and "horizon" in frame.columns:
            for item in frame["horizon"].dropna().unique():
                val = _opt_int(item)
                if val is not None:
                    horizons.append(val)
    return sorted(set(horizons))


def _describe_condition(name, cfg):
    if not isinstance(cfg, dict):
        return {
            "name": name,
            "source_type": None,
            "indicator": None,
            "transform": None,
            "lookback": None,
            "rank_direction": None,
            "op": None,
            "threshold": None,
            "max_age_days": None,
            "description": None,
        }
    is_tech = "technical" in cfg and cfg.get("technical") is not None
    source_type = "技术指标" if is_tech else ("因子" if cfg.get("factor") is not None else None)
    indicator = _opt_str(cfg.get("technical") if is_tech else cfg.get("factor"))
    transform = _opt_str(cfg.get("transform")) or "value"
    lookback = _opt_int(cfg.get("lookback"))
    rank_direction = _opt_str(cfg.get("rank_direction"))
    op = _opt_str(cfg.get("op"))
    threshold = cfg.get("threshold")
    max_age_days = _opt_int(cfg.get("max_age_days"))

    parts = []
    if indicator:
        ind_label = _TECHNICAL_LABELS.get(indicator, indicator) if is_tech else indicator
        parts.append(ind_label)
    if transform and transform != "value":
        t_label = _TRANSFORM_LABELS.get(transform, transform)
        if rank_direction:
            dir_label = "高值靠前" if rank_direction == "high" else "低值靠前"
            parts.append(f"{t_label}({dir_label})")
        else:
            parts.append(t_label)
    if lookback is not None:
        parts.append(f"回看{lookback}交易日")
    if op is not None and threshold is not None:
        op_label = _OP_LABELS.get(op, op)
        if op == "between" and isinstance(threshold, (list, tuple)) and len(threshold) == 2:
            parts.append(f"{op_label} [{threshold[0]}, {threshold[1]}]")
        else:
            parts.append(f"{op_label} {threshold}")
    if max_age_days is not None:
        parts.append(f"最大数据滞后{max_age_days}天")
    return {
        "name": name,
        "source_type": source_type,
        "indicator": indicator,
        "transform": transform,
        "lookback": lookback,
        "rank_direction": rank_direction,
        "op": op,
        "threshold": threshold,
        "max_age_days": max_age_days,
        "description": "；".join(parts) if parts else None,
    }


def _headline_lookup(summary, raw_tables, primary_contrast):
    by_horizon = {}
    frame = _table_frame(raw_tables, "headline")
    if frame is not None and not frame.empty and "horizon" in frame.columns:
        for record in frame.to_dict("records"):
            h = _opt_int(record.get("horizon"))
            if h is None:
                continue
            contrast = _opt_str(record.get("contrast"))
            if h not in by_horizon or contrast == primary_contrast:
                by_horizon[h] = record
    for item in summary.get("headline") or []:
        if not isinstance(item, dict):
            continue
        h = _opt_int(item.get("horizon"))
        if h is None:
            continue
        if h not in by_horizon:
            by_horizon[h] = item
        else:
            # Fill only missing fields from summary headline without overwriting table values.
            merged = dict(by_horizon[h])
            for key, val in item.items():
                if key not in merged or merged[key] is None or (
                    isinstance(merged[key], float) and not math.isfinite(merged[key])
                ):
                    merged[key] = val
            by_horizon[h] = merged
    return by_horizon


def _coverage_lookup(summary):
    by_horizon = {}
    for item in summary.get("coverage") or []:
        if isinstance(item, dict):
            h = _opt_int(item.get("horizon"))
            if h is not None:
                by_horizon[h] = item
    return by_horizon


def _risk_summary_lookup(raw_tables):
    frame = _table_frame(raw_tables, "risk_summary")
    rows = []
    if frame is not None and not frame.empty and "horizon" in frame.columns:
        for record in frame.to_dict("records"):
            h = _opt_int(record.get("horizon"))
            if h is not None:
                rows.append((h, _opt_str(record.get("target")), record))
    return rows


def _pick_risk_row(risk_rows, horizon, preferred_targets):
    for target in preferred_targets:
        for h, row_target, record in risk_rows:
            if h == horizon and row_target == target:
                return record
    for h, _, record in risk_rows:
        if h == horizon:
            return record
    return {}


def _build_narrowing_rows(periods, mode_info, horizons, combine):
    if periods is None or periods.empty or "horizon" not in periods.columns or "cohort" not in periods.columns:
        return []
    rows = []
    for h in horizons:
        sub = periods.loc[periods["horizon"].map(_opt_int) == h]
        if sub.empty:
            continue
        present = list(dict.fromkeys(_opt_str(c) for c in sub["cohort"] if _opt_str(c)))
        ordered = [c for c in mode_info["cohort_order"] if c in present]
        ordered.extend(c for c in present if c not in ordered)

        cohort_stats = {}
        for cohort in ordered:
            csub = sub.loc[sub["cohort"] == cohort]
            signal_dates = int(len(csub))
            mean_col = csub["mean_return"] if "mean_return" in csub.columns else pd.Series(dtype=float)
            valid_means = [v for v in (_finite_float(x) for x in mean_col) if v is not None]
            valid_dates = len(valid_means)
            member_series = csub["member_n"] if "member_n" in csub.columns else pd.Series(dtype=float)
            member_vals = [v for v in (_opt_int(x) for x in member_series) if v is not None]
            zero_member_dates = sum(1 for v in member_vals if v == 0) if member_vals else None
            avg_member_n = (sum(member_vals) / len(member_vals)) if member_vals else None
            min_member_n = min(member_vals) if member_vals else None

            def _col_sum(col_name):
                if col_name not in csub.columns:
                    return None
                vals = [v for v in (_opt_int(x) for x in csub[col_name]) if v is not None]
                return sum(vals) if vals else None

            eligible_n = _col_sum("eligible_n")
            condition_missing_n = _col_sum("condition_missing_n")
            member_n = _col_sum("member_n")
            valid_n = _col_sum("valid_n")
            immature_n = _col_sum("immature_n")
            miss_parts = [_col_sum(c) for c in ("missing_entry_n", "missing_exit_n", "missing_path_n")]
            missing_price_n = sum(v for v in miss_parts if v is not None) if any(v is not None for v in miss_parts) else None

            cohort_stats[cohort] = {
                "horizon": h,
                "cohort": cohort,
                "stage_label": _stage_label(cohort, combine),
                "signal_dates": signal_dates,
                "valid_dates": valid_dates,
                "zero_member_dates": zero_member_dates,
                "eligible_n": eligible_n,
                "condition_missing_n": condition_missing_n,
                "member_n": member_n,
                "valid_n": valid_n,
                "immature_n": immature_n,
                "missing_price_n": missing_price_n,
                "avg_member_n": avg_member_n,
                "min_member_n": min_member_n,
                "cohort_mean_return": (sum(valid_means) / len(valid_means)) if valid_means else None,
            }

        pool_eligible = (cohort_stats.get("pool") or {}).get("eligible_n")
        a_member = (cohort_stats.get("A") or {}).get("member_n")

        for cohort in ordered:
            stat = cohort_stats[cohort]
            denom_eligible = stat["eligible_n"] if stat["eligible_n"] is not None else pool_eligible
            pool_pass_rate = _ratio(stat["member_n"], denom_eligible)
            if cohort == "pool":
                base_retention = 1.0 if denom_eligible and denom_eligible > 0 else None
                narrowing_drop = 0.0 if base_retention == 1.0 else None
            elif mode_info["mode"] == "incremental" and cohort in {"combined", "intersection", "A_only"}:
                base_retention = _ratio(stat["member_n"], a_member)
                narrowing_drop = (
                    (1.0 - base_retention)
                    if (base_retention is not None and not (cohort == "combined" and combine == "any"))
                    else None
                )
            elif mode_info["mode"] == "compare" and cohort in {"intersection", "A_only"}:
                base_retention = _ratio(stat["member_n"], a_member)
                narrowing_drop = (1.0 - base_retention) if base_retention is not None else None
            else:
                base_retention = pool_pass_rate
                narrowing_drop = (1.0 - pool_pass_rate) if pool_pass_rate is not None else None

            stat["pool_pass_rate"] = pool_pass_rate
            stat["base_retention_rate"] = base_retention
            stat["narrowing_drop_rate"] = narrowing_drop
            stat["valid_return_rate"] = _ratio(stat["valid_n"], stat["member_n"])
            stat["condition_missing_rate"] = _ratio(stat["condition_missing_n"], denom_eligible)
            rows.append(stat)
    return rows


def _build_horizon_results(summary, raw_tables, mode_info, horizons, narrowing_rows):
    headline_map = _headline_lookup(summary, raw_tables, mode_info["primary_contrast"])
    coverage_map = _coverage_lookup(summary)
    risk_rows = _risk_summary_lookup(raw_tables)
    periods = _table_frame(raw_tables, "periods")
    contrasts = _table_frame(raw_tables, "contrasts")
    primary_contrast = mode_info["primary_contrast"]
    combine = summary.get("combine")

    left_cohort = mode_info["left_cohort"]
    right_cohort = mode_info["right_cohort"]
    narrowing_by_hc = {(r["horizon"], r["cohort"]): r for r in narrowing_rows}

    results = []
    for h in horizons:
        hl = headline_map.get(h, {})
        cov = coverage_map.get(h, {})

        # Resolve incremental left cohort gracefully if engine emitted intersection instead of combined.
        eff_left = left_cohort
        if (
            mode_info["mode"] == "incremental"
            and (h, "combined") not in narrowing_by_hc
            and (h, "intersection") in narrowing_by_hc
            and combine != "any"
        ):
            eff_left = "intersection"

        risk_primary = _pick_risk_row(risk_rows, h, [primary_contrast, eff_left, "A"])
        risk_target = risk_primary

        # Same-date valid contrast slice for strict same-date arm alignment and denominator totals.
        valid_date_keys = set()
        contrast_denom_n = None
        contrast_valid_n = None
        contrast_signal_dates = None
        contrast_valid_returns = []
        if (
            contrasts is not None
            and not contrasts.empty
            and {"horizon", "contrast", "return"}.issubset(contrasts.columns)
        ):
            csub = contrasts.loc[
                (contrasts["horizon"].map(_opt_int) == h) & (contrasts["contrast"] == primary_contrast)
            ]
            if not csub.empty:
                contrast_signal_dates = int(len(csub))
                if "denominator_n" in csub.columns:
                    dvals = [v for v in (_opt_int(x) for x in csub["denominator_n"]) if v is not None]
                    contrast_denom_n = sum(dvals) if dvals else None
                if "valid_n" in csub.columns:
                    vvals = [v for v in (_opt_int(x) for x in csub["valid_n"]) if v is not None]
                    contrast_valid_n = sum(vvals) if vvals else None
                for rec in csub.to_dict("records"):
                    ret = _finite_float(rec.get("return"))
                    if ret is not None:
                        contrast_valid_returns.append(ret)
                        day = _iso_day(rec.get("date"))
                        if day:
                            valid_date_keys.add(day)

        # Compute left and right cohort returns strictly on the exact same valid contrast dates.
        left_same_date_mean = None
        right_same_date_mean = None
        if (
            valid_date_keys
            and periods is not None
            and not periods.empty
            and {"date", "horizon", "cohort", "mean_return"}.issubset(periods.columns)
        ):
            psub = periods.loc[periods["horizon"].map(_opt_int) == h]
            left_by_day = {}
            right_by_day = {}
            for rec in psub.to_dict("records"):
                day = _iso_day(rec.get("date"))
                if day not in valid_date_keys:
                    continue
                val = _finite_float(rec.get("mean_return"))
                if val is None:
                    continue
                if rec.get("cohort") == eff_left:
                    left_by_day[day] = val
                elif rec.get("cohort") == right_cohort:
                    right_by_day[day] = val
            paired_days = sorted(valid_date_keys & left_by_day.keys() & right_by_day.keys())
            if len(paired_days) == len(valid_date_keys) and paired_days:
                left_same_date_mean = sum(left_by_day[d] for d in paired_days) / len(paired_days)
                right_same_date_mean = sum(right_by_day[d] for d in paired_days) / len(paired_days)

        signal_dates = _opt_int(hl.get("signal_dates"))
        if signal_dates is None:
            signal_dates = contrast_signal_dates
        if signal_dates is None:
            signal_dates = _opt_int((summary.get("alignment") or {}).get("signal_dates"))

        valid_dates = _opt_int(hl.get("valid_dates"))
        if valid_dates is None and contrast_signal_dates is not None:
            valid_dates = len(contrast_valid_returns)

        mean_return = _finite_float(hl.get("mean_return"))
        if mean_return is None and contrast_valid_returns and "mean_return" not in hl:
            mean_return = sum(contrast_valid_returns) / len(contrast_valid_returns)

        median_return = _finite_float(hl.get("median_return"))
        if median_return is None and contrast_valid_returns and "median_return" not in hl:
            median_return = float(pd.Series(contrast_valid_returns).median())

        win_rate = _finite_float(hl.get("win_rate"))
        if win_rate is None and contrast_valid_returns and "win_rate" not in hl:
            win_rate = sum(1 for v in contrast_valid_returns if v > 0) / len(contrast_valid_returns)

        date_sd = _finite_float(hl.get("date_sd"))
        if date_sd is None and len(contrast_valid_returns) >= 2 and "date_sd" not in hl:
            date_sd = float(pd.Series(contrast_valid_returns).std(ddof=1))

        worst_date_return = _finite_float(hl.get("worst_date_return"))
        if worst_date_return is None and contrast_valid_returns and "worst_date_return" not in hl:
            worst_date_return = min(contrast_valid_returns)

        best_date_return = _finite_float(hl.get("best_date_return"))
        if best_date_return is None and contrast_valid_returns and "best_date_return" not in hl:
            best_date_return = max(contrast_valid_returns)

        left_narrow = narrowing_by_hc.get((h, eff_left), {})
        right_narrow = narrowing_by_hc.get((h, right_cohort), {})
        pool_narrow = narrowing_by_hc.get((h, "pool"), {})

        pool_eligible_n = pool_narrow.get("eligible_n")
        if pool_eligible_n is None:
            pool_eligible_n = _opt_int(cov.get("eligible_rows"))

        row = {
            "horizon": h,
            "primary_contrast": primary_contrast,
            "direction": mode_info["direction_short"],
            "signal_dates": signal_dates,
            "valid_dates": valid_dates,
            "left_cohort": eff_left,
            "left_label": mode_info["left_label"],
            "left_mean_return": left_same_date_mean,
            "right_cohort": right_cohort,
            "right_label": mode_info["right_label"],
            "right_mean_return": right_same_date_mean,
            "mean_return": mean_return,
            "median_return": median_return,
            "win_rate": win_rate,
            "date_sd": date_sd,
            "worst_date_return": worst_date_return,
            "best_date_return": best_date_return,
            "p05_date_return": _finite_float(risk_primary.get("p05_date_return")),
            "mean_max_adverse_change": _finite_float(risk_target.get("mean_max_adverse_change")),
            "worst_max_adverse_change": _finite_float(risk_target.get("worst_max_adverse_change")),
            "contrast_denominator_n": contrast_denom_n,
            "contrast_valid_n": contrast_valid_n,
            "pool_eligible_n": pool_eligible_n,
            "left_member_n": left_narrow.get("member_n"),
            "left_valid_n": left_narrow.get("valid_n"),
            "right_member_n": right_narrow.get("member_n"),
            "right_valid_n": right_narrow.get("valid_n"),
            "pool_pass_rate": left_narrow.get("pool_pass_rate"),
            "narrowing_retention_rate": left_narrow.get("base_retention_rate"),
            "narrowing_drop_rate": left_narrow.get("narrowing_drop_rate"),
            "zero_member_dates": (
                _opt_int(risk_primary.get("zero_member_dates"))
                if _opt_int(risk_primary.get("zero_member_dates")) is not None
                else left_narrow.get("zero_member_dates")
            ),
            "avg_member_n": (
                _finite_float(risk_primary.get("avg_member_n"))
                if _finite_float(risk_primary.get("avg_member_n")) is not None
                else left_narrow.get("avg_member_n")
            ),
            "min_member_n": (
                _opt_int(risk_primary.get("min_member_n"))
                if _opt_int(risk_primary.get("min_member_n")) is not None
                else left_narrow.get("min_member_n")
            ),
            "immature_n": (
                left_narrow.get("immature_n")
                if left_narrow.get("immature_n") is not None
                else _opt_int(cov.get("immature_rows"))
            ),
            "condition_missing_n": left_narrow.get("condition_missing_n"),
            "missing_price_n": left_narrow.get("missing_price_n"),
            "matched_contrast": _opt_str(hl.get("matched_contrast")),
            "matched_valid_dates": _opt_int(hl.get("matched_valid_dates")),
            "matched_mean_return": _finite_float(hl.get("matched_mean_return")),
            "stat_status": _opt_str(hl.get("stat_status")),
            "stat_status_label": _STAT_STATUS_LABELS.get(_opt_str(hl.get("stat_status")), _opt_str(hl.get("stat_status"))),
            "significant": _opt_bool(hl.get("significant")),
        }
        results.append(row)
    return results


def _build_supplementary_contrasts(raw_tables, primary_contrast, combine):
    contrasts = _table_frame(raw_tables, "contrasts")
    if (
        contrasts is None
        or contrasts.empty
        or not {"horizon", "contrast", "return"}.issubset(contrasts.columns)
    ):
        return []
    rows = []
    for (h_raw, contrast), sub in contrasts.groupby(["horizon", "contrast"], sort=True):
        if contrast == primary_contrast:
            continue
        h = _opt_int(h_raw)
        if h is None:
            continue
        vals = [v for v in (_finite_float(x) for x in sub["return"]) if v is not None]
        denom_n = (
            sum(v for v in (_opt_int(x) for x in sub["denominator_n"]) if v is not None)
            if "denominator_n" in sub.columns
            else None
        )
        valid_n = (
            sum(v for v in (_opt_int(x) for x in sub["valid_n"]) if v is not None)
            if "valid_n" in sub.columns
            else None
        )
        rows.append({
            "horizon": h,
            "contrast": str(contrast),
            "contrast_label": _contrast_label(str(contrast), combine),
            "signal_dates": int(len(sub)),
            "valid_dates": len(vals),
            "denominator_n": denom_n,
            "valid_n": valid_n,
            "mean_return": (sum(vals) / len(vals)) if vals else None,
            "win_rate": (sum(1 for v in vals if v > 0) / len(vals)) if vals else None,
            "worst_date_return": min(vals) if vals else None,
            "best_date_return": max(vals) if vals else None,
        })
    return rows


def _build_stability(summary, raw_tables, mode_info, horizon_results):
    primary_contrast = mode_info["primary_contrast"]
    combine = summary.get("combine")

    valid_hrs = [r for r in horizon_results if r["mean_return"] is not None]
    pos_h = [r["horizon"] for r in valid_hrs if r["mean_return"] > 0]
    neg_h = [r["horizon"] for r in valid_hrs if r["mean_return"] < 0]
    zero_h = [r["horizon"] for r in valid_hrs if r["mean_return"] == 0]
    miss_h = [r["horizon"] for r in horizon_results if r["mean_return"] is None]

    if len(valid_hrs) < 2:
        dir_consistent = None
        if not valid_hrs:
            consistency_text = "各期限均无有效主对照收益，无法评估多期限方向一致性。"
        else:
            consistency_text = f"仅 1 个有效期限（{valid_hrs[0]['horizon']}日），暂不足以评估跨期限一致性。"
    elif len(pos_h) == len(valid_hrs):
        dir_consistent = True
        consistency_text = f"全部 {len(valid_hrs)} 个有效期限（{pos_h}日）主对照均为正方向一致。"
    elif len(neg_h) == len(valid_hrs):
        dir_consistent = True
        consistency_text = f"全部 {len(valid_hrs)} 个有效期限（{neg_h}日）主对照均为负方向一致（持续负结果）。"
    else:
        dir_consistent = False
        consistency_text = (
            f"多期限方向分化：正向期限 {pos_h or '无'}，负向期限 {neg_h or '无'}"
            + (f"，零差期限 {zero_h}" if zero_h else "")
            + (f"，缺失期限 {miss_h}" if miss_h else "")
            + "。"
        )

    annual_contrasts_rows = []
    ac_frame = _table_frame(raw_tables, "annual_contrasts")
    if ac_frame is not None and not ac_frame.empty and {"year", "horizon", "contrast"}.issubset(ac_frame.columns):
        for rec in ac_frame.to_dict("records"):
            year = _opt_int(rec.get("year"))
            h = _opt_int(rec.get("horizon"))
            contrast = _opt_str(rec.get("contrast"))
            if year is None or h is None or not contrast:
                continue
            annual_contrasts_rows.append({
                "year": year,
                "horizon": h,
                "contrast": contrast,
                "contrast_label": _contrast_label(contrast, combine),
                "is_primary": contrast == primary_contrast,
                "signal_dates": _opt_int(rec.get("signal_dates")),
                "valid_dates": _opt_int(rec.get("valid_dates")),
                "denominator_n": _opt_int(rec.get("denominator_n")),
                "valid_n": _opt_int(rec.get("valid_n")),
                "mean_return": _finite_float(rec.get("mean_return")),
            })
        annual_contrasts_rows.sort(
            key=lambda r: (0 if r["is_primary"] else 1, r["horizon"], r["contrast"], r["year"])
        )

    annual_cohort_rows = []
    ann_frame = _table_frame(raw_tables, "annual")
    if ann_frame is not None and not ann_frame.empty and {"year", "horizon", "cohort"}.issubset(ann_frame.columns):
        for rec in ann_frame.to_dict("records"):
            year = _opt_int(rec.get("year"))
            h = _opt_int(rec.get("horizon"))
            cohort = _opt_str(rec.get("cohort"))
            if year is None or h is None or not cohort:
                continue
            annual_cohort_rows.append({
                "year": year,
                "horizon": h,
                "cohort": cohort,
                "stage_label": _stage_label(cohort, combine),
                "signal_dates": _opt_int(rec.get("signal_dates")),
                "valid_dates": _opt_int(rec.get("valid_dates")),
                "denominator_n": _opt_int(rec.get("denominator_n")),
                "valid_n": _opt_int(rec.get("valid_n")),
                "mean_return": _finite_float(rec.get("mean_return")),
            })
        annual_cohort_rows.sort(key=lambda r: (r["horizon"], r["year"], r["cohort"]))

    window_stability_rows = []
    rs_frame = _table_frame(raw_tables, "risk_summary")
    if rs_frame is not None and not rs_frame.empty and "horizon" in rs_frame.columns:
        for rec in rs_frame.to_dict("records"):
            h = _opt_int(rec.get("horizon"))
            if h is None:
                continue
            target = _opt_str(rec.get("target"))
            item = {
                "horizon": h,
                "target": target,
                "valid_dates": _opt_int(rec.get("valid_dates")),
                "complete_windows": _opt_int(rec.get("complete_windows")),
                "positive_window_share": _finite_float(rec.get("positive_window_share")),
                "worst_window_mean": _finite_float(rec.get("worst_window_mean")),
                "leave_one_window_out_low": _finite_float(rec.get("leave_one_window_out_low")),
                "leave_one_window_out_high": _finite_float(rec.get("leave_one_window_out_high")),
                "years": _opt_int(rec.get("years")),
                "positive_year_share": _finite_float(rec.get("positive_year_share")),
                "worst_year_return": _finite_float(rec.get("worst_year_return")),
            }
            has_stability_metric = any(
                item[k] is not None
                for k in ("complete_windows", "positive_window_share", "worst_window_mean", "years", "worst_year_return")
            )
            if target == primary_contrast or has_stability_metric:
                window_stability_rows.append(item)

    dedup_rows = []
    dedup_frame = _table_frame(raw_tables, "dedup_sensitivity")
    raw_dedup = (
        dedup_frame.to_dict("records")
        if dedup_frame is not None and not dedup_frame.empty
        else (summary.get("dedup_summary") or [])
    )
    for rec in raw_dedup:
        if not isinstance(rec, dict):
            continue
        dedup_rows.append({
            "dedup_mode": _opt_str(rec.get("dedup_mode")),
            "horizon": _opt_int(rec.get("horizon")),
            "contrast": _opt_str(rec.get("contrast")),
            "raw_event_n": _opt_int(rec.get("raw_event_n")),
            "retained_event_n": _opt_int(rec.get("retained_event_n")),
            "suppressed_event_n": _opt_int(rec.get("suppressed_event_n")),
            "retention_rate": _finite_float(rec.get("retention_rate")),
            "raw_valid_dates": _opt_int(rec.get("raw_valid_dates")),
            "dedup_valid_dates": _opt_int(rec.get("dedup_valid_dates")),
            "raw_mean_return": _finite_float(rec.get("raw_mean_return")),
            "dedup_mean_return": _finite_float(rec.get("dedup_mean_return")),
            "mean_return_delta": _finite_float(rec.get("mean_return_delta")),
            "sign_consistent": _opt_bool(rec.get("sign_consistent")),
        })

    return {
        "title": "四、稳定性",
        "multi_horizon_consistency": {
            "total_horizons": len(horizon_results),
            "valid_horizons": len(valid_hrs),
            "positive_horizons": pos_h,
            "negative_horizons": neg_h,
            "zero_horizons": zero_h,
            "missing_horizons": miss_h,
            "direction_consistent": dir_consistent,
            "summary_text": consistency_text,
        },
        "annual_results": annual_contrasts_rows,
        "annual_cohorts": annual_cohort_rows,
        "window_stability": window_stability_rows,
        "dedup_sensitivity": dedup_rows,
    }


def _build_limitations(summary, raw_tables, warnings_list, mode_info, horizon_results, stability):
    disclosure_warnings = [
        w for w in warnings_list
        if any(tok in w.lower() for tok in ("available", "availability", "披露", "pit", "universe_status"))
    ]
    cond_missing_vals = [r["condition_missing_n"] for r in horizon_results if r["condition_missing_n"] is not None]
    disclosure_timing = {
        "as_of": _opt_str(summary.get("as_of")),
        "execution": _opt_str((summary.get("alignment") or {}).get("execution")) or "next_close_to_close",
        "strict_pit_no_degrade": (summary.get("guardrails") or {}).get("strict_pit_no_degrade"),
        "condition_missing_total": sum(cond_missing_vals) if cond_missing_vals else None,
        "related_warnings": disclosure_warnings,
        "statement": (
            "严格按 available_date 时点可见口径构建信号；历史观察日期不能证明披露时间；"
            "缺失披露日或晚于信号日的记录均排除并计入条件缺失，不以观察日替代。"
        ),
    }

    negative_results = []
    for r in horizon_results:
        if r["mean_return"] is not None and r["mean_return"] < 0:
            negative_results.append({
                "scope": "主对照",
                "horizon": r["horizon"],
                "metric": r["primary_contrast"],
                "value": r["mean_return"],
                "detail": f"{r['horizon']}日主对照（{r['direction']}）均值为 {_pct_text(r['mean_return'])}，呈负结果。",
            })
        if r["matched_mean_return"] is not None and r["matched_mean_return"] < 0:
            negative_results.append({
                "scope": "匹配对照",
                "horizon": r["horizon"],
                "metric": r["matched_contrast"] or "matched_spread",
                "value": r["matched_mean_return"],
                "detail": f"{r['horizon']}日行业市值匹配对照均值为 {_pct_text(r['matched_mean_return'])}，呈负结果。",
            })
    for row in stability["annual_results"]:
        if row["is_primary"] and row["mean_return"] is not None and row["mean_return"] < 0:
            negative_results.append({
                "scope": "年度主对照",
                "horizon": row["horizon"],
                "metric": f"{row['year']}年/{row['contrast']}",
                "value": row["mean_return"],
                "detail": f"{row['year']}年 {row['horizon']}日主对照均值为 {_pct_text(row['mean_return'])}。",
            })
    for row in stability["window_stability"]:
        if row["worst_window_mean"] is not None and row["worst_window_mean"] < 0:
            negative_results.append({
                "scope": "滚动窗口",
                "horizon": row["horizon"],
                "metric": f"{row['target'] or 'primary'}/worst_window_mean",
                "value": row["worst_window_mean"],
                "detail": f"{row['horizon']}日最差滚动窗口均值为 {_pct_text(row['worst_window_mean'])}。",
            })
    for row in stability["dedup_sensitivity"]:
        if row["sign_consistent"] is False:
            negative_results.append({
                "scope": "去重敏感性",
                "horizon": row["horizon"],
                "metric": f"{row['dedup_mode']}/{row['contrast']}",
                "value": row["dedup_mean_return"],
                "detail": (
                    f"{row['horizon']}日 {row['dedup_mode']} 去重后方向反转："
                    f"原均值 {_pct_text(row['raw_mean_return'])} → 去重后 {_pct_text(row['dedup_mean_return'])}。"
                ),
            })

    insufficient_sample = []
    for r in horizon_results:
        reasons = []
        if r["valid_dates"] is None or r["valid_dates"] == 0:
            reasons.append("同日有效对照日数为 0，无有效结果")
        elif r["stat_status"] and r["stat_status"] != "ok":
            reasons.append(f"统计检验状态为「{r['stat_status_label']}」({r['stat_status']})")
        if r["zero_member_dates"] is not None and r["zero_member_dates"] > 0:
            reasons.append(f"存在 {r['zero_member_dates']} 个零入选信号日")
        if r["immature_n"] is not None and r["immature_n"] > 0:
            reasons.append(f"含 {r['immature_n']} 条未成熟观察（已留空不补 0）")
        if r["missing_price_n"] is not None and r["missing_price_n"] > 0:
            reasons.append(f"含 {r['missing_price_n']} 条缺价/路径缺失观察")
        if r["condition_missing_n"] is not None and r["condition_missing_n"] > 0:
            reasons.append(f"含 {r['condition_missing_n']} 条条件或披露缺失观察")
        if r["narrowing_retention_rate"] is not None and r["narrowing_retention_rate"] < 0.2 and mode_info["mode"] == "incremental":
            reasons.append(f"叠加条件后样本留存率仅 {_rate_text(r['narrowing_retention_rate'])}，条件收窄显著")
        if reasons:
            insufficient_sample.append({
                "horizon": r["horizon"],
                "signal_dates": r["signal_dates"],
                "valid_dates": r["valid_dates"],
                "stat_status": r["stat_status"],
                "zero_member_dates": r["zero_member_dates"],
                "min_member_n": r["min_member_n"],
                "immature_n": r["immature_n"],
                "missing_price_n": r["missing_price_n"],
                "condition_missing_n": r["condition_missing_n"],
                "reasons": reasons,
            })

    risk_flags = []
    rf_frame = _table_frame(raw_tables, "risk_flags")
    raw_flags = (
        rf_frame.to_dict("records")
        if rf_frame is not None and not rf_frame.empty
        else (summary.get("risk_flags") or [])
    )
    for item in raw_flags:
        if not isinstance(item, dict):
            continue
        raw_val = item.get("value")
        val = _finite_float(raw_val)
        if val is None and not isinstance(raw_val, float):
            val = raw_val
        risk_flags.append({
            "flag_id": _opt_str(item.get("flag_id")),
            "severity": _opt_str(item.get("severity")),
            "horizon": _opt_int(item.get("horizon")),
            "message": _opt_str(item.get("message")),
            "metric": _opt_str(item.get("metric")),
            "value": val,
        })

    return {
        "title": "五、限制",
        "disclosure_timing": disclosure_timing,
        "negative_results": negative_results,
        "insufficient_sample": insufficient_sample,
        "risk_flags": risk_flags,
        "warnings": list(warnings_list),
        "method_limitations": list(_IDEA_LIMITATIONS),
    }


def _build_conclusion(summary, mode_info, horizon_results, stability, limitations):
    status = _opt_str(summary.get("status")) or "ok"
    mode = mode_info["mode"]
    mode_label = mode_info["mode_label"]
    direction_short = mode_info["direction_short"]
    combine = summary.get("combine")

    valid_hrs = [r for r in horizon_results if r["mean_return"] is not None]
    missing_hrs = [r["horizon"] for r in horizon_results if r["mean_return"] is None]
    pos_hrs = [r for r in valid_hrs if r["mean_return"] > 0]
    neg_hrs = [r for r in valid_hrs if r["mean_return"] < 0]
    stat_ok_hrs = [r for r in valid_hrs if r["stat_status"] == "ok"]
    sig_pos = [r for r in pos_hrs if r["stat_status"] == "ok" and r["significant"] is True]
    sig_neg = [r for r in neg_hrs if r["stat_status"] == "ok" and r["significant"] is True]
    missing_tail = (
        f"（另：{missing_hrs} 日无有效结果，已留空不补 0。）"
        if missing_hrs and valid_hrs
        else ""
    )

    if status == "failed":
        verdict = "failed"
        direct_answer = (
            f"本次{mode_label}未能完成计算（状态：failed），无有效研究结论；请查看第五部分限制与警告排查输入或时点约束问题。"
        )
    elif status == "no_result" or not valid_hrs:
        verdict = "no_result"
        direct_answer = (
            f"本次{mode_label}在所设区间与口径下无有效可比样本或收益尚未成熟（状态：{status}），"
            "无法回答方向结论，缺失指标已留空且不以 0 代填。"
        )
    elif not stat_ok_hrs:
        if len(neg_hrs) == len(valid_hrs):
            verdict = "negative_insufficient_sample"
            if mode == "condition":
                lead = f"当前有效样本呈负结果：条件 A 均低于同期股票池（{direction_short} 为负）"
            elif mode == "compare":
                lead = f"当前有效样本显示条件 A 低于条件 B（{direction_short} 为负，即条件 B 相对占优）"
            else:
                lead = f"当前有效样本呈负增量：{mode_info['left_label']} 均低于基础条件 A（{direction_short} 为负）"
            direct_answer = f"{lead}；但全部有效期限均样本不足或未满足统计检验条件，暂不足以作统计推断。"
        elif len(pos_hrs) == len(valid_hrs):
            verdict = "insufficient_sample"
            if mode == "condition":
                lead = f"当前观察样本显示条件 A 均值高于同期股票池（{direction_short} 为正）"
            elif mode == "compare":
                lead = f"当前观察样本显示条件 A 均值高于条件 B（{direction_short} 为正）"
            else:
                lead = f"当前观察样本显示 {mode_info['left_label']} 均值高于基础条件 A（{direction_short} 为正）"
            direct_answer = f"{lead}，但全部有效期限均存在样本不足或无法完成统计推断的情况，暂不能确认为稳定有效差异。"
        else:
            verdict = "insufficient_sample"
            direct_answer = (
                f"多期限方向不一致（{direction_short}：正向 {[r['horizon'] for r in pos_hrs] or '无'}，"
                f"负向 {[r['horizon'] for r in neg_hrs] or '无'}），且各期限均不足以完成统计推断。"
            )
    elif len(neg_hrs) == len(valid_hrs):
        verdict = "negative"
        sig_note = (
            f"其中 {[r['horizon'] for r in sig_neg]} 日经 Holm 校正后呈显著负差异。"
            if sig_neg
            else "各期限尚未通过 Holm 校正显著性阈值，但负方向需如实提示。"
        )
        if mode == "condition":
            direct_answer = f"负结果：各有效期限下条件 A 均跑输同期股票池（{direction_short} 均为负）。{sig_note}"
        elif mode == "compare":
            direct_answer = f"对比结论：各有效期限下条件 B 表现优于条件 A（按 {direction_short} 口径均为负）。{sig_note}"
        else:
            direct_answer = f"负增量结论：在条件 A 上叠加条件 B 后，各有效期限均低于单独条件 A（{direction_short} 均为负）。{sig_note}"
    elif len(pos_hrs) == len(valid_hrs):
        if sig_pos:
            verdict = "positive_supported"
            sig_note = f"其中 {[r['horizon'] for r in sig_pos]} 日在日期级 HAC 与 Holm 校正下通过显著性检验。"
        else:
            verdict = "positive_unconfirmed"
            sig_note = "但在日期级 HAC 与 Holm 校正下尚未达到统计显著，暂不能确认为稳定超额。"
        if mode == "condition":
            direct_answer = f"各有效期限下条件 A 均高于同期股票池（{direction_short} 为正）。{sig_note}"
        elif mode == "compare":
            direct_answer = f"各有效期限下条件 A 均优于条件 B（按 {direction_short} 口径为正）。{sig_note}"
        else:
            direct_answer = f"各有效期限下 {mode_info['left_label']} 相对基础条件 A 均呈正增量（{direction_short} 为正）。{sig_note}"
    else:
        verdict = "mixed"
        direct_answer = (
            f"多期限结果分化（对比方向：{direction_short}）：正向期限 {[r['horizon'] for r in pos_hrs] or '无'}，"
            f"负向期限 {[r['horizon'] for r in neg_hrs] or '无'}；存在负结果期限，不构成一致结论。"
        )
    if missing_tail and status not in {"failed", "no_result"}:
        direct_answer += missing_tail

    key_points = []
    for r in horizon_results:
        h = r["horizon"]
        if r["mean_return"] is None:
            key_points.append(
                f"{h}日持有期：同日有效对照日数为 {_int_text(r['valid_dates'])}，主对照收益缺失（状态：{r['stat_status_label'] or '无有效样本'}）。"
            )
            continue
        arms_text = ""
        if r["left_mean_return"] is not None and r["right_mean_return"] is not None:
            arms_text = (
                f"（同日口径 {r['left_label']} {_pct_text(r['left_mean_return'])} "
                f"vs {r['right_label']} {_pct_text(r['right_mean_return'])}）"
            )
        narrow_text = ""
        if mode == "incremental" and r["narrowing_retention_rate"] is not None:
            if combine == "any":
                narrow_text = f"，相对条件 A 样本倍率 {_rate_text(r['narrowing_retention_rate'])}"
            else:
                narrow_text = f"，叠加后相对条件 A 留存率 {_rate_text(r['narrowing_retention_rate'])}"
        elif r["pool_pass_rate"] is not None:
            narrow_text = f"，相对股票池入选率 {_rate_text(r['pool_pass_rate'])}"
        match_text = ""
        if r["matched_mean_return"] is not None:
            match_text = f"，行业市值匹配对照 {_pct_text(r['matched_mean_return'])}"
        key_points.append(
            f"{h}日持有期：主对照 {direction_short} 均值 {_pct_text(r['mean_return'])}{arms_text}，"
            f"胜率 {_rate_text(r['win_rate'])}，同日有效日数 {_int_text(r['valid_dates'])}/{_int_text(r['signal_dates'])}"
            f"{narrow_text}{match_text}，检验状态：{r['stat_status_label'] or '缺失'}。"
        )
    if limitations["negative_results"]:
        key_points.append(f"负结果提示：共记录 {len(limitations['negative_results'])} 项负结果或方向反转观察，详见第五部分限制。")
    if limitations["insufficient_sample"]:
        key_points.append(f"样本与覆盖提示：{len(limitations['insufficient_sample'])} 个期限存在样本不足、零入选、未成熟或缺失数据，详见第五部分限制。")

    horizon_answers = [
        {
            "horizon": r["horizon"],
            "direction": r["direction"],
            "signal_dates": r["signal_dates"],
            "valid_dates": r["valid_dates"],
            "left_mean_return": r["left_mean_return"],
            "right_mean_return": r["right_mean_return"],
            "mean_return": r["mean_return"],
            "win_rate": r["win_rate"],
            "worst_date_return": r["worst_date_return"],
            "matched_mean_return": r["matched_mean_return"],
            "narrowing_retention_rate": r["narrowing_retention_rate"],
            "stat_status": r["stat_status"],
            "significant": r["significant"],
        }
        for r in horizon_results
    ]

    return {
        "title": "一、结论",
        "question": mode_info["question"],
        "status": status,
        "verdict": verdict,
        "direction_label": mode_info["direction_label"],
        "direct_answer": direct_answer,
        "key_points": key_points,
        "horizon_answers": horizon_answers,
    }


def _build_conditions(summary, mode_info):
    alignment = summary.get("alignment") or {}
    guardrails = summary.get("guardrails") or {}
    raw_conditions = summary.get("conditions") or {}
    condition_rows = []
    if isinstance(raw_conditions, dict):
        for name in sorted(raw_conditions):
            condition_rows.append(_describe_condition(str(name), raw_conditions[name]))

    study_scope = {
        "mode": mode_info["mode"],
        "mode_label": mode_info["mode_label"],
        "idea_id": _opt_str(summary.get("idea_id")),
        "title": _opt_str(summary.get("title")),
        "primary_contrast": mode_info["primary_contrast"],
        "direction_label": mode_info["direction_label"],
        "as_of": _opt_str(summary.get("as_of")),
        "start": _opt_str(summary.get("start")),
        "end": _opt_str(summary.get("end")),
        "frequency": _opt_str(summary.get("frequency")),
        "horizons": summary.get("horizons"),
        "combine": _opt_str(summary.get("combine")),
        "execution": _opt_str(alignment.get("execution")) or "next_close_to_close",
        "same_pool": _opt_bool(alignment.get("same_pool")),
        "same_dates": _opt_bool(alignment.get("same_dates")),
        "same_horizons": _opt_bool(alignment.get("same_horizons")),
        "signal_dates": _opt_int(alignment.get("signal_dates")),
        "return_clip": summary.get("return_clip"),
        "matching": summary.get("matching"),
        "matching_summary": summary.get("matching_summary"),
        "dedup": summary.get("dedup"),
        "disclosure_rule": "严格按 available_date 时点可见，缺失披露日计入条件缺失，不以观察日替代",
        "guardrails": guardrails,
    }
    return {
        "title": "二、条件",
        "study_scope": study_scope,
        "condition_rows": condition_rows,
    }


def _build_projection(result, include_securities, spool):
    from .reporting import _json_value, _tables

    raw_summary = result.get("summary") or {}
    raw_warnings = list(result.get("warnings") or [])
    raw_tables = result.get("tables") or {}

    mode_info = _mode_info(raw_summary)
    combine = _opt_str(raw_summary.get("combine"))
    horizons = _collect_horizons(raw_summary, raw_tables)

    periods = _table_frame(raw_tables, "periods")
    narrowing_rows = _build_narrowing_rows(periods, mode_info, horizons, combine)
    horizon_results = _build_horizon_results(raw_summary, raw_tables, mode_info, horizons, narrowing_rows)
    supplementary = _build_supplementary_contrasts(raw_tables, mode_info["primary_contrast"], combine)
    stability = _build_stability(raw_summary, raw_tables, mode_info, horizon_results)
    limitations = _build_limitations(raw_summary, raw_tables, raw_warnings, mode_info, horizon_results, stability)
    conclusion = _build_conclusion(raw_summary, mode_info, horizon_results, stability, limitations)
    conditions = _build_conditions(raw_summary, mode_info)

    raw_sections = {
        "conclusion": conclusion,
        "conditions": conditions,
        "core_results": {
            "title": "三、核心结果",
            "primary_contrast": mode_info["primary_contrast"],
            "direction_label": mode_info["direction_label"],
            "horizon_results": horizon_results,
            "narrowing_impact": narrowing_rows,
            "supplementary_contrasts": supplementary,
        },
        "stability": stability,
        "limitations": limitations,
    }

    tables = list(_tables(raw_tables, include_securities, spool))
    for number, table in enumerate(tables, 1):
        placement = _TABLE_PLACEMENT.get(table["name"], "appendix_process")
        table.update(
            csv=f"table-{number:03d}.csv",
            sheet=f"附录_T{number:03d}",
            placement=placement,
            placement_label=_PLACEMENT_LABELS[placement],
        )

    sanitized_sections = _json_value(raw_sections, include_securities)
    sanitized_summary = _json_value(raw_summary, include_securities)
    sanitized_warnings = _json_value(raw_warnings, include_securities)
    safe_scope = sanitized_sections["conditions"]["study_scope"]
    safe_mode_label = safe_scope.get("mode_label") or mode_info["mode_label"]
    safe_primary = safe_scope.get("primary_contrast") or mode_info["primary_contrast"]

    reconciliation = {
        "formats": ["json", "csv", "html", "xlsx"],
        "schema_version": "idea-v1",
        "mode": mode_info["mode"],
        "mode_label": safe_mode_label,
        "status": sanitized_sections["conclusion"]["status"],
        "primary_contrast": safe_primary,
        "direction_short": mode_info["direction_short"],
        "headline_metrics": [
            {
                "horizon": row["horizon"],
                "primary_contrast": row["primary_contrast"],
                "signal_dates": row["signal_dates"],
                "valid_dates": row["valid_dates"],
                "left_mean_return": row["left_mean_return"],
                "right_mean_return": row["right_mean_return"],
                "mean_return": row["mean_return"],
                "median_return": row["median_return"],
                "win_rate": row["win_rate"],
                "date_sd": row["date_sd"],
                "worst_date_return": row["worst_date_return"],
                "best_date_return": row["best_date_return"],
                "matched_mean_return": row["matched_mean_return"],
                "pool_pass_rate": row["pool_pass_rate"],
                "narrowing_retention_rate": row["narrowing_retention_rate"],
                "stat_status": row["stat_status"],
                "significant": row["significant"],
            }
            for row in sanitized_sections["core_results"]["horizon_results"]
        ],
        "table_manifest": [
            {
                "name": t["name"],
                "placement": t["placement"],
                "placement_label": t["placement_label"],
                "csv": t["csv"],
                "sheet": t["sheet"],
                "row_count": t["row_count"],
                "redacted_columns": t["redacted_columns"],
                "missing_cells": t["missing_cells"],
            }
            for t in tables
        ],
    }

    return {
        "format_version": 1,
        "report_kind": "idea-v1",
        "mode": mode_info["mode"],
        "mode_label": safe_mode_label,
        "detail_scope": "含证券明细" if include_securities else "证券明细默认脱敏",
        "summary": sanitized_summary,
        "warnings": sanitized_warnings,
        "limitations": list(_IDEA_LIMITATIONS),
        "sections": sanitized_sections,
        "reconciliation": reconciliation,
        "tables": tables,
    }


def _idea_summary_csv_rows(data):
    sec = data["sections"]
    conc = sec["conclusion"]
    cond = sec["conditions"]
    core = sec["core_results"]
    stab = sec["stability"]
    lim = sec["limitations"]
    scope = cond["study_scope"]

    yield ("分段", "字段", "值")
    yield ("报告信息", "数据范围", data["detail_scope"])
    yield ("报告信息", "报告类型", data["report_kind"])
    yield ("报告信息", "研究模式", f"{data['mode_label']} ({data['mode']})")

    # 1. 结论
    yield ("一、结论", "研究问题", conc["question"])
    yield ("一、结论", "运行状态", conc["status"])
    yield ("一、结论", "结论判定", conc["verdict"])
    yield ("一、结论", "对比方向", conc["direction_label"])
    yield ("一、结论", "直接回答", conc["direct_answer"])
    for idx, point in enumerate(conc["key_points"], 1):
        yield ("一、结论", f"核心要点_{idx}", point)

    # 2. 条件
    for label, key in (
        ("研究标识", "idea_id"),
        ("研究标题", "title"),
        ("截至日 (as_of)", "as_of"),
        ("起始日 (start)", "start"),
        ("结束日 (end)", "end"),
        ("信号频率", "frequency"),
        ("持有期列表", "horizons"),
        ("组合方式 (combine)", "combine"),
        ("执行口径", "execution"),
        ("同池对齐", "same_pool"),
        ("同日期对齐", "same_dates"),
        ("同期限对齐", "same_horizons"),
        ("计划信号日数", "signal_dates"),
        ("收益截断", "return_clip"),
        ("行业市值匹配", "matching"),
        ("事件去重", "dedup"),
        ("披露时点口径", "disclosure_rule"),
    ):
        yield ("二、条件", label, scope.get(key))
    for row in cond["condition_rows"]:
        yield ("二、条件", f"条件_{row['name']}", row.get("description"))

    # 3. 核心结果 (exact numeric values matching JSON & Excel)
    for row in core["horizon_results"]:
        h = row["horizon"]
        prefix = f"H{h}"
        for field_label, key in (
            ("主对照", "primary_contrast"),
            ("计划信号日数", "signal_dates"),
            ("同日有效对照日数", "valid_dates"),
            ("左组同日均值", "left_mean_return"),
            ("右组同日均值", "right_mean_return"),
            ("主对照差异均值", "mean_return"),
            ("主对照中位数", "median_return"),
            ("胜率", "win_rate"),
            ("日期收益标准差", "date_sd"),
            ("最差单期差异", "worst_date_return"),
            ("最好单期差异", "best_date_return"),
            ("5%分位风险", "p05_date_return"),
            ("平均最大不利波动", "mean_max_adverse_change"),
            ("最差最大不利波动", "worst_max_adverse_change"),
            ("主对照分母样本数", "contrast_denominator_n"),
            ("主对照有效样本数", "contrast_valid_n"),
            ("相对池入选率", "pool_pass_rate"),
            ("条件收窄留存率", "narrowing_retention_rate"),
            ("条件收窄缩减率", "narrowing_drop_rate"),
            ("零入选信号日数", "zero_member_dates"),
            ("匹配对照均值", "matched_mean_return"),
            ("检验状态", "stat_status"),
            ("是否显著", "significant"),
        ):
            yield ("三、核心结果", f"{prefix}_{field_label}", row.get(key))

    # 4. 稳定性
    mh = stab["multi_horizon_consistency"]
    yield ("四、稳定性", "多期限一致性", mh.get("summary_text"))
    yield ("四、稳定性", "多期限方向一致", mh.get("direction_consistent"))
    for row in stab["annual_results"]:
        if row["is_primary"]:
            yield ("四、稳定性", f"年度主对照_{row['year']}_H{row['horizon']}", row.get("mean_return"))
    for row in stab["window_stability"]:
        yield (
            "四、稳定性",
            f"窗口稳定性_H{row['horizon']}_{row['target'] or 'primary'}_正窗口占比",
            row.get("positive_window_share"),
        )
        yield (
            "四、稳定性",
            f"窗口稳定性_H{row['horizon']}_{row['target'] or 'primary'}_最差窗口均值",
            row.get("worst_window_mean"),
        )
    for row in stab["dedup_sensitivity"]:
        yield (
            "四、稳定性",
            f"去重_{row['dedup_mode']}_H{row['horizon']}_保留率",
            row.get("retention_rate"),
        )
        yield (
            "四、稳定性",
            f"去重_{row['dedup_mode']}_H{row['horizon']}_均值差",
            row.get("mean_return_delta"),
        )

    # 5. 限制
    yield ("五、限制", "披露时点声明", lim["disclosure_timing"]["statement"])
    yield ("五、限制", "负结果条目数", len(lim["negative_results"]))
    for idx, item in enumerate(lim["negative_results"], 1):
        yield ("五、限制", f"负结果_{idx}", item["detail"])
    yield ("五、限制", "样本不足期限数", len(lim["insufficient_sample"]))
    for item in lim["insufficient_sample"]:
        yield ("五、限制", f"样本不足_H{item['horizon']}", "；".join(item["reasons"]))
    for idx, flag in enumerate(lim["risk_flags"], 1):
        yield ("五、限制", f"风险标记_{idx}", f"[{flag.get('severity')}] {flag.get('flag_id')}: {flag.get('message')}")
    for warning in lim["warnings"]:
        yield ("五、限制", "警告", warning)
    for note in lim["method_limitations"]:
        yield ("五、限制", "方法限制", note)


def _idea_index_rows(tables):
    yield ("表", "归属", "CSV", "Excel 工作表", "原始行数", "脱敏列数", "可见缺失单元格")
    for table in tables:
        yield (
            table["name"],
            table["placement_label"],
            table["csv"],
            table["sheet"],
            table["row_count"],
            table["redacted_columns"],
            table["missing_cells"],
        )


def _fmt_cell_html(value, kind="text"):
    if value is None:
        return '<td class="missing" data-missing="true">—</td>'
    raw = str(value)
    if kind == "pct":
        text = _pct_text(value)
        cls = (
            "neg"
            if isinstance(value, (int, float)) and value <= -1e-12
            else ("pos" if isinstance(value, (int, float)) and value >= 1e-12 else "")
        )
        cls_attr = f' class="{cls}"' if cls else ""
        return f'<td{cls_attr} data-raw="{html.escape(raw)}" title="{html.escape(raw)}">{html.escape(text)}</td>'
    if kind == "rate":
        return f'<td data-raw="{html.escape(raw)}" title="{html.escape(raw)}">{html.escape(_rate_text(value))}</td>'
    if kind == "num":
        return f'<td data-raw="{html.escape(raw)}" title="{html.escape(raw)}">{html.escape(_num_text(value))}</td>'
    if kind == "int":
        return f'<td data-raw="{html.escape(raw)}">{html.escape(_int_text(value))}</td>'
    if kind == "bool":
        text = "是" if value is True else ("否" if value is False else str(value))
        return f'<td data-raw="{html.escape(raw)}">{html.escape(text)}</td>'
    return f"<td>{html.escape(str(value))}</td>"


def _html_records_table(headers, rows, kinds):
    thead = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
    if not rows:
        return (
            f"<table><thead><tr>{thead}</tr></thead>"
            f'<tbody><tr><td colspan="{len(headers)}" class="missing" data-missing="true">暂无数据</td></tr></tbody></table>'
        )
    body = "".join(
        "<tr>" + "".join(_fmt_cell_html(val, kind) for val, kind in zip(row, kinds)) + "</tr>"
        for row in rows
    )
    return f"<table><thead><tr>{thead}</tr></thead><tbody>{body}</tbody></table>"


def _bar_chart_html(title, pairs):
    valid = [(label, _finite_float(val)) for label, val in pairs if _finite_float(val) is not None]
    if not valid:
        return ""
    scale = max(abs(val) for _, val in valid) or 1.0
    rows = []
    for label, val in valid:
        width = abs(val) / scale * 50.0
        offset = 50.0 - width if val < 0 else 50.0
        shade = "#a33f30" if val < 0 else "#226a7c"
        rows.append(
            f"<tr><th>{html.escape(str(label))}</th>"
            f'<td data-raw="{html.escape(str(val))}">{html.escape(_pct_text(val))}</td>'
            f'<td class="track"><span style="left:{offset:.3f}%;width:{width:.3f}%;background:{shade}"></span></td></tr>'
        )
    return (
        f"<h4>{html.escape(title)}（红色为负，蓝色为正，以零为中线）</h4>"
        "<table><thead><tr><th>项</th><th>差异均值</th><th>以零为中线</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _write_idea_html(path, data):
    sec = data["sections"]
    conc = sec["conclusion"]
    cond = sec["conditions"]
    core = sec["core_results"]
    stab = sec["stability"]
    lim = sec["limitations"]
    scope = cond["study_scope"]

    title_text = f"投资想法验证报告 · {data['mode_label']}"
    if scope.get("title"):
        title_text += f" · {scope['title']}"

    with path.open("w", encoding="utf-8") as stream:
        stream.write(f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{html.escape(title_text)}</title>
<style>
body{{color:#172b39;background:#f4f7f9;font:15px/1.6 system-ui,sans-serif;margin:2rem auto;padding:0 1rem;max-width:78rem}}
header{{background:#12384a;color:#fff;padding:1.2rem 1.4rem;border-radius:6px;margin-bottom:1rem}}
header h1{{margin:0 0 .35rem;font-size:1.45rem}}
header p{{margin:.2rem 0;opacity:.92;font-size:.95rem}}
.links{{margin:.75rem 0 1rem}}.links a{{color:#12566b;margin-right:1rem;font-weight:600}}
section{{background:#fff;padding:1.1rem 1.25rem;margin:1rem 0;border:1px solid #cedce2;border-radius:6px;overflow:auto}}
h2{{margin-top:0;color:#12384a;border-bottom:2px solid #e4eef2;padding-bottom:.35rem}}
h3{{margin:1.1rem 0 .4rem;color:#214a5d}}
.answer{{background:#eef6f9;border-left:4px solid #1b657d;padding:.8rem 1rem;margin:.6rem 0;font-weight:600}}
.answer.negative,.answer.failed{{background:#fdf2f0;border-left-color:#a33f30}}
.answer.insufficient{{background:#fcf7ea;border-left-color:#b07d1b}}
table{{width:100%;border-collapse:collapse;margin:.65rem 0;text-align:left;font-size:.93rem}}
th,td{{padding:.42rem .58rem;border-bottom:1px solid #d9e4e8;overflow-wrap:anywhere}}
thead{{background:#e7f0f4}}
td.neg{{color:#a33f30;font-weight:600}}td.pos{{color:#196376;font-weight:600}}
td.missing{{color:#7b8c94}}
td.track{{position:relative;min-width:10rem;background:linear-gradient(90deg,transparent 49.7%,#6f8794 49.7% 50.3%,transparent 50.3%)}}
.track span{{position:absolute;height:.65rem;top:.75rem}}
ul{{margin:.4rem 0 .6rem 1.25rem}}li{{margin:.25rem 0}}
.meta-tag{{display:inline-block;background:#e7f0f4;color:#12384a;padding:.12rem .5rem;border-radius:4px;margin-right:.4rem;font-size:.86rem}}
</style></head><body>
<header>
<h1>{html.escape(title_text)}</h1>
<p>模式：{html.escape(data['mode_label'])}（{html.escape(data['mode'])}） ｜ 对比方向：{html.escape(conc['direction_label'])} ｜ 数据范围：{html.escape(data['detail_scope'])}</p>
<p>仅用于授权项目内本地单轮观察研究；技术检验明细与逐期过程表见 Excel 附录。</p>
</header>
<p class="links"><a href="report.xlsx">Excel 完整报告（含技术检验与过程附录）</a><a href="report.json">JSON 对账文件</a><a href="summary.csv">五段摘要 CSV</a><a href="tables.csv">表索引 CSV</a></p>
""")

        # 一、结论
        ans_cls = "answer"
        if conc["verdict"] in {"failed", "negative", "negative_insufficient_sample"}:
            ans_cls += " negative"
        elif conc["verdict"] in {"no_result", "insufficient_sample", "mixed"}:
            ans_cls += " insufficient"
        stream.write(f'<section id="sec-conclusion"><h2>{html.escape(conc["title"])}</h2>')
        stream.write(f"<p><strong>研究问题：</strong>{html.escape(conc['question'])}</p>")
        stream.write(f'<div class="{ans_cls}">{html.escape(conc["direct_answer"])}</div>')
        stream.write(
            f'<p><span class="meta-tag">状态：{html.escape(str(conc["status"]))}</span>'
            f'<span class="meta-tag">判定：{html.escape(str(conc["verdict"]))}</span>'
            f'<span class="meta-tag">对比方向：{html.escape(conc["direction_label"])}</span></p>'
        )
        if conc["key_points"]:
            stream.write("<ul>" + "".join(f"<li>{html.escape(p)}</li>" for p in conc["key_points"]) + "</ul>")
        stream.write(_html_records_table(
            ["持有期(日)", "对比方向", "计划信号日", "同日有效日", "左组同日均值", "右组同日均值", "主对照差异", "胜率", "最差单期", "匹配对照", "检验状态"],
            [
                [
                    r["horizon"], r["direction"], r["signal_dates"], r["valid_dates"],
                    r["left_mean_return"], r["right_mean_return"], r["mean_return"],
                    r["win_rate"], r["worst_date_return"], r["matched_mean_return"],
                    _STAT_STATUS_LABELS.get(r["stat_status"], r["stat_status"]),
                ]
                for r in conc["horizon_answers"]
            ],
            ["int", "text", "int", "int", "pct", "pct", "pct", "rate", "pct", "pct", "text"],
        ))
        stream.write("</section>")

        # 二、条件
        stream.write(f'<section id="sec-conditions"><h2>{html.escape(cond["title"])}</h2>')
        scope_rows = [
            ["研究模式", f"{scope['mode_label']} ({scope['mode']})"],
            ["对比方向", scope["direction_label"]],
            ["研究区间", f"{scope.get('start') or '—'} 至 {scope.get('end') or '—'}（截至日 as_of：{scope.get('as_of') or '—'}）"],
            ["频率与持有期", f"频率：{scope.get('frequency') or '—'}；持有期（交易日）：{scope.get('horizons') if scope.get('horizons') is not None else '—'}"],
            ["同口径对齐", f"同池={scope.get('same_pool')}，同日期={scope.get('same_dates')}，同期限={scope.get('same_horizons')}，执行={scope.get('execution')}，计划信号日={_int_text(scope.get('signal_dates'))}"],
            ["组合方式 (combine)", scope.get("combine")],
            ["收益截断 (return_clip)", json.dumps(scope["return_clip"], ensure_ascii=False) if scope.get("return_clip") is not None else None],
            ["行业市值匹配", json.dumps(scope["matching"], ensure_ascii=False) if scope.get("matching") is not None else "未启用"],
            ["事件去重敏感性", json.dumps(scope["dedup"], ensure_ascii=False) if scope.get("dedup") is not None else "未启用"],
            ["披露时点口径", scope["disclosure_rule"]],
            ["单轮研究护栏", "单轮观察研究；禁止自动扩题、多阈值扫描、换因子/换池、训练优化与回测"],
        ]
        stream.write(_html_records_table(["项目", "设置与口径"], scope_rows, ["text", "text"]))
        stream.write("<h3>条件定义</h3>")
        stream.write(_html_records_table(
            ["条件", "类型", "指标", "变换", "回看(日)", "排序方向", "比较符", "阈值", "最大滞后(天)", "说明"],
            [
                [
                    c["name"], c["source_type"], c["indicator"], c["transform"],
                    c["lookback"], c["rank_direction"], c["op"],
                    json.dumps(c["threshold"], ensure_ascii=False) if c["threshold"] is not None else None,
                    c["max_age_days"], c["description"],
                ]
                for c in cond["condition_rows"]
            ],
            ["text", "text", "text", "text", "int", "text", "text", "text", "int", "text"],
        ))
        stream.write("</section>")

        # 三、核心结果
        stream.write(f'<section id="sec-core"><h2>{html.escape(core["title"])}</h2>')
        stream.write("<h3>多期限同口径收益、胜率与风险</h3>")
        stream.write(_bar_chart_html(
            f"多期限主对照差异（{core['direction_label']}）",
            [(f"{r['horizon']}日", r["mean_return"]) for r in core["horizon_results"]],
        ))
        stream.write(_html_records_table(
            [
                "持有期(日)", "对比方向", "计划日", "同日有效日", "左组同日均值", "右组同日均值",
                "主对照差异", "中位数", "胜率", "日期标准差", "最差单期", "最好单期",
                "5%分位", "平均最大不利波动", "最差最大不利波动", "对照分母数", "对照有效数", "匹配对照均值", "检验状态",
            ],
            [
                [
                    r["horizon"], r["direction"], r["signal_dates"], r["valid_dates"],
                    r["left_mean_return"], r["right_mean_return"], r["mean_return"],
                    r["median_return"], r["win_rate"], r["date_sd"], r["worst_date_return"],
                    r["best_date_return"], r["p05_date_return"], r["mean_max_adverse_change"],
                    r["worst_max_adverse_change"], r["contrast_denominator_n"], r["contrast_valid_n"],
                    r["matched_mean_return"], r["stat_status_label"],
                ]
                for r in core["horizon_results"]
            ],
            [
                "int", "text", "int", "int", "pct", "pct",
                "pct", "pct", "rate", "pct", "pct", "pct",
                "pct", "pct", "pct", "int", "int", "pct", "text",
            ],
        ))
        stream.write("<h3>有效样本与条件收窄影响</h3>")
        stream.write(_html_records_table(
            [
                "持有期(日)", "分组阶段", "计划日", "有效日", "零入选日", "合格股票数",
                "条件缺失数", "入选样本数", "有效样本数", "未成熟数", "缺价数",
                "平均单期入选", "最小单期入选", "相对池入选率", "相对基准留存率", "收窄缩减率", "全有效日均值",
            ],
            [
                [
                    r["horizon"], r["stage_label"], r["signal_dates"], r["valid_dates"],
                    r["zero_member_dates"], r["eligible_n"], r["condition_missing_n"],
                    r["member_n"], r["valid_n"], r["immature_n"], r["missing_price_n"],
                    r["avg_member_n"], r["min_member_n"], r["pool_pass_rate"],
                    r["base_retention_rate"], r["narrowing_drop_rate"], r["cohort_mean_return"],
                ]
                for r in core["narrowing_impact"]
            ],
            [
                "int", "text", "int", "int", "int", "int",
                "int", "int", "int", "int", "int",
                "num", "int", "rate", "rate", "rate", "pct",
            ],
        ))
        if core["supplementary_contrasts"]:
            stream.write("<h3>辅助对照与拆解</h3>")
            stream.write(_html_records_table(
                ["持有期(日)", "对照", "说明", "计划日", "有效日", "分母样本数", "有效样本数", "均值", "胜率", "最差单期", "最好单期"],
                [
                    [
                        r["horizon"], r["contrast"], r["contrast_label"], r["signal_dates"],
                        r["valid_dates"], r["denominator_n"], r["valid_n"], r["mean_return"],
                        r["win_rate"], r["worst_date_return"], r["best_date_return"],
                    ]
                    for r in core["supplementary_contrasts"]
                ],
                ["int", "text", "text", "int", "int", "int", "int", "pct", "rate", "pct", "pct"],
            ))
        stream.write("</section>")

        # 四、稳定性
        stream.write(f'<section id="sec-stability"><h2>{html.escape(stab["title"])}</h2>')
        stream.write(f"<p><strong>多期限一致性：</strong>{html.escape(stab['multi_horizon_consistency']['summary_text'])}</p>")
        primary_annual = [r for r in stab["annual_results"] if r["is_primary"]]
        if primary_annual:
            stream.write(_bar_chart_html(
                "年度主对照差异",
                [(f"{r['year']}年·{r['horizon']}日", r["mean_return"]) for r in primary_annual[:20]],
            ))
        stream.write("<h3>年度对照表现</h3>")
        stream.write(_html_records_table(
            ["年度", "持有期(日)", "对照", "主对照", "计划日", "有效日", "分母数", "有效数", "差异均值"],
            [
                [
                    r["year"], r["horizon"], r["contrast_label"], r["is_primary"],
                    r["signal_dates"], r["valid_dates"], r["denominator_n"], r["valid_n"], r["mean_return"],
                ]
                for r in stab["annual_results"][:60]
            ],
            ["int", "int", "text", "bool", "int", "int", "int", "int", "pct"],
        ))
        if stab["window_stability"]:
            stream.write("<h3>滚动窗口与年度稳定性</h3>")
            stream.write(_html_records_table(
                ["持有期(日)", "目标", "有效日", "完整窗口数", "正窗口占比", "最差窗口均值", "去一窗口下界", "去一窗口上界", "覆盖年数", "正年度占比", "最差年度收益"],
                [
                    [
                        r["horizon"], r["target"], r["valid_dates"], r["complete_windows"],
                        r["positive_window_share"], r["worst_window_mean"],
                        r["leave_one_window_out_low"], r["leave_one_window_out_high"],
                        r["years"], r["positive_year_share"], r["worst_year_return"],
                    ]
                    for r in stab["window_stability"]
                ],
                ["int", "text", "int", "int", "rate", "pct", "pct", "pct", "int", "rate", "pct"],
            ))
        if stab["dedup_sensitivity"]:
            stream.write("<h3>事件去重敏感性</h3>")
            stream.write(_html_records_table(
                ["去重模式", "持有期(日)", "对照", "原事件数", "保留事件数", "留存率", "原均值", "去重均值", "均值差", "方向一致"],
                [
                    [
                        r["dedup_mode"], r["horizon"], r["contrast"], r["raw_event_n"],
                        r["retained_event_n"], r["retention_rate"], r["raw_mean_return"],
                        r["dedup_mean_return"], r["mean_return_delta"], r["sign_consistent"],
                    ]
                    for r in stab["dedup_sensitivity"]
                ],
                ["text", "int", "text", "int", "int", "rate", "pct", "pct", "pct", "bool"],
            ))
        stream.write("</section>")

        # 五、限制
        stream.write(f'<section id="sec-limitations"><h2>{html.escape(lim["title"])}</h2>')
        dt = lim["disclosure_timing"]
        stream.write(
            f"<h3>披露时点与防泄漏口径</h3><p>{html.escape(dt['statement'])}</p>"
            f"<p>截至日 (as_of)：{html.escape(dt['as_of'] or '—')} ｜ 执行口径：{html.escape(dt['execution'] or '—')} ｜ "
            f"条件/披露缺失累计观测：{_int_text(dt['condition_missing_total'])}</p>"
        )
        stream.write("<h3>负结果披露</h3>")
        if lim["negative_results"]:
            stream.write("<ul>" + "".join(f"<li>{html.escape(item['detail'])}</li>" for item in lim["negative_results"]) + "</ul>")
        else:
            stream.write("<p>本次有效结果中未观察到主对照、年度或滚动窗口负均值；若存在单期亏损，请结合核心结果最差单期指标审阅。</p>")

        stream.write("<h3>样本不足、未成熟与缺失数据</h3>")
        if lim["insufficient_sample"]:
            stream.write(_html_records_table(
                ["持有期(日)", "计划日", "有效日", "检验状态", "零入选日", "最小单期样本", "未成熟数", "缺价数", "条件缺失数", "限制说明"],
                [
                    [
                        r["horizon"], r["signal_dates"], r["valid_dates"],
                        _STAT_STATUS_LABELS.get(r["stat_status"], r["stat_status"]),
                        r["zero_member_dates"], r["min_member_n"], r["immature_n"],
                        r["missing_price_n"], r["condition_missing_n"], "；".join(r["reasons"]),
                    ]
                    for r in lim["insufficient_sample"]
                ],
                ["int", "int", "int", "text", "int", "int", "int", "int", "int", "text"],
            ))
        else:
            stream.write("<p>各有效期限均未触发样本不足、零入选或未成熟预警。</p>")

        if lim["risk_flags"]:
            stream.write("<h3>结构化风险标记</h3>")
            stream.write(_html_records_table(
                ["标记", "级别", "持有期(日)", "指标", "数值", "说明"],
                [[f["flag_id"], f["severity"], f["horizon"], f["metric"], f["value"], f["message"]] for f in lim["risk_flags"]],
                ["text", "text", "int", "text", "text", "text"],
            ))
        if lim["warnings"]:
            stream.write("<h3>引擎与数据警告</h3><ul>" + "".join(f"<li>{html.escape(w)}</li>" for w in lim["warnings"]) + "</ul>")
        stream.write("<h3>方法边界与缺项说明</h3><ul>" + "".join(f"<li>{html.escape(n)}</li>" for n in lim["method_limitations"]) + "</ul>")
        stream.write("</section>")

        # 附录导航
        stream.write('<section id="sec-appendix"><h2>附录导航（技术检验与过程明细）</h2>')
        stream.write(
            "<p>日期级 HAC 标准误、置信区间、p 值、Holm 校正 p 值、配对诊断及逐期过程明细已归档至 "
            '<a href="report.xlsx">report.xlsx</a>（工作表：<code>附录_技术检验</code>、<code>附录_表索引</code> 及各 <code>附录_TNNN</code>）与下列 CSV 文件。</p>'
        )
        idx_rows = [
            [
                t["name"], t["placement_label"], t["csv"], t["sheet"],
                t["row_count"], t["redacted_columns"], t["missing_cells"],
            ]
            for t in data["tables"]
        ]
        stream.write(_html_records_table(
            ["表名", "归属", "CSV 文件", "Excel 工作表", "原始行数", "脱敏列数", "可见缺失单元格"],
            idx_rows,
            ["text", "text", "text", "text", "int", "int", "int"],
        ))
        stream.write("</section></body></html>")


def _write_idea_excel(path, data):
    from xlsxwriter import Workbook
    from .reporting import _write_csv_and_sheet, _write_sheet
    from .reporting_xlsx import can_stream_appendix, publish_appendices

    sec = data["sections"]
    conc = sec["conclusion"]
    cond = sec["conditions"]
    core = sec["core_results"]
    stab = sec["stability"]
    lim = sec["limitations"]
    scope = cond["study_scope"]

    options = {
        "constant_memory": True,
        "strings_to_formulas": False, "strings_to_urls": False,
    }
    streamed = {}
    workbook_path = path.with_suffix(".template.xlsx") if any(map(can_stream_appendix, data["tables"])) else path
    with tempfile.TemporaryDirectory(prefix=".workbook-", dir=path.parent) as workbook_tmp, Workbook(
        str(workbook_path), {**options, "tmpdir": workbook_tmp},
    ) as workbook:
        # 1. 一_结论
        conc_rows = [
            ("项目", "内容"),
            ("报告类型", data["report_kind"]),
            ("研究模式", f"{data['mode_label']} ({data['mode']})"),
            ("数据范围", data["detail_scope"]),
            ("研究问题", conc["question"]),
            ("运行状态", conc["status"]),
            ("结论判定", conc["verdict"]),
            ("对比方向", conc["direction_label"]),
            ("直接回答", conc["direct_answer"]),
        ]
        for idx, pt in enumerate(conc["key_points"], 1):
            conc_rows.append((f"核心要点_{idx}", pt))
        conc_rows.append(())
        conc_rows.append((
            "持有期(日)", "对比方向", "计划信号日", "同日有效日", "左组同日均值", "右组同日均值",
            "主对照差异", "胜率", "最差单期", "匹配对照均值", "条件收窄留存率", "检验状态", "是否显著",
        ))
        for r in conc["horizon_answers"]:
            conc_rows.append((
                r["horizon"], r["direction"], r["signal_dates"], r["valid_dates"],
                r["left_mean_return"], r["right_mean_return"], r["mean_return"],
                r["win_rate"], r["worst_date_return"], r["matched_mean_return"],
                r["narrowing_retention_rate"], r["stat_status"], r["significant"],
            ))
        _write_sheet(workbook.add_worksheet("一_结论"), conc_rows)

        # 2. 二_条件
        cond_rows = [
            ("口径项", "设置"),
            ("模式", f"{scope['mode_label']} ({scope['mode']})"),
            ("研究标识", scope.get("idea_id")),
            ("研究标题", scope.get("title")),
            ("主对照", scope.get("primary_contrast")),
            ("对比方向", scope.get("direction_label")),
            ("截至日 (as_of)", scope.get("as_of")),
            ("起始日 (start)", scope.get("start")),
            ("结束日 (end)", scope.get("end")),
            ("信号频率", scope.get("frequency")),
            ("持有期列表", scope.get("horizons")),
            ("组合方式 (combine)", scope.get("combine")),
            ("执行口径", scope.get("execution")),
            ("同池对齐", scope.get("same_pool")),
            ("同日期对齐", scope.get("same_dates")),
            ("同期限对齐", scope.get("same_horizons")),
            ("计划信号日数", scope.get("signal_dates")),
            ("收益截断", scope.get("return_clip")),
            ("行业市值匹配", scope.get("matching")),
            ("事件去重", scope.get("dedup")),
            ("披露时点口径", scope.get("disclosure_rule")),
            ("单轮研究护栏", scope.get("guardrails")),
            (),
            ("条件", "类型", "指标", "变换", "回看(日)", "排序方向", "比较符", "阈值", "最大滞后(天)", "说明"),
        ]
        for c in cond["condition_rows"]:
            cond_rows.append((
                c["name"], c["source_type"], c["indicator"], c["transform"],
                c["lookback"], c["rank_direction"], c["op"], c["threshold"],
                c["max_age_days"], c["description"],
            ))
        _write_sheet(workbook.add_worksheet("二_条件"), cond_rows)

        # 3. 三_核心结果
        core_rows = [
            ("三、核心结果 — 多期限同口径收益、胜率与风险",),
            (
                "持有期(日)", "主对照", "对比方向", "计划信号日", "同日有效日",
                "左组同日均值", "右组同日均值", "主对照差异", "中位数", "胜率",
                "日期标准差", "最差单期", "最好单期", "5%分位", "平均最大不利波动",
                "最差最大不利波动", "对照分母数", "对照有效数", "相对池入选率",
                "条件收窄留存率", "条件收窄缩减率", "零入选日", "匹配对照均值", "检验状态", "是否显著",
            ),
        ]
        for r in core["horizon_results"]:
            core_rows.append((
                r["horizon"], r["primary_contrast"], r["direction"], r["signal_dates"], r["valid_dates"],
                r["left_mean_return"], r["right_mean_return"], r["mean_return"], r["median_return"], r["win_rate"],
                r["date_sd"], r["worst_date_return"], r["best_date_return"], r["p05_date_return"],
                r["mean_max_adverse_change"], r["worst_max_adverse_change"],
                r["contrast_denominator_n"], r["contrast_valid_n"], r["pool_pass_rate"],
                r["narrowing_retention_rate"], r["narrowing_drop_rate"], r["zero_member_dates"],
                r["matched_mean_return"], r["stat_status"], r["significant"],
            ))
        core_rows.append(())
        core_rows.append(("有效样本与条件收窄影响",))
        core_rows.append((
            "持有期(日)", "分组", "阶段说明", "计划日", "有效日", "零入选日",
            "合格股票数", "条件缺失数", "入选样本数", "有效样本数", "未成熟数", "缺价数",
            "平均单期入选", "最小单期入选", "相对池入选率", "相对基准留存率", "收窄缩减率",
            "有效收益占比", "条件缺失率", "全有效日均值",
        ))
        for r in core["narrowing_impact"]:
            core_rows.append((
                r["horizon"], r["cohort"], r["stage_label"], r["signal_dates"], r["valid_dates"],
                r["zero_member_dates"], r["eligible_n"], r["condition_missing_n"],
                r["member_n"], r["valid_n"], r["immature_n"], r["missing_price_n"],
                r["avg_member_n"], r["min_member_n"], r["pool_pass_rate"],
                r["base_retention_rate"], r["narrowing_drop_rate"],
                r["valid_return_rate"], r["condition_missing_rate"], r["cohort_mean_return"],
            ))
        if core["supplementary_contrasts"]:
            core_rows.append(())
            core_rows.append(("辅助对照与拆解",))
            core_rows.append(("持有期(日)", "对照", "说明", "计划日", "有效日", "分母数", "有效数", "均值", "胜率", "最差单期", "最好单期"))
            for r in core["supplementary_contrasts"]:
                core_rows.append((
                    r["horizon"], r["contrast"], r["contrast_label"], r["signal_dates"],
                    r["valid_dates"], r["denominator_n"], r["valid_n"], r["mean_return"],
                    r["win_rate"], r["worst_date_return"], r["best_date_return"],
                ))
        _write_sheet(workbook.add_worksheet("三_核心结果"), core_rows)

        # 4. 四_稳定性
        stab_rows = [
            ("多期限一致性", stab["multi_horizon_consistency"]["summary_text"]),
            ("多期限方向一致", stab["multi_horizon_consistency"]["direction_consistent"]),
            (),
            ("年度对照表现",),
            ("年度", "持有期(日)", "对照", "说明", "主对照", "计划日", "有效日", "分母数", "有效数", "差异均值"),
        ]
        for r in stab["annual_results"]:
            stab_rows.append((
                r["year"], r["horizon"], r["contrast"], r["contrast_label"], r["is_primary"],
                r["signal_dates"], r["valid_dates"], r["denominator_n"], r["valid_n"], r["mean_return"],
            ))
        if stab["window_stability"]:
            stab_rows.append(())
            stab_rows.append(("滚动窗口与年度稳定性",))
            stab_rows.append((
                "持有期(日)", "目标", "有效日", "完整窗口数", "正窗口占比", "最差窗口均值",
                "去一窗口下界", "去一窗口上界", "覆盖年数", "正年度占比", "最差年度收益",
            ))
            for r in stab["window_stability"]:
                stab_rows.append((
                    r["horizon"], r["target"], r["valid_dates"], r["complete_windows"],
                    r["positive_window_share"], r["worst_window_mean"],
                    r["leave_one_window_out_low"], r["leave_one_window_out_high"],
                    r["years"], r["positive_year_share"], r["worst_year_return"],
                ))
        if stab["dedup_sensitivity"]:
            stab_rows.append(())
            stab_rows.append(("事件去重敏感性",))
            stab_rows.append((
                "去重模式", "持有期(日)", "对照", "原事件数", "保留事件数", "抑制事件数",
                "留存率", "原有效日", "去重有效日", "原均值", "去重均值", "均值差", "方向一致",
            ))
            for r in stab["dedup_sensitivity"]:
                stab_rows.append((
                    r["dedup_mode"], r["horizon"], r["contrast"], r["raw_event_n"],
                    r["retained_event_n"], r["suppressed_event_n"], r["retention_rate"],
                    r["raw_valid_dates"], r["dedup_valid_dates"], r["raw_mean_return"],
                    r["dedup_mean_return"], r["mean_return_delta"], r["sign_consistent"],
                ))
        _write_sheet(workbook.add_worksheet("四_稳定性"), stab_rows)

        # 5. 五_限制
        dt = lim["disclosure_timing"]
        lim_rows = [
            ("类别", "项", "说明或数值"),
            ("披露时点", "声明", dt["statement"]),
            ("披露时点", "截至日 (as_of)", dt["as_of"]),
            ("披露时点", "执行口径", dt["execution"]),
            ("披露时点", "条件/披露缺失累计观测", dt["condition_missing_total"]),
        ]
        for w in dt["related_warnings"]:
            lim_rows.append(("披露时点", "相关警告", w))
        if lim["negative_results"]:
            for item in lim["negative_results"]:
                lim_rows.append(("负结果", f"{item['scope']}/H{item['horizon']}/{item['metric']}", item["detail"]))
        else:
            lim_rows.append(("负结果", "汇总", "有效主对照、年度与滚动窗口未见负均值"))
        if lim["insufficient_sample"]:
            for item in lim["insufficient_sample"]:
                lim_rows.append(("样本不足", f"H{item['horizon']}", "；".join(item["reasons"])))
        else:
            lim_rows.append(("样本不足", "汇总", "未触发样本不足、零入选或未成熟预警"))
        for flag in lim["risk_flags"]:
            lim_rows.append(("风险标记", f"[{flag.get('severity')}] {flag.get('flag_id')}", flag.get("message")))
        for warning in lim["warnings"]:
            lim_rows.append(("警告", "引擎警告", warning))
        for note in lim["method_limitations"]:
            lim_rows.append(("方法限制", "口径说明", note))
        _write_sheet(workbook.add_worksheet("五_限制"), lim_rows)

        # 6. 附录_技术检验
        tables_by_name = {t["name"]: t for t in data["tables"]}
        tech_rows = [("附录：技术检验（日期级 HAC + Holm 校正统计推断）",)]
        stats_tbl = tables_by_name.get("statistics")
        if stats_tbl and stats_tbl["columns"]:
            tech_rows.append(tuple(stats_tbl["columns"]))
            tech_rows.extend(tuple(r) for r in stats_tbl["rows"])
        else:
            tech_rows.append(("本次运行未生成 statistics 技术检验明细表。",))
        match_diag = tables_by_name.get("matching_diagnostics")
        if match_diag and match_diag["columns"]:
            tech_rows.append(())
            tech_rows.append(("附录：行业市值匹配过程诊断",))
            tech_rows.append(tuple(match_diag["columns"]))
            tech_rows.extend(tuple(r) for r in match_diag["rows"])
        _write_sheet(workbook.add_worksheet("附录_技术检验"), tech_rows)

        # 7. 附录_表索引
        _write_sheet(workbook.add_worksheet("附录_表索引"), _idea_index_rows(data["tables"]))

        # 8. 附录_T001..TNNN (raw engine tables)
        for table in data["tables"]:
            sheet = workbook.add_worksheet(table["sheet"])
            if can_stream_appendix(table):
                index = len(workbook.worksheets())
                streamed[f"xl/worksheets/sheet{index}.xml"] = table
            else:
                _write_csv_and_sheet(path.parent / table["csv"], sheet, table)

        # 9. 附录_图表 (native Excel column charts for multi-horizon & annual primary contrast)
        mh_points = [
            (f"{r['horizon']}日", r["mean_return"])
            for r in core["horizon_results"]
            if _finite_float(r["mean_return"]) is not None
        ]
        ann_points = [
            (f"{r['year']}-H{r['horizon']}", r["mean_return"])
            for r in stab["annual_results"]
            if r["is_primary"] and _finite_float(r["mean_return"]) is not None
        ][:20]
        if mh_points or ann_points:
            chart_sheet = workbook.add_worksheet("附录_图表")
            chart_rows = []
            mh_start = None
            if mh_points:
                mh_start = len(chart_rows)
                chart_rows.append(("持有期", "主对照差异均值"))
                chart_rows.extend(mh_points)
                chart_rows.append(())
            ann_start = None
            if ann_points:
                ann_start = len(chart_rows)
                chart_rows.append(("年度_期限", "年度主对照差异均值"))
                chart_rows.extend(ann_points)
            _write_sheet(chart_sheet, chart_rows)
            if mh_points and mh_start is not None:
                chart = workbook.add_chart({"type": "column"})
                chart.set_title({"name": f"多期限主对照差异 · {core['direction_label']}"})
                chart.add_series({
                    "values": ["附录_图表", mh_start + 1, 1, mh_start + len(mh_points), 1],
                    "categories": ["附录_图表", mh_start + 1, 0, mh_start + len(mh_points), 0],
                    "values_data": [format(value, ".16g") for _, value in mh_points],
                    "categories_data": [label for label, _ in mh_points],
                    "invert_if_negative": True,
                })
                chart_sheet.insert_chart("D2", chart)
            if ann_points and ann_start is not None:
                chart2 = workbook.add_chart({"type": "column"})
                chart2.set_title({"name": "年度主对照差异"})
                chart2.add_series({
                    "values": ["附录_图表", ann_start + 1, 1, ann_start + len(ann_points), 1],
                    "categories": ["附录_图表", ann_start + 1, 0, ann_start + len(ann_points), 0],
                    "values_data": [format(value, ".16g") for _, value in ann_points],
                    "categories_data": [label for label, _ in ann_points],
                    "invert_if_negative": True,
                })
                chart_sheet.insert_chart("D18", chart2)
    if streamed:
        publish_appendices(workbook_path, path, streamed)


def write_idea_report(result, output_dir, *, include_securities=False):
    """Write 5-section idea verification report across JSON, CSV, HTML, and XLSX."""
    from .reporting import _write_csv, write_report_json

    output = Path(output_dir)
    if output.exists() or output.is_symlink():
        raise FileExistsError("报告目录已存在，请使用新名称")
    if not output.parent.is_dir():
        raise ValueError("报告的上级目录必须已存在")

    with tempfile.TemporaryDirectory(prefix=".quant-lab-report-", dir=output.parent) as directory:
        staging = Path(directory)
        incomplete = staging / ".xyquant.partial"
        incomplete.touch()
        with tempfile.TemporaryDirectory(prefix=".rows-", dir=staging) as spool:
            data = _build_projection(result, include_securities, Path(spool))
            write_report_json(staging, data)
            _write_csv(staging / "summary.csv", _idea_summary_csv_rows(data))
            _write_csv(staging / "tables.csv", _idea_index_rows(data["tables"]))
            _write_idea_html(staging / "report.html", data)
            _write_idea_excel(staging / "report.xlsx", data)
        incomplete.unlink()
        staging.rename(output)
    return output
