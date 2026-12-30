"""Single-date, deterministic similarity; no I/O or chronology assumptions here."""
from __future__ import annotations

from collections import Counter
from math import isfinite, sqrt
from operator import ge, gt, le, lt

import numpy as np
import pandas as pd

OPS = {"gt": gt, "ge": ge, "lt": lt, "le": le}
METHODS = {"percentile", "zscore", "cosine", "mahalanobis"}


def normalized(reference, x, percentile, convention="mid_ecdf"):
    if percentile:
        ref = np.sort(reference)
        # Midrank ECDF; out-of-pool target is evaluated on the same frozen reference.
        lo = np.searchsorted(ref, x, side="left")
        hi = np.searchsorted(ref, x, side="right")
        if convention == "endpoint_rank_pct":
            return np.where(hi > lo, (lo + hi - 1) / (2 * (len(ref) - 1)), lo / len(ref))
        return (lo + hi + ((hi > lo) if convention == "average_rank_pct" else 0)) / (2 * len(ref))
    return (x - reference.mean()) / reference.std()


def compare_day(day, frame, target, codes, rules, pool_status="ok"):
    ids = list(rules["weights"])
    all_ids = list(dict.fromkeys(ids + [c["factor"] for c in rules["conditions"]]))
    codes = sorted(set(codes))
    raw = frame.reindex(index=codes, columns=all_ids)
    base = raw.drop(index=target, errors="ignore")  # Never a candidate.
    fit = raw if rules["reference_target"] else base
    if rules["reference_complete"]:
        fit = fit.dropna(subset=ids)
    t = frame.reindex(index=[target], columns=all_ids).iloc[0]
    daily = dict(date=day, status=pool_status, pool_count=len(codes),
                 target_present=target in frame.index, fit_count=len(fit), shortlist_count=0, selected_count=0,
                 tied_at_cutoff=False, missing={f: int(raw[f].isna().sum()) for f in all_ids},
                 target_missing=[f for f in all_ids if pd.isna(t[f])], features={}, geometry={}, reasons={})
    active = []
    z = pd.DataFrame(index=base.index)
    ztarget = {}
    percentile = rules["method"] == "percentile"
    convention = rules["percentile_convention"]
    for f in ids:
        ref = fit[f].dropna().to_numpy(dtype=float)
        info = daily["features"][f] = {"fit_n": len(ref)}
        if len(ref) < rules["min_reference"]:
            info["status"] = "low_reference_coverage"
            continue
        spread = ref.std()
        if spread == 0:
            info["status"] = "constant"
            continue
        if not np.isfinite(spread):
            info["status"] = "invalid_scale"
            continue
        if rules["correlation_threshold"] is not None:
            for prior in active:
                # A target-missing dimension must not suppress an otherwise usable one.
                if pd.isna(t[prior]) or pd.isna(t[f]):
                    continue
                pairs = fit[[prior, f]].dropna()
                if len(pairs) < rules["min_reference"] or (pairs.nunique() < 2).any():
                    continue
                corr = float(pairs[prior].corr(pairs[f]))
                if abs(corr) >= rules["correlation_threshold"] - 1e-12:
                    info.update(status="correlated", retained=prior, correlation=corr, pairs=len(pairs))
                    break
            if "status" in info:
                continue
        info.update(status="target_missing" if pd.isna(t[f]) else "active")
        if not percentile:
            info.update(mean=float(ref.mean()), std=float(spread))
        active.append(f)
        have = base[f].notna()
        z[f] = np.nan
        z.loc[have, f] = normalized(ref, base.loc[have, f].to_numpy(), percentile, convention)
        ztarget[f] = None if pd.isna(t[f]) else float(normalized(ref, t[f], percentile, convention))

    if pool_status == "ok":
        daily["status"] = ("empty_pool" if not codes else
                           "target_missing" if target not in frame.index else
                           "no_usable_features" if not any(ztarget[f] is not None for f in active) else "ok")
    weight_total = sum(rules["weights"][f] for f in active)
    rows = {}
    detail = {}
    geometry_cache = {}
    evaluated_conditions = {}
    raw_values = dict(zip(base.index, base.to_numpy(dtype=float)))
    scaled_values = dict(zip(z.index, z.to_numpy(dtype=float)))
    ri = {f: i for i, f in enumerate(all_ids)}
    si = {f: i for i, f in enumerate(active)}
    for code in codes:
        row = rows[code] = dict(date=day, stock_code=code, selected=0, score=None, rank=None, reason="",
                                distance=None, coverage=None, condition_result=None, shortlisted=0, effective_features="",
                                matched_weight_sum=None, eligible_weight_sum=None, distance_weight_divisor=None,
                                cutoff_k=rules['top_k'])
        if code == target:
            row["reason"] = "self"
            continue
        values = raw_values[code]
        scaled = scaled_values[code]
        parts = detail[code] = {f: {"date": day, "stock_code": code, "factor": f,
                                   "role": "match" if f in ids else "condition",
                                   "target_value": t[f], "stock_value": values[ri[f]],
                                   "raw_difference": values[ri[f]] - t[f],
                                   "target_scaled": ztarget.get(f),
                                   "stock_scaled": scaled[si[f]] if f in si else None,
                                   "scaled_difference": None, "contribution": None,
                                   "effective_weight": None, "status": daily["features"].get(f, {}).get("status", "condition_only"),
                                   "conditions": "", "comparison_bounds": ""} for f in all_ids}
        condition_results = []
        for cond in rules["conditions"]:
            f = cond["factor"]
            bound = cond.get("value", t[f])
            status = ("missing" if pd.isna(values[ri[f]]) or pd.isna(bound) else
                      "pass" if OPS[cond["op"]](values[ri[f]], bound) else "fail")
            condition_results.append(status)
            parts[f]["conditions"] += (";" if parts[f]["conditions"] else "") + f'{cond["op"]}:{cond["rhs"]}:{status}'
            parts[f]["comparison_bounds"] += (";" if parts[f]["comparison_bounds"] else "") + (
                "missing" if pd.isna(bound) else repr(float(bound)))
        evaluated_conditions[code] = condition_results
        row["condition_result"] = ("missing" if "missing" in condition_results else
                                   "fail" if "fail" in condition_results else "pass")
        if daily["status"] != "ok":
            row["reason"] = daily["status"]
            continue
        both = []
        for f in active:
            if pd.isna(scaled[si[f]]):
                parts[f]["status"] = "stock_missing" if ztarget[f] is not None else "both_missing"
            elif ztarget[f] is not None:
                parts[f]["scaled_difference"] = float(scaled[si[f]]) - ztarget[f]
                both.append(f)
        subtotal = sum(rules["weights"][f] for f in both)
        row.update(coverage=subtotal / weight_total, effective_features="|".join(both), matched_weight_sum=subtotal,
                   eligible_weight_sum=weight_total)
        strict = rules["matching_mode"] == "complete" and (len(both) != len(active) or rules["reference_complete"] and (
            any(pd.isna(t[f]) or pd.isna(values[ri[f]]) for f in ids)))
        if strict or len(both) < rules["min_match_features"] or row["coverage"] + 1e-12 < rules["min_coverage"]:
            row["reason"] = "low_coverage"
            continue
        divisor = subtotal if rules["distance_scale"] == "normalized_weights" else 1.0
        row["distance_weight_divisor"] = divisor
        w = np.array([rules["weights"][f] / divisor for f in both])
        x = scaled[[si[f] for f in both]]
        y = np.array([ztarget[f] for f in both])
        delta = x - y
        method = rules["method"]
        if method == "cosine":
            x, y = np.sqrt(w) * x, np.sqrt(w) * y
            nx, ny = np.linalg.norm(x), np.linalg.norm(y)
            if nx <= 1e-12 or ny <= 1e-12:
                row["reason"] = "zero_target_vector" if ny <= 1e-12 else "zero_stock_vector"
                continue
            contributions = 0.5 * (x / nx - y / ny) ** 2
        elif method == "mahalanobis":
            key = tuple(both)
            if key not in geometry_cache:
                training = z.reindex(fit.index)[both]
                if target in training.index:
                    training.loc[target, both] = [ztarget[f] for f in both]
                train = training.dropna().to_numpy()
                n = len(train)
                matrix = None
                status = "insufficient_covariance_rows"
                if n >= max(rules["min_reference"], len(both) + 1):
                    cov = np.atleast_2d(np.cov(train, rowvar=False))
                    singular = np.linalg.matrix_rank(cov) < len(both)
                    status = "singular_covariance" if singular else "ok"
                    if rules["ridge"] > 0:
                        cov = cov + rules["ridge"] * np.eye(len(both))
                        status = "singular_regularized" if singular else "regularized"
                    if status != "singular_covariance":
                        try:
                            matrix = np.linalg.cholesky(cov)
                        except np.linalg.LinAlgError:
                            status = "singular_covariance"
                daily["geometry"]["|".join(key)] = {"status": status, "fit_n": n}
                geometry_cache[key] = (matrix, status)
            matrix, status = geometry_cache[key]
            if matrix is None:
                row["reason"] = status
                continue
            v = np.sqrt(w) * delta
            contributions = v * np.linalg.solve(matrix.T, np.linalg.solve(matrix, v))
        else:
            contributions = w * delta ** 2
        total = float(sum(contributions))
        if not isfinite(total):
            row["reason"] = "invalid_geometry"
            continue
        distance = max(0.0, total) if method == "cosine" else sqrt(max(0.0, total))
        row.update(distance=distance, score=1 / (1 + distance))
        for f, weight, part in zip(both, w, contributions):
            parts[f].update(effective_weight=float(weight), contribution=float(part))
        if rules["condition_stage"] == "before_top_k" and row["condition_result"] != "pass":
            row["reason"] = "condition_" + row["condition_result"]
        elif rules["max_distance"] is not None and distance > rules["max_distance"]:
            row["reason"] = "max_distance"

    ranked = sorted((code for code, row in rows.items() if not row["reason"]),
                    key=lambda code: (round(rows[code]["distance"], 12), code))
    boundary = None
    last = None
    rank = 0
    for pos, code in enumerate(ranked, 1):
        row = rows[code]
        rounded = round(row["distance"], 12)
        if last != rounded:
            rank = pos
        last = rounded
        if pos <= rules["top_k"]:
            daily["shortlist_count"] += 1
            row.update(rank=rank, shortlisted=1)
            if row["condition_result"] != "pass":
                row["reason"] = "condition_" + row["condition_result"]
            else:
                row.update(selected=1, reason="selected")
            boundary = rounded
        else:
            tied = rounded == boundary
            row.update(rank=rank, reason="top_k_tie" if tied else "top_k")
            daily["tied_at_cutoff"] |= tied
    daily["reasons"] = dict(sorted(Counter(row["reason"] for row in rows.values()).items()))
    daily["selected_count"] = daily["reasons"].get("selected", 0)
    limit = rules["max_distance"]
    distance_eligible = [code for code, row in rows.items()
                         if row["distance"] is not None and (limit is None or row["distance"] <= limit)]
    entered = ([code for code in distance_eligible if rows[code]["shortlisted"]]
               if rules["condition_stage"] == "after_top_k" else distance_eligible) if rules["conditions"] else []
    decisions = Counter(rows[code]["condition_result"] for code in entered)
    daily.update(distance_eligible_n=len(distance_eligible), condition_input_n=len(entered),
                 condition_pass_n=decisions["pass"], condition_fail_n=decisions["fail"], condition_missing_n=decisions["missing"],
                 no_filter_effect=bool(entered) and decisions["pass"] == len(entered),
                 condition_outcomes=[dict(ordinal=i + 1, **{k: n.get(k, 0) for k in ("pass", "fail", "missing")})
                                     for i, n in enumerate(Counter(evaluated_conditions[c][j] for c in entered)
                                                           for j in range(len(rules["conditions"])))])
    return rows, detail, daily
