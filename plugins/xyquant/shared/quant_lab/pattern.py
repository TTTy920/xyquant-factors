"""Profile a shortlist or learn time-separated cross-sectional scoring rules."""

import math

import pandas as pd

from .pattern_data import (
    day,
    factor_ids,
    future_labels,
    preference_labels,
    same_pool_features,
)
from .pattern_model import apply_rule, evaluate, factor_metrics, fit_rules


RULE_TYPE = "quant_lab.pattern_score.v1"
OBJECTIVES = {
    "profile": "shortlist_profile",
    "recommendations": "selection_preference",
    "target_event": "future_return_event",
}
QUANTILE_COLUMNS = ["phase", "factor", "quantile", "dates", "rows", "mean_date_positive_rate"]
EVALUATION_COLUMNS = [
    "phase", "kind", "labeled_rows", "scored_labeled_rows", "matched_dates", "mean_date_auc",
]


def _integer(value, name, minimum, maximum=None):
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        raise ValueError(f"{name} must be an integer in [{minimum}, {maximum or 'unbounded'}]")
    return value


def _number(value, name):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _start(spec, end):
    start = day(spec["start"], "start") if "start" in spec else None
    if start is not None and start > end:
        raise ValueError("start must be on or before the first period end")
    return start


def _outcome(objective, spec):
    if objective != "future_return_event":
        return {}
    return {
        "horizon": _integer(spec.get("horizon"), "horizon", 1),
        "return_threshold": _number(spec.get("return_threshold"), "return_threshold"),
    }


def _phase_data(inputs, start, end, ids, outcome, *, features_only=False, selection_mode="recommendations"):
    calendar, raw, ranks, selections = same_pool_features(
        inputs, start, end, ids, selection_mode=None if features_only or outcome else selection_mode
    )
    if features_only:
        return raw, ranks, None
    if outcome:
        labels = future_labels(
            inputs, calendar, ranks.index, start, end, outcome["horizon"], outcome["return_threshold"]
        )
    else:
        labels = preference_labels(ranks.index, selections)
    return raw, ranks, labels


def learn_patterns(spec, inputs):
    """Fit on train only, optionally assess on a later validation slice."""
    as_of = day(spec.get("as_of"), "as_of")
    mode = spec.get("mode")
    if not isinstance(mode, str) or mode not in OBJECTIVES:
        raise ValueError("mode must be profile, recommendations, or target_event")
    ids = factor_ids(spec.get("factor_ids"))
    objective = OBJECTIVES[mode]
    outcome = _outcome(objective, spec)
    buckets = _integer(spec.get("quantiles", 5), "quantiles", 2, 100)
    if mode == "profile":
        spec = {key: spec[key] for key in ("as_of", "start") if key in spec}
    export_kind = spec.get("export_kind", "l2_logistic")
    if export_kind not in ("l2_logistic", "factor_threshold"):
        raise ValueError("export_kind must be l2_logistic or factor_threshold")
    train_end = day(spec["train_end"], "train_end") if "train_end" in spec else None
    validation_start = (
        day(spec["validation_start"], "validation_start") if "validation_start" in spec else None
    )
    validation_end = day(spec["validation_end"], "validation_end") if "validation_end" in spec else as_of
    training = train_end is not None
    if training and train_end > as_of:
        raise ValueError("train_end must be on or before as_of")
    if validation_start is not None and (
        not training or not train_end < validation_start <= validation_end <= as_of
    ):
        raise ValueError("require train_end < validation_start <= validation_end <= as_of")
    if "validation_end" in spec and validation_start is None:
        raise ValueError("validation_end requires validation_start")

    end = train_end if training else as_of
    start = _start(spec, end)
    phase = "train" if training else "descriptive"
    raw, ranks, labels = _phase_data(inputs, start, end, ids, outcome, selection_mode=mode)
    stats, quantiles = factor_metrics(raw, ranks, labels["label"], phase, buckets)
    label_tables = [labels.assign(phase=phase).reset_index()]
    rules = []
    fit_counts = None
    metrics = []
    warnings = []
    if objective == "selection_preference":
        warnings.append("Selection labels measure reproduction of historical recommendations, not returns.")
    if outcome:
        warnings.append("Target returns use next-session close and a calendar-matched exit, with no costs or fill assumptions.")
        warnings.append("Adjusted prices must come from a consistent snapshot; only valid listed entry and exit prices are used.")

    if training:
        l2 = _number(spec.get("l2", 0.1), "l2")
        if l2 <= 0.0:
            raise ValueError("l2 must be positive")
        rules, fit_counts = fit_rules(
            ranks, labels["label"],
            base={"rule_type": RULE_TYPE, "objective": objective,
                  "trained_through": spec["train_end"], **outcome},
            l2=l2,
            min_class_rows=_integer(spec.get("min_class_rows", 20), "min_class_rows", 5),
            min_matched_dates=_integer(spec.get("min_matched_dates", 5), "min_matched_dates", 3),
        )
        if rules:
            metrics.extend(evaluate(ranks, labels["label"], rules, phase))
        else:
            warnings.append("Insufficient matched complete-case training observations; descriptive results only.")
        if validation_start is None:
            warnings.append("No later validation interval was supplied.")
    elif mode != "profile":
        warnings.append("No training cutoff was supplied; descriptive results only.")

    if validation_start is not None:
        val_raw, val_ranks, val_labels = _phase_data(inputs, validation_start, validation_end, ids, outcome)
        later_stats, later_quantiles = factor_metrics(
            val_raw, val_ranks, val_labels["label"], "validation", buckets
        )
        stats.extend(later_stats)
        quantiles.extend(later_quantiles)
        metrics.extend(evaluate(val_ranks, val_labels["label"], rules, "validation"))
        label_tables.append(val_labels.assign(phase="validation").reset_index())

    tables = {
        "factor_statistics": pd.DataFrame(stats),
        "quantiles": pd.DataFrame(quantiles, columns=QUANTILE_COLUMNS),
        "labels": pd.concat(label_tables, ignore_index=True),
        "evaluation": pd.DataFrame(metrics, columns=EVALUATION_COLUMNS),
    }
    if mode == "profile":
        chosen = labels["label"].eq(1)
        tables["profile"] = pd.concat({
            "value": raw.loc[chosen].stack(future_stack=True),
            "percentile": ranks.loc[chosen].stack(future_stack=True),
        }, axis=1).reset_index()
    if not any(row["matched_dates"] for row in stats):
        warnings.append("No same-date cross section had both labeled classes and observed factor data.")
    chosen_rule = next((rule for rule in rules if rule["kind"] == export_kind), None)
    if rules and chosen_rule is None:
        warnings.append("The requested export kind did not yield a training rule to freeze.")
    return {
        "summary": {
            "mode": mode, "objective": objective, "scoring_rules": rules, "fit_counts": fit_counts,
            "train_end": spec["train_end"] if training else None,
            "validation_start": spec.get("validation_start"),
            "strategy": {"pattern_rule": chosen_rule} if chosen_rule is not None else None,
        },
        "tables": tables,
        "warnings": warnings,
    }


def _read_rule(spec):
    rule = spec.get("rule")
    if not isinstance(rule, dict) or rule.get("rule_type") != RULE_TYPE:
        raise ValueError("rule must be an exported pattern scoring rule")
    kind = rule.get("kind")
    if kind not in ("l2_logistic", "factor_threshold"):
        raise ValueError("invalid pattern rule kind")
    objective = rule.get("objective")
    if objective not in ("selection_preference", "future_return_event"):
        raise ValueError("invalid pattern rule objective")
    ids = factor_ids(rule.get("features"))
    terms = rule.get("terms")
    if not isinstance(terms, list) or any(not isinstance(term, dict) for term in terms):
        raise ValueError("invalid pattern scoring terms")
    if ids != [term.get("factor") for term in terms]:
        raise ValueError("pattern terms must correspond to the ordered feature list")
    intercept = _number(rule.get("intercept"), "intercept")
    if kind == "factor_threshold":
        if len(terms) != 1 or terms[0].get("operator") not in ("ge", "lt") or intercept != 0.0:
            raise ValueError("invalid pattern threshold rule")
        if not 0 < _number(terms[0].get("threshold"), "threshold") <= 1:
            raise ValueError("pattern threshold must be in (0, 1]")
    else:
        for term in terms:
            if not 0 < _number(term.get("mean"), "mean") <= 1:
                raise ValueError("pattern training mean must be in (0, 1]")
            if _number(term.get("scale"), "scale") <= 0:
                raise ValueError("pattern scale must be positive")
            _number(term.get("weight"), "weight")
    return rule, ids, _outcome(objective, rule)


def _replay(spec, inputs, *, features_only):
    rule, ids, outcome = _read_rule(spec)
    trained_through = day(rule.get("trained_through"), "trained_through")
    as_of = day(spec.get("as_of"), "as_of")
    after_training = trained_through + pd.Timedelta(days=1)
    start = _start(spec, as_of)
    if start is not None and start < after_training:
        raise ValueError("scoring start must be after trained_through")
    if as_of < after_training:
        raise ValueError("scoring as_of must be after trained_through")
    _, ranks, labels = _phase_data(
        inputs, start if start is not None else after_training, as_of, ids, outcome,
        features_only=features_only,
    )
    scores = apply_rule(ranks, rule)
    tables = {"scores": scores.rename("score").reset_index()}
    warnings = []
    if not features_only:
        tables["labels"] = labels.reset_index()
        tables["evaluation"] = pd.DataFrame(evaluate(ranks, labels["label"], [rule], "out_of_time"))
        if not tables["evaluation"]["matched_dates"].iloc[0]:
            warnings.append("No matched date with both classes and usable frozen scores.")
    return {
        "summary": {"objective": rule["objective"], "kind": rule["kind"],
                    "trained_through": rule["trained_through"]},
        "tables": tables, "warnings": warnings,
    }


def score_patterns(spec, inputs):
    """Apply an exported rule to later signals without loading return labels."""
    return _replay(spec, inputs, features_only=True)


def evaluate_pattern_rule(spec, inputs):
    """Evaluate an exported rule with fixed training parameters and label definition."""
    return _replay(spec, inputs, features_only=False)
