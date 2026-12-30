"""Fixed event-policy sensitivity and horizon maturity without changing the signal keys."""
from __future__ import annotations

from collections import Counter
import hashlib

import numpy as np

from cr_engine import _blocks_ci, event_indices, event_returns

POLICIES = (
    ("every", "每次触发", "every", 0),
    ("first", "每股首次", "first", 0),
    ("cooldown5", "冷却 5 交易日", "every", 5),
)


def _fingerprint(keys):
    digest = hashlib.sha256()
    for d, c in sorted(keys):
        digest.update(f"{d},{c}\n".encode("ascii"))
    return digest.hexdigest()


def _repeat_counts(events):
    last = {}
    near = 0
    for session, symbol in events:
        if symbol in last and session - last[symbol] <= 5:
            near += 1
        last[symbol] = session
    n = len(events)
    return {"events": n, "stocks": len(last), "repeat_events": n-len(last), "repeat_rate": (n-len(last))/n if n else None,
            "repeats_within_5": near, "repeat_within_5_rate": near/n if n else None}


def event_sample(events):
    return _repeat_counts(sorted({(e["session"], e["stock_code"]) for e in events}))


def _numbers(rows, block, anchor):
    counts = Counter(r["status"] for r in rows)
    valid = [r for r in rows if r["status"] == "valid"]
    x = np.array([r["return_value"] for r in valid])
    sessions = np.array([r["session"] for r in valid], dtype=int)
    lo, hi, n_blocks = _blocks_ci(sessions, x, block, anchor, 9421)
    ulo, uhi, _ = _blocks_ci(sessions, (x > 0).astype(float), block, anchor, 9421)
    return {"valid": len(valid), "valid_stocks": len({r["stock_code"] for r in valid}),
            "immature": counts["immature_entry"] + counts["immature_exit"], "immature_entry": counts["immature_entry"],
            "immature_exit": counts["immature_exit"], "missing": counts["missing_entry_price"] + counts["missing_exit_price"],
            "missing_entry": counts["missing_entry_price"], "missing_exit": counts["missing_exit_price"],
            "mean": float(x.mean()) if len(x) else None, "median": float(np.median(x)) if len(x) else None,
            "up_frequency": float((x > 0).mean()) if len(x) else None,
            "date_block_sessions": block, "effective_date_blocks": n_blocks,
            "mean_ci_low": lo, "mean_ci_high": hi, "up_ci_low": ulo, "up_ci_high": uhi,
            "ci_status": "reported" if lo is not None else "fewer_than_8_nonempty_date_blocks"}


def primary_breakdown(events, horizons, lag, block, anchor):
    rows = []
    for h in horizons:
        active = [r for r in events if r["horizon"] == h]
        rows.append({"horizon": h, **event_sample(active), **_numbers(active, max(block, h + lag + 1), anchor)})
    return rows


def sensitivity(selected, known, positions, calendar, codes, px, pool, horizons, lag, cutoff_positions, requested_block):
    """Three fixed presets, all allowing overlaps, plus the later-cutoff composition breakdown."""
    cohorts = {}
    for ident, text, trigger, cd in POLICIES:
        keys, audit = event_indices(selected, known, positions, max(horizons), trigger, cd, "allow")
        # Session-level cohort remains identical at every cutoff.
        pairs = {(calendar[i].strftime("%Y-%m-%d"), codes[j]) for i, j in keys}
        cohorts[ident] = (pairs, {"policy": ident, "label": text, "trigger": trigger, "cooldown": cd, "overlap": "allow",
                                  **_repeat_counts(keys), "suppressed_events": audit.get("raw_triggers", 0) - len(keys),
                                  "event_set_sha256": _fingerprint(pairs)})
        if ident == "every":
            raw = keys
    if len(raw) * len(horizons) * len(cutoff_positions) > 3_000_000:
        raise ValueError("敏感性分析事件过多，请缩短信号区间或减少持有期/截止日")
    rows, maturity = [], []
    prior = None
    for cutoff, available in cutoff_positions:
        records, _ = event_returns(raw, calendar, codes, px, pool, known.to_numpy(), selected.to_numpy(), None,
                                   horizons, lag, available, None, include_paths=False)
        at_cutoff = {(r["date"], r["stock_code"], r["horizon"]): r for r in records}
        for pairs, cohort in cohorts.values():
            for h in horizons:
                active = [at_cutoff[d, c, h] for d, c in sorted(pairs)]
                stats = _numbers(active, max(requested_block, h + lag + 1), positions[0])
                rows.append({"cutoff": cutoff, "price_covered_through": None if available < 0 else calendar[available].strftime("%Y-%m-%d"),
                             "horizon": h, **cohort, **stats})
                if prior is not None:
                    previous_date, previous_records = prior
                    earlier, newly_matured, other_new_valid = [], [], []
                    for row in active:
                        previous = previous_records[row["date"], row["stock_code"], h]
                        if row["status"] != "valid":
                            continue
                        if previous["status"] == "valid":
                            earlier.append(row["return_value"])
                        elif previous["status"].startswith("immature_"):
                            newly_matured.append(row["return_value"])
                        else:
                            other_new_valid.append(row["return_value"])
                    total = stats["valid"]
                    parts = (earlier, newly_matured, other_new_valid)
                    item = {"policy": cohort["policy"], "label": cohort["label"], "from_cutoff": previous_date,
                            "to_cutoff": cutoff, "horizon": h, "events": cohort["events"], "later_valid": total,
                            "later_mean": stats["mean"], "still_immature": stats["immature"], "later_missing": stats["missing"]}
                    for label, values in zip(("already_valid", "newly_matured", "other_new_valid"), parts):
                        item[f"{label}_n"] = len(values)
                        item[f"{label}_mean"] = float(np.mean(values)) if values else None
                        item[f"{label}_contribution"] = float(sum(values)/total) if total else None
                    maturity.append(item)
        prior = cutoff, at_cutoff
    return rows, maturity
