from __future__ import annotations

from collections import Counter
import math

import numpy as np
import pandas as pd


def event_indices(selected, known, dates, max_h, trigger, cooldown, overlap):
    selected, known = selected.to_numpy(), known.to_numpy()
    latched = np.zeros(selected.shape[1], dtype=bool)
    last = np.full(selected.shape[1], -10**9, dtype=int)
    result, counts = [], Counter()
    for i in dates:
        latched[known[i] & ~selected[i]] = False
        for j in np.flatnonzero(selected[i]):
            counts["raw_triggers"] += 1
            if trigger == "first" and last[j] >= 0:
                counts["suppressed_stock_repeat"] += 1
                continue
            if trigger == "edge" and latched[j]:
                counts["suppressed_continuous"] += 1
                continue
            latched[j] = True
            if i - last[j] <= cooldown:
                counts["suppressed_cooldown"] += 1
                continue
            if overlap == "drop" and i <= last[j] + max_h:
                counts["suppressed_overlap"] += 1
                continue
            last[j] = i
            result.append((i, j))
    return result, dict(counts)


def industry_grid(industry, dates, codes, max_age):
    if industry is None or industry.empty:
        return None
    grid = industry.pivot(index="date", columns="stock_code", values="industry").sort_index().reindex(columns=codes)
    pos = grid.index.searchsorted(dates, side="left") - 1
    valid = (pos >= 0) & ((dates - grid.index[np.maximum(pos, 0)]).days <= max_age)
    matrix = grid.to_numpy(dtype=object)[np.maximum(pos, 0)].copy()
    matrix[~valid, :] = None
    return matrix


def _day(calendar, i):
    return calendar[i].strftime("%Y-%m-%d") if i < len(calendar) else None


def event_returns(events, dates, codes, prices, pool, known, selected, industries, horizons,
                  lag, available_until, oos_start, *, include_paths=True):
    """Entry and exits are exact market sessions, never nearest observed stock tick."""
    horizon_set = set(horizons)
    maximum = max(horizons)
    rows, paths = [], []
    grouped = {}
    for i, j in events:
        grouped.setdefault(i, []).append(j)
    for i, js in grouped.items():
        entry = i + lag
        eligible = pool[i]
        eligible_n = int(eligible.sum())
        control_ok = eligible & known[i] & ~selected[i]
        # Non-selected controls are formed only from known false observations on signal day.
        industry_members = {}
        matched_keys = set()
        if industries is not None:
            for j in js:
                key = industries[i, j]
                if isinstance(key, str) and key.strip():
                    matched_keys.add(key)
            for j in np.flatnonzero(control_ok):
                key = industries[i, j]
                if isinstance(key, str) and key in matched_keys:
                    industry_members.setdefault(key, []).append(j)
        start_px = prices[entry] if entry <= available_until else None
        for h in (range(1, maximum + 1) if include_paths else sorted(horizon_set)):
            exit_pos = entry + h
            mature = exit_pos <= available_until
            if mature:
                exit_px = prices[exit_pos]
                values = np.divide(exit_px, start_px, out=np.full(len(codes), np.nan),
                                   where=(start_px > 0) & (exit_px > 0)) - 1
                finite = np.isfinite(values)
            else:
                exit_px = values = np.full(len(codes), np.nan)
                finite = np.zeros(len(codes), dtype=bool)
            wanted = h in horizon_set
            u = values[eligible & finite] if wanted else []
            umean = float(np.mean(u)) if len(u) else None
            umatch = {}
            if wanted:
                for key, idx in industry_members.items():
                    group = values[idx]
                    good = group[np.isfinite(group)]
                    umatch[key] = (len(idx), len(good), float(np.mean(good)) if len(good) else None)
            for j in js:
                if oos_start is None:
                    split = "unsplit"
                elif dates[i] >= oos_start:
                    split = "oos"
                elif exit_pos >= len(dates) or dates[exit_pos] >= oos_start:
                    split = "purged"
                else:
                    split = "in_sample"
                ret = float(values[j]) if finite[j] else None
                if include_paths:
                    paths.append((i, h, split, ret))
                if not wanted:
                    continue
                if not mature:
                    status = "immature_entry" if entry > available_until else "immature_exit"
                elif not start_px[j] > 0:
                    status = "missing_entry_price"
                elif not exit_px[j] > 0 or ret is None:
                    status = "missing_exit_price"
                else:
                    status = "valid"
                key = industries[i, j] if industries is not None else None
                m_count, m_n, m_mean = umatch.get(key, (0, 0, None)) if isinstance(key, str) else (0, 0, None)
                rows.append(dict(date=_day(dates, i), stock_code=codes[j], session=i, horizon=h,
                                 entry_date=_day(dates, entry), exit_date=_day(dates, exit_pos), status=status,
                                 split=split, return_value=ret,
                                 entry_price=float(start_px[j]) if start_px is not None and start_px[j] > 0 else None,
                                 exit_price=float(exit_px[j]) if mature and exit_px[j] > 0 else None,
                                 unconditional_pool_n=eligible_n,
                                 unconditional_valid_n=len(u), unconditional_mean=umean,
                                 matched_pool_n=m_count, matched_valid_n=m_n, matched_mean=m_mean,
                                 industry_available=isinstance(key, str) and bool(key.strip()),
                                 unconditional_excess=ret-umean if ret is not None and umean is not None else None,
                                 matched_excess=ret-m_mean if ret is not None and m_mean is not None else None))
    return rows, paths


def _blocks_ci(sessions, values, block, anchor, seed):
    """Resample whole contiguous trading-session blocks, retaining the day's cross-section."""
    ids = (sessions - anchor) // block
    unique, inv, n = np.unique(ids, return_inverse=True, return_counts=True)
    if len(unique) < 8:
        return None, None, len(unique)
    # Empty blocks count as exposures of the time span, not as zero-return events.
    size = int(unique[-1] - unique[0] + 1)
    sums = np.zeros(size)
    counts = np.zeros(size, dtype=int)
    sums[unique - unique[0]] = np.bincount(inv, weights=values)
    counts[unique - unique[0]] = n
    idx = np.random.default_rng(seed).integers(0, size, size=(1200, size))
    denominator = counts[idx].sum(axis=1)
    usable = denominator > 0
    if not usable.any():
        return None, None, len(unique)
    dist = sums[idx].sum(axis=1)[usable] / denominator[usable]
    low, high = np.quantile(dist, [0.025, 0.975])
    return float(low), float(high), len(unique)


def summarize(records, pool, horizons, lag, requested_block, start_pos, calendar, has_oos):
    by_group = {(h, "all"): [] for h in horizons}
    by_group.update({(h, str(year)): [] for h in horizons for year in set(calendar.year)})
    if has_oos:
        by_group.update({(h, split): [] for h in horizons for split in ("in_sample", "purged", "oos")})
    for r in records:
        groups = ["all", r["date"][:4]] + ([r["split"]] if has_oos else [])
        for g in groups:
            by_group[(r["horizon"], g)].append(r)
    output = []
    for (h, group), rows in sorted(by_group.items()):
        # Cover at least this series' entry lag and holding period.
        block = max(requested_block, h + lag + 1)
        status = Counter(r["status"] for r in rows)
        for measure in ("return_value", "unconditional_excess", "matched_excess", "unconditional_mean", "matched_mean"):
            pairs = [(r["session"], r[measure]) for r in rows
                     if r["status"] == "valid" and r[measure] is not None]
            row = dict(pool=pool, horizon=h, group=group, measure=measure, events=len(rows),
                       valid=len(pairs), immature=status["immature_entry"] + status["immature_exit"],
                       missing=status["missing_entry_price"] + status["missing_exit_price"],
                       valid_event_returns=status["valid"], mean=None, p10=None, median=None, p90=None,
                       up_frequency=None, mean_ci_low=None, mean_ci_high=None, up_ci_low=None, up_ci_high=None,
                       effective_date_blocks=0, date_block_sessions=block)
            if pairs:
                sessions = np.array([p[0] for p in pairs])
                values = np.array([p[1] for p in pairs])
                p10, p50, p90 = np.quantile(values, [0.1, 0.5, 0.9])
                lo, hi, clusters = _blocks_ci(sessions, values, block, start_pos, 9421)
                up = (values > 0).astype(float)
                ulo, uhi, _ = _blocks_ci(sessions, up, block, start_pos, 9421)
                row.update(mean=float(values.mean()), p10=float(p10), median=float(p50), p90=float(p90),
                           up_frequency=float(up.mean()), mean_ci_low=lo, mean_ci_high=hi, up_ci_low=ulo,
                           up_ci_high=uhi, effective_date_blocks=clusters)
            output.append(row)
    return output


def summarize_path(paths):
    agg, counts = {}, Counter()
    for _, h, split, ret in paths:
        for g in ("all", split) if split != "unsplit" else ("all",):
            k = h, g
            counts[k] += 1
            if ret is not None:
                agg.setdefault(k, []).append(ret)
    result = []
    for (h, g), n in sorted(counts.items()):
        values = agg.get((h, g), [])
        mean = p10 = median = p90 = None
        if values:
            mean = float(np.mean(values))
            p10, median, p90 = map(float, np.quantile(values, [0.1, 0.5, 0.9]))
        result.append(dict(session_after_entry=h, group=g, events=n, valid=len(values), mean=mean,
                           p10=p10, median=median, p90=p90))
    return result
