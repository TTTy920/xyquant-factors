"""Same-date descriptive statistics and train-only estimators."""

import numpy as np
import pandas as pd


def matched_rows(labels):
    variation = labels.groupby(level="date", sort=False).transform("nunique")
    return labels.notna() & variation.eq(2)


def date_auc(scores, labels):
    labels = labels.loc[scores.notna()]
    use = matched_rows(labels)
    labels = labels.loc[use]
    dates = labels.groupby(level="date")
    positive = dates.sum()
    negative = dates.size() - positive
    ranks = scores.loc[labels.index].groupby(level="date").rank(method="average")
    positive_ranks = ranks.loc[labels.eq(1)].groupby(level="date").sum()
    return (positive_ranks - positive * (positive + 1) / 2) / (positive * negative)


def factor_metrics(raw, ranks, labels, phase, buckets):
    """Compute date-matched effects and date-weighted quantile summaries."""
    statistics = []
    quantiles = []
    for name in ranks:
        eligible = labels.notna() & ranks[name].notna()
        y = labels.loc[eligible]
        x = raw.loc[eligible, name]
        group = [y.index.get_level_values("date"), y]
        classes = x.groupby(group)
        moments = classes.agg(["count", "mean", "var"]).unstack().reindex(
            columns=pd.MultiIndex.from_product([["count", "mean", "var"], [0.0, 1.0]])
        )
        means = moments["mean"]
        counts = moments["count"]
        var = moments["var"]
        pooled_sd = np.sqrt(
            ((counts - 1) * var).sum(axis=1, min_count=2) / (counts.sum(axis=1) - 2)
        )
        std_diff = (means[1.0] - means[0.0]).div(pooled_sd.where(pooled_sd.gt(0)))
        std_diff = std_diff.where(np.isfinite(std_diff))
        auc = date_auc(ranks[name], labels)
        bucket = np.ceil(ranks.loc[eligible, name] * buckets).astype(int)
        by_date = y.groupby([y.index.get_level_values("date"), bucket]).agg(["count", "mean"])
        for number, rows in by_date.groupby(level=1):
            quantiles.append({
                "phase": phase, "factor": name, "quantile": number,
                "dates": len(rows), "rows": int(rows["count"].sum()),
                "mean_date_positive_rate": rows["mean"].mean(),
            })
        positive = y.eq(1)
        statistics.append({
            "phase": phase, "factor": name, "labeled_rows": int(labels.notna().sum()),
            "covered_rows": len(y), "positives": int(positive.sum()),
            "controls": int(y.eq(0).sum()), "matched_dates": len(auc),
            "mean_date_auc": auc.mean(), "mean_date_smd": std_diff.mean(),
            "smd_dates": int(std_diff.notna().sum()),
            "median_positive_percentile": ranks.loc[y.index[positive], name].median(),
            "median_control_percentile": ranks.loc[y.index[~positive], name].median(),
        })
    return statistics, quantiles


def _logistic(x, y, sample_weight, l2):
    """Fit an unpenalized intercept and L2-penalized coefficients with Newton steps."""
    penalty = np.full(x.shape[1], l2)
    penalty[0] = 0.0
    state = np.zeros(x.shape[1])

    def loss(coef):
        logits = x @ coef
        return sample_weight @ (np.logaddexp(0, logits) - y * logits) + (
            0.5 * penalty @ (coef ** 2)
        )

    for _ in range(100):
        logits = x @ state
        probability = np.exp(-np.logaddexp(0, -logits))
        gradient = x.T @ (sample_weight * (probability - y)) + penalty * state
        if np.max(np.abs(gradient)) <= 1e-8:
            return state
        curvature = sample_weight * probability * (1 - probability)
        hessian = (x.T * curvature) @ x + np.diag(penalty)
        update = np.linalg.solve(hessian, gradient)
        current_loss = loss(state)
        for power in range(25):
            fraction = 0.5 ** power
            candidate = state - fraction * update
            if loss(candidate) <= current_loss - 1e-4 * fraction * (gradient @ update):
                state = candidate
                break
        else:
            break
    raise ValueError("Pattern logistic optimizer did not converge")


def fit_rules(ranks, labels, *, base, l2, min_class_rows, min_matched_dates):
    complete = labels.notna() & ranks.notna().all(axis=1)
    y = labels.loc[complete]
    matched = matched_rows(y)
    comparable = y.loc[matched]
    valid_dates = comparable.index.get_level_values("date").nunique()
    valid_classes = min(int(comparable.sum()), int(comparable.eq(0).sum()))
    if base["objective"] == "selection_preference":
        # Use known zero-list dates for the fit, but never use them to satisfy
        # the minimum contemporaneous contrast required to publish a model.
        all_zero = labels.groupby(level="date").transform("max").eq(0)
        matched = matched | all_zero.loc[y.index]
    y = y.loc[matched]
    n_dates = y.index.get_level_values("date").nunique()
    counts = {"positives": int(y.sum()), "controls": int(len(y) - y.sum()), "dates": n_dates}
    if valid_dates < min_matched_dates or valid_classes < min_class_rows:
        return [], counts
    x = ranks.loc[y.index]
    weights = (1 / n_dates / y.groupby(level="date").transform("size")).to_numpy()
    means = weights @ x.to_numpy()
    centered = x.to_numpy() - means
    scales = np.sqrt(weights @ centered ** 2)
    scales[scales <= np.finfo(float).eps] = 1.0
    coef = _logistic(
        np.column_stack([np.ones(len(x)), centered / scales]), y.to_numpy(), weights, l2
    )
    logistic = dict(
        base, kind="l2_logistic", features=list(x), intercept=float(coef[0]),
        terms=[
            {"factor": name, "mean": float(mean), "scale": float(scale), "weight": float(weight)}
            for name, mean, scale, weight in zip(x, means, scales, coef[1:])
        ],
    )
    best = None
    best_auc = 0.5
    for name in x:
        for threshold in (0.2, 0.25, 0.4, 0.5, 0.6, 0.75, 0.8):
            upper_auc = date_auc(x[name].ge(threshold).astype(float), y).mean()
            for operator, auc in (("ge", upper_auc), ("lt", 1.0 - upper_auc)):
                if auc > best_auc:
                    best_auc = auc
                    best = {"factor": name, "operator": operator, "threshold": threshold}
    rules = [logistic]
    if best is not None:
        rules.append(dict(base, kind="factor_threshold", features=[best["factor"]],
                          intercept=0.0, terms=[best]))
    return rules, counts


def evaluate(ranks, labels, rules, phase):
    rows = []
    for rule in rules:
        score = apply_rule(ranks, rule)
        auc = date_auc(score, labels)
        rows.append({
            "phase": phase, "kind": rule["kind"], "labeled_rows": int(labels.notna().sum()),
            "scored_labeled_rows": int((score.notna() & labels.notna()).sum()),
            "matched_dates": len(auc), "mean_date_auc": auc.mean(),
        })
    return rows


def apply_rule(ranks, rule):
    if rule["kind"] == "factor_threshold":
        term = rule["terms"][0]
        x = ranks[term["factor"]]
        condition = x.ge(term["threshold"]) if term["operator"] == "ge" else x.lt(term["threshold"])
        return condition.astype(float).where(x.notna())

    score = pd.Series(rule["intercept"], index=ranks.index, dtype=float)
    for term in rule["terms"]:
        score += term["weight"] * (ranks[term["factor"]] - term["mean"]) / term["scale"]
    return score
