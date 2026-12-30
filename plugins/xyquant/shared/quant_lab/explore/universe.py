"""Historical listing, membership and base-condition selection for explore."""

import operator
from decimal import Decimal

import numpy as np
import pandas as pd


_KEY = ["date", "stock_code"]
_COMPARISONS = {
    "gt": operator.gt,
    "ge": operator.ge,
    "lt": operator.lt,
    "le": operator.le,
    "eq": operator.eq,
}


def _index_snapshots(memberships, signals, historical):
    memberships = memberships.copy()
    excluded_rows = 0
    if "available_date" not in memberships:
        memberships["available_date"] = memberships["date"]
    else:
        # When the source supplies a clock, never combine clocked revisions
        # with unclocked rows from an indeterminate version of the same roster.
        has_clock = memberships["available_date"].notna()
        mixed = has_clock.groupby(memberships["date"]).transform("nunique").gt(1)
        eligible = ~mixed & (has_clock | historical)
        excluded_rows = int((~eligible).sum())
        memberships = memberships.loc[eligible].copy()
        memberships["available_date"] = memberships["available_date"].fillna(memberships["date"])
    snapshot_key = ["date", "available_date"]
    if "version" in memberships:
        version_count = memberships.groupby(snapshot_key, sort=False)["version"].transform("nunique", dropna=False)
        ambiguous = version_count.gt(1)
        excluded_rows += int(ambiguous.sum())
        memberships = memberships.loc[~ambiguous].copy()
    memberships["_snapshot"] = memberships.groupby(snapshot_key, sort=False).ngroup()
    snapshots = memberships[snapshot_key + ["_snapshot"]].drop_duplicates()
    snapshots["effective_date"] = snapshots[["date", "available_date"]].max(axis=1)
    # A date-only index label can govern a subsequent day. An independently
    # dated publication can delay eligibility further.
    advance = snapshots["date"].eq(snapshots["effective_date"])
    snapshots.loc[advance, "effective_date"] += np.timedelta64(1, "D")
    snapshots = snapshots.sort_values(["effective_date", "date", "available_date"])
    active = snapshots["date"].eq(snapshots["date"].cummax())
    timeline = snapshots.loc[active].drop_duplicates("effective_date", keep="last")
    indices = pd.DatetimeIndex(timeline["effective_date"]).searchsorted(signals, side="right") - 1
    sources = timeline[["_snapshot", "date", "available_date"]].reset_index(drop=True).reindex(indices)
    sources.index = signals
    return memberships, sources, excluded_rows


def _scope(spec, listed, signals, state, historical):
    sources = pd.DataFrame({"universe_source_date": signals}, index=signals)
    if spec == "all_listed":
        return listed, sources, []
    kind = spec if isinstance(spec, str) else spec["type"]
    if kind == "custom":
        return listed.loc[listed["stock_code"].isin(spec["stock_codes"])], sources, []
    if kind not in {"provided", "index"}:
        raise ValueError("Unsupported explore universe type.")
    if "universe" not in state:
        raise ValueError("Explore universe requires a historical membership table.")
    memberships = state["universe"]
    if kind == "index" and "index_code" in memberships:
        memberships = memberships.loc[memberships["index_code"].eq(spec["code"])]
    flag_column = next((name for name in ("is_member", "member") if name in memberships), None)
    if flag_column and not memberships[flag_column].dropna().isin([True, False]).all():
        raise ValueError("Explore universe membership flags must be Boolean or missing.")
    warnings = []
    if kind == "index":
        memberships, index_sources, excluded_rows = _index_snapshots(memberships, signals, historical)
        if excluded_rows:
            warnings.append("Historical index membership contains unclocked or ambiguous snapshot versions.")
        sources["source_excluded_snapshot_rows"] = excluded_rows
        sources["universe_source_date"] = index_sources["date"]
        sources["universe_available_date"] = index_sources["available_date"]
        sources["_snapshot"] = index_sources["_snapshot"]
    else:
        if "available_date" in memberships:
            known = memberships["available_date"].le(memberships["date"])
            memberships = memberships.loc[known | (historical & memberships["available_date"].isna())].copy()
            memberships["available_date"] = memberships["available_date"].fillna(memberships["date"])
            latest = memberships.groupby(_KEY)["available_date"].transform("max")
            memberships = memberships.loc[memberships["available_date"].eq(latest)]
        sources["universe_source_date"] = sources["universe_source_date"].where(signals.isin(memberships["date"]))
        sources["_snapshot"] = sources["universe_source_date"]
        memberships = memberships.assign(_snapshot=memberships["date"])

    membership_key = ["_snapshot", "stock_code"]
    duplicates = memberships.duplicated(membership_key, keep=False)
    missing_flags = memberships[flag_column].isna() if flag_column else pd.Series(False, index=memberships.index)
    eligible = memberships[flag_column].eq(True).fillna(False) if flag_column else ~missing_flags
    member_keys = memberships.loc[eligible, membership_key].drop_duplicates()
    if flag_column and duplicates.any():
        uncertain = pd.MultiIndex.from_frame(memberships.loc[duplicates & ~eligible, membership_key])
        member_keys = member_keys.loc[~pd.MultiIndex.from_frame(member_keys).isin(uncertain)]
    for mask, name in ((duplicates, "duplicate_membership_rows"), (missing_flags, "missing_membership_rows")):
        by_snapshot = memberships.loc[mask].groupby("_snapshot").size()
        sources[name] = sources["_snapshot"].map(by_snapshot).fillna(0).astype("int64")
    scoped = listed.assign(_snapshot=listed["date"].map(sources["_snapshot"])).merge(
        member_keys, on=membership_key, validate="many_to_one"
    )
    if sources["universe_source_date"].isna().any():
        warnings.append("Some signal dates lack eligible historical membership; their universe is empty.")
    return scoped[_KEY], sources.drop(columns="_snapshot"), warnings


def _version_rows(factors, historical):
    columns = _KEY + ["value", "available_date"]
    records = factors[columns].dropna(subset=_KEY).reset_index(drop=True)
    records["date"] = records["date"].astype("datetime64[ns]")
    records["available_date"] = records["available_date"].astype("datetime64[ns]")
    if historical:
        records["available_date"] = records["available_date"].fillna(records["date"])
    else:
        records = records.dropna(subset=["available_date"])
    version_key = _KEY + ["available_date"]
    records["value"] = pd.to_numeric(records["value"], errors="coerce").astype(float)
    duplicates = records.duplicated(version_key, keep=False)
    records["duplicate_records"] = 1
    if duplicates.any():
        versions = records.loc[duplicates].groupby(version_key, sort=False)["value"]
        records.loc[duplicates, "duplicate_records"] = versions.transform("size").to_numpy()
        conflicts = versions.transform("nunique", dropna=False).gt(1).to_numpy()
        records.loc[records.index[duplicates][conflicts], "value"] = np.nan
    records["value"] = records["value"].where(np.isfinite(records["value"]))
    return records.drop_duplicates(version_key)


def _factor_values(candidates, records, historical):
    if candidates.empty or records.empty:
        return pd.Series(np.nan, index=candidates.index), pd.Series(0, index=candidates.index)
    if historical:
        # A daily archive snapshot is evidence for its own date only.
        eligible = records.loc[records["available_date"] <= records["date"]]
        latest = eligible.sort_values("available_date").drop_duplicates(_KEY, keep="last")
        matches = candidates.merge(latest, on=_KEY, how="left", validate="one_to_one")
    else:
        # Select the newest observable observation date, using its latest
        # visible revision. A newly released revision of an older observation
        # cannot overwrite a newer observation already visible.
        eligible = records.assign(effective_date=records["date"].where(
            records["date"] >= records["available_date"], records["available_date"]
        )).sort_values(["effective_date", "date", "available_date"])
        newest = eligible.groupby("stock_code", sort=False)["date"].cummax()
        timeline = eligible.loc[eligible["date"].eq(newest)].drop_duplicates(
            ["stock_code", "effective_date"], keep="last"
        ).drop(columns="date")
        signals = candidates.assign(date=candidates["date"].astype("datetime64[ns]"))
        matches = pd.merge_asof(
            signals.astype({"stock_code": object}), timeline.astype({"stock_code": object}),
            by="stock_code", left_on="date", right_on="effective_date",
        )
    return matches["value"], matches["duplicate_records"].fillna(0).where(matches["duplicate_records"].gt(1), 0)


def _condition(candidates, values, condition):
    op, threshold = condition["op"], condition["value"]
    groups = candidates["date"]
    if op not in {"top_pct", "bottom_pct"}:
        return _COMPARISONS[op](values, threshold), pd.Series(False, index=values.index)
    ranks = values.groupby(groups, sort=False)
    percentile = ranks.rank(method="average", pct=True)
    if op == "top_pct":
        # Match the RC16 explicit threshold (0.8 for top 20%) without an
        # intermediate binary subtraction or rounding the observed ranks.
        threshold = float(Decimal(1) - Decimal(str(threshold)))
        passed = percentile.gt(threshold)
    else:
        passed = percentile.le(threshold)
    # Expose a tie whose rank span straddles the requested cutoff even if the
    # whole tied block is excluded by the average rank.
    low = ranks.rank(method="min", pct=True)
    high = ranks.rank(method="max", pct=True)
    return passed, low.le(threshold) & high.gt(threshold)


def build_universe(config, state):
    """Return unique A members and explicit coverage for every signal date."""
    signals = pd.DatetimeIndex(state["signal_dates"], name="date")
    prices = state["prices"]
    listing = prices.loc[prices["date"].isin(signals), _KEY + ["listed"]]
    duplicated_listing = listing.duplicated(_KEY, keep=False)
    active = listing["listed"].eq(True).fillna(False)
    listed = listing.loc[active, _KEY].drop_duplicates()
    if duplicated_listing.any():
        uncertain = pd.MultiIndex.from_frame(listing.loc[duplicated_listing & ~active, _KEY])
        listed = listed.loc[~pd.MultiIndex.from_frame(listed).isin(uncertain)]
    historical = config.get("data_mode", "strict_pit") == "historical_observation"
    candidates, diagnostics, warnings = _scope(
        config.get("universe", "all_listed"), listed, signals, state, historical
    )
    candidates = candidates.sort_values(_KEY, kind="stable").reset_index(drop=True)
    diagnostics["listing_rows"] = listing.groupby("date").size().reindex(signals, fill_value=0)
    diagnostics["listed_count"] = listed.groupby("date").size().reindex(signals, fill_value=0)
    diagnostics["duplicate_listing_rows"] = listing.loc[duplicated_listing].groupby("date").size().reindex(
        signals, fill_value=0
    )
    diagnostics["missing_listing_rows"] = listing.loc[listing["listed"].isna()].groupby("date").size().reindex(
        signals, fill_value=0
    )
    for column in ("duplicate_membership_rows", "missing_membership_rows"):
        if column not in diagnostics:
            diagnostics[column] = 0
    diagnostics["candidate_count"] = candidates.groupby("date").size().reindex(signals, fill_value=0)
    conditions = config["base_conditions"]
    intersection = config.get("base_combine", "intersection") == "intersection"
    selected = pd.Series(not conditions or intersection, index=candidates.index)
    condition_diagnostics = []
    blocked = False
    values_by_factor = {}
    if conditions:
        factors = state["factors"]
        requested = {condition["factor"] for condition in conditions}
        by_factor = factors.loc[factors["factor"].isin(requested)].groupby("factor", sort=False)

    for position, condition in enumerate(conditions):
        factor = condition["factor"]
        if factor not in values_by_factor:
            raw = by_factor.get_group(factor) if factor in by_factor.indices else factors.iloc[:0]
            records = _version_rows(raw, historical)
            missing_disclosure = int(raw["available_date"].isna().sum())
            if not historical and (raw.empty or missing_disclosure == len(raw)):
                blocked = True
                warnings.append(f"Strict PIT lacks verified disclosure dates for base factor {factor}.")
            values, duplicates = _factor_values(candidates, records, historical)
            if len(candidates) and values.isna().all() and (historical or not blocked):
                warnings.append(f"No usable base factor {factor} values for the requested signal dates.")
            values_by_factor[factor] = values, duplicates, missing_disclosure
        values, duplicate_versions, missing_disclosure = values_by_factor[factor]
        passed, boundary_ties = _condition(candidates, values, condition)
        selected = selected & passed if intersection else selected | passed
        counts = pd.DataFrame({
            "date": candidates["date"],
            "valid_count": values.notna(),
            "passed_count": passed,
            "boundary_tie_count": boundary_ties,
            "duplicate_factor_records": duplicate_versions,
        }).groupby("date").sum()
        counts = diagnostics.join(counts.reindex(signals, fill_value=0))
        counts["missing_count"] = counts["candidate_count"] - counts["valid_count"]
        counts["condition_position"] = position
        counts["factor"] = factor
        counts["op"] = condition["op"]
        counts["threshold"] = condition["value"]
        counts["source_missing_disclosure_rows"] = missing_disclosure
        condition_diagnostics.append(counts)

    base = candidates.iloc[:0] if blocked else candidates.loc[selected].reset_index(drop=True)
    diagnostics["member_count"] = base.groupby("date").size().reindex(signals, fill_value=0)
    coverage = pd.concat(condition_diagnostics) if condition_diagnostics else diagnostics.copy()
    coverage["member_count"] = diagnostics["member_count"]
    incomplete = diagnostics[[
        "duplicate_listing_rows", "missing_listing_rows", "duplicate_membership_rows", "missing_membership_rows",
    ]].to_numpy().any() or diagnostics["listing_rows"].eq(0).any()
    if incomplete:
        warnings.append("Some signal dates have missing or ambiguous historical listing or membership records.")
    return {
        "base_members": base,
        "universe_diagnostics": coverage.reset_index(),
        "status": "blocked" if blocked else "partial" if warnings else "ok",
        "warnings": warnings,
    }
