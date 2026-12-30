"""Compute close-observed features on the trading calendar before A-pool selection."""

from __future__ import annotations

import numpy as np
import pandas as pd

from .catalog import MCP_ROLLING_FEATURES, MCP_ROLLING_RATIOS, PRICE_VOLUME_CATALOG, resolve_features


_KEYS = ["date", "stock_code"]


def _numeric(values):
    numeric = pd.to_numeric(values, errors="coerce").astype(float)
    return numeric.where(np.isfinite(numeric))


def _ratio(numerator, denominator):
    return numerator.div(denominator.where(denominator.gt(0)))


def _seeded_ewm(values, days, alpha):
    seeded = values.copy()
    seeded.iloc[:days] = np.nan
    if len(values) >= days:
        seeded.iloc[days - 1] = values.iloc[:days].mean()
    return seeded.ewm(alpha=alpha, adjust=False).mean()


def _recursive_features(close, selected):
    results = {name: pd.Series(np.nan, index=close.index) for name in selected}
    if not results:
        return results
    valid = close.notna()
    runs = valid.ne(valid.shift(fill_value=False)).cumsum()
    for _, segment in close.loc[valid].groupby(runs.loc[valid], sort=False):
        if "RSI_14D" in results and len(segment) >= 15:
            change = segment.diff().iloc[1:]
            gain = _seeded_ewm(change.clip(lower=0), 14, 1 / 14)
            loss = _seeded_ewm(-change.clip(upper=0), 14, 1 / 14)
            total = gain + loss
            rsi = 100 * _ratio(gain, total).mask(total.eq(0), 0.5)
            results["RSI_14D"].loc[change.index] = rsi
        if "MACD_Hist_Close" in results and len(segment) >= 34:
            fast = _seeded_ewm(segment, 12, 2 / 13)
            slow = _seeded_ewm(segment, 26, 2 / 27)
            dif = (fast - slow).dropna()
            signal = _seeded_ewm(dif, 9, 2 / 10)
            results["MACD_Hist_Close"].loc[dif.index] = (
                2 * (dif - signal) / segment.loc[dif.index]
            )
    return results


def _rolling_mean_features(name, values, selected, result):
    short = f"{name}_20D_Avg"
    long = f"{name}_240D_Avg"
    ratio = f"{name}_20D_240D_Avg"
    cv = name == "Vol" and "Vol_20D_CV" in selected
    if selected.isdisjoint((short, long, ratio)) and not cv:
        return
    mean_20 = values.rolling(20).mean() if short in selected or ratio in selected or cv else None
    mean_240 = values.rolling(240).mean() if long in selected or ratio in selected else None
    if short in selected:
        result[short] = mean_20
    if long in selected:
        result[long] = mean_240
    if ratio in selected:
        result[ratio] = _ratio(mean_20, mean_240)
    if cv:
        result["Vol_20D_CV"] = _ratio(values.rolling(20).std(ddof=0), mean_20)


def _compute_stock(stock, selected):
    listed = stock["listed"].eq(True).fillna(False)
    close = _numeric(stock["adj_close"]).where(listed)
    close = close.where(close.gt(0))
    daily_return = _ratio(close, close.shift(1)) - 1
    result = {}
    for days in (1, 5, 20, 60, 120, 240):
        name = f"RTN_{days}D"
        if name in selected:
            full_window = close.rolling(days + 1).count().eq(days + 1)
            result[name] = (_ratio(close, close.shift(days)) - 1).where(full_window)
    for days in (5, 20, 60):
        name = f"Bias_{days}D"
        if name in selected:
            result[name] = _ratio(close, close.rolling(days).mean()) - 1
    for days in (20, 60, 240):
        name = f"Drawdown_{days}D"
        if name in selected:
            result[name] = _ratio(close, close.rolling(days).max()) - 1
    for days in (5, 20, 60, 240):
        name = f"Volatility_{days}D"
        if name in selected:
            result[name] = daily_return.rolling(days).std(ddof=0)
    if "MaxReturn_20D" in selected:
        result["MaxReturn_20D"] = daily_return.rolling(20).max()

    for column, stem in (("amount", "Amount"), ("volume", "Vol"), ("turnover_rate", "Turnover")):
        if column not in stock:
            continue
        values = _numeric(stock[column]).where(listed)
        values = values.where(values.ge(0))
        _rolling_mean_features(stem, values, selected, result)
        if column == "amount":
            illiquidity = _ratio(daily_return.abs(), values)
            for days in (20, 240):
                name = f"ILLIQ_{days}D"
                if name in selected:
                    result[name] = illiquidity.rolling(days).mean()
        if column == "turnover_rate":
            for days in (5, 20, 60):
                name = f"Turnover_Close_{days}D_Corr"
                if name in selected:
                    turnover_window = values.rolling(days)
                    nonconstant = turnover_window.max().gt(turnover_window.min())
                    close_window = close.rolling(days)
                    nonconstant &= close_window.max().gt(close_window.min())
                    result[name] = turnover_window.corr(close).where(nonconstant).clip(-1, 1)

    result.update(_recursive_features(close, selected.intersection(("RSI_14D", "MACD_Hist_Close"))))
    return pd.DataFrame(result, index=stock.index)


def _local_values(prices, calendar, members, names):
    result = pd.DataFrame(np.nan, index=members.index, columns=names)
    if not names or members.empty:
        return result

    required = {"listed", "adj_close"}
    required.update(col for name in names for col in PRICE_VOLUME_CATALOG[name].columns)
    selected = set(names)
    positions_by_code = members.groupby("stock_code", sort=False).indices
    latest = members["date"].max()
    scope = prices["date"].le(latest) & prices["stock_code"].isin(positions_by_code)
    history = prices.loc[scope, _KEYS + sorted(required)].sort_values("date", kind="stable")
    if history.duplicated(_KEYS).any():
        raise ValueError("duplicate prices for a feature history date and stock_code")
    if not history["date"].isin(calendar).all():
        raise ValueError("feature history contains price dates outside calendar")

    for code, stock in history.groupby("stock_code", sort=False):
        positions = positions_by_code[code]
        dates = pd.DatetimeIndex(members.iloc[positions]["date"])
        right_bound = min(stock["date"].iloc[-1], dates.max())
        sessions = calendar[calendar.slice_indexer(stock["date"].iloc[0], right_bound)]
        on_axis = stock.set_index("date").reindex(sessions)
        values = _compute_stock(on_axis, selected).reindex(index=dates, columns=names)
        result.iloc[positions] = values.to_numpy()
    return result.replace([np.inf, -np.inf], np.nan)


def _version_events(rows, *, same_session, historical):
    disclosure = rows["available_date"]
    if same_session:
        eligible = disclosure.le(rows["date"]) | (historical & disclosure.isna())
    else:
        eligible = disclosure.notna()
    records = rows.loc[eligible].copy().reset_index(drop=True)
    records["_snapshot"] = records["available_date"].isna()
    records["available_date"] = records["available_date"].fillna(records["date"]).astype("datetime64[ns]")
    records["date"] = records["date"].astype("datetime64[ns]")
    records["value"] = _numeric(records["value"])
    keys = [*_KEYS, "available_date"]
    duplicates = records.duplicated(keys, keep=False)
    records["_conflict"] = False
    if duplicates.any():
        versions = records.loc[duplicates].groupby(keys, sort=False)
        records.loc[duplicates, "_conflict"] = versions["value"].transform(
            "nunique", dropna=False
        ).gt(1).to_numpy()
        # If a same-clock value also has a disclosed record, retain that provenance.
        records.loc[duplicates, "_snapshot"] = versions["_snapshot"].transform("all").to_numpy()
    records.loc[records["_conflict"], "value"] = np.nan
    return records.drop_duplicates(keys), int(duplicates.sum()), int(records["_conflict"].sum())


def _asof_matches(members, records):
    events = records.rename(columns={"date": "_observation_date"})
    observed = events["_observation_date"]
    events["_effective_date"] = events["available_date"].where(events["available_date"].ge(observed), observed)
    events = events.sort_values(["_effective_date", "_observation_date", "available_date"])
    newest = events.groupby("stock_code", sort=False)["_observation_date"].cummax()
    timeline = events.loc[events["_observation_date"].eq(newest)].drop_duplicates(
        ["stock_code", "_effective_date"], keep="last",
    )
    signals = members.assign(_position=members.index, date=members["date"].astype("datetime64[ns]"))
    matches = pd.merge_asof(
        signals.sort_values("date").astype({"stock_code": object}),
        timeline.astype({"stock_code": object}),
        by="stock_code", left_on="date", right_on="_effective_date",
    )
    return matches.set_index("_position").reindex(members.index)


def _external_values(factors, members, names, historical, carry_days):
    result = pd.DataFrame(np.nan, index=members.index, columns=names)
    diagnostics = {name: {} for name in names}
    if not names or members.empty:
        return result, diagnostics

    carry_names = [name for name in names if carry_days.get(name, 0)]
    carry = factors["factor"].isin(carry_names)
    scope = factors["date"].isin(members["date"]) | (carry & factors["date"].le(members["date"].max()))
    rows_by_factor = factors.loc[
        factors["factor"].isin(names) & scope & factors["stock_code"].isin(members["stock_code"]),
        [*_KEYS, "factor", "value", "available_date"],
    ].groupby("factor", sort=False)
    for name, rows in rows_by_factor:
        days = carry_days.get(name, 0)
        if not days:
            rows = rows.merge(members, on=_KEYS, how="inner", validate="many_to_one")
        missing_disclosure = rows["available_date"].isna()
        is_late = rows["available_date"].gt(rows["date"])
        # Across sessions only an actual disclosure can make the observation available.
        records, duplicate_rows, conflict_rows = _version_events(
            rows, same_session=not days, historical=historical,
        )
        stale = pd.Series(False, index=members.index)
        age = pd.Series(np.nan, index=members.index)
        if days:
            selected = _asof_matches(members, records)
            age = (selected["date"] - selected["_observation_date"]).dt.days
            stale = age.gt(days)
        else:
            if records.duplicated(_KEYS).any():
                records = records.sort_values("available_date").drop_duplicates(_KEYS, keep="last")
            selected = members.merge(records, on=_KEYS, how="left", validate="one_to_one")
        result[name] = selected["value"].where(~stale)
        diagnostics[name] = {
            "matched_factor_rows": len(missing_disclosure),
            "missing_disclosure_rows": int(missing_disclosure.sum()),
            "late_disclosure_rows": int(is_late.sum()),
            "duplicate_version_rows": duplicate_rows,
            "ambiguous_version_rows": conflict_rows,
            "conflicting_signal_rows": int((selected["_conflict"].eq(True) & ~stale).sum()),
            "historical_snapshot_rows": int((selected["_snapshot"].eq(True) & result[name].notna()).sum()),
            "stale_signal_rows": int(stale.sum()),
            "carried_signal_rows": int((age.gt(0) & result[name].notna()).sum()),
        }
    return result, diagnostics


def _rolling_sources(missing_columns, data_manifest):
    authorized = set(data_manifest.get("authorized_factors", ()))
    sources = {}
    for name, missing in missing_columns.items():
        if not missing:
            continue
        if name in MCP_ROLLING_FEATURES and name in authorized:
            sources[name] = (name,)
        elif name in MCP_ROLLING_RATIOS:
            legs = MCP_ROLLING_RATIOS[name]
            if authorized.issuperset(legs):
                sources[name] = legs
    return sources


def _rolling_metadata(legs, data_manifest, historical):
    exports = data_manifest.get("sources", {}).get("factor_exports", [])
    evidence = {
        name: [
            {"sha256": entry["sha256"], "version": entry.get("version")}
            for entry in exports
            if name in entry.get("factors", ()) and entry.get("sha256")
        ]
        for name in legs
    }
    metadata = {
        "provider_factors": list(legs),
        "provider_packages": evidence,
        "authorization_sha256": data_manifest.get("authorization_sha256"),
        "availability_rule": (
            "same_session_archive_snapshot" if historical else "same_session_verified_disclosure"
        ),
    }
    if len(legs) == 1:
        metadata.update(
            source="mcp_rolling_factor",
            formula="Use delivered same-session rolling value without recomputation or unit conversion",
        )
    else:
        metadata.update(
            source="mcp_rolling_ratio",
            formula=f"{legs[0]} / {legs[1]} on the same session and stock; positive denominator",
        )
    return metadata


def compute_features(config, state):
    """Return A-pool feature rows, with duplicate attempts and unavailable features recorded."""
    resolved = resolve_features(config, state)
    selected = resolved["selected_features"]
    metadata = resolved["feature_catalog"]
    members = state["base_members"].loc[:, _KEYS].reset_index(drop=True)
    if members.duplicated().any():
        raise ValueError("base_members must be unique by date and stock_code")
    calendar = pd.DatetimeIndex(state["calendar"]["date"]).unique().sort_values()
    as_of = pd.Timestamp(config["as_of"])
    start = pd.Timestamp(config["start_date"])
    end = min(as_of, pd.Timestamp(config["end_date"]))
    if not (members["date"].between(start, end) & members["date"].isin(calendar)).all():
        raise ValueError("base_members must use trading dates within the feature signal range")

    prices = state["prices"]
    local = [name for name in selected if name in PRICE_VOLUME_CATALOG]
    external = [name for name in selected if metadata[name]["source"] == "authorized_factor"]
    historical = config.get("data_mode", "strict_pit") == "historical_observation"
    data_manifest = state.get("data_manifest", {})
    pit_blocked = not historical and data_manifest.get("pit_status") != "verified"
    missing_columns = {
        name: sorted(set(PRICE_VOLUME_CATALOG[name].columns).difference(prices.columns))
        for name in local
    }
    provider = _rolling_sources(missing_columns, data_manifest)
    external_inputs = list(dict.fromkeys([*external, *(leg for legs in provider.values() for leg in legs)]))
    local_values = _local_values(
        prices, calendar, members,
        [name for name in local if not missing_columns[name] and not pit_blocked],
    )
    external_values, external_diagnostics = _external_values(
        state["factors"], members, [] if pit_blocked else external_inputs, historical,
        {name: metadata[name]["carry_forward_max_days"] for name in external},
    )
    undisclosed = {
        name for name, diagnostics in external_diagnostics.items()
        if not historical and diagnostics.get("missing_disclosure_rows", 0)
        and diagnostics["missing_disclosure_rows"] == diagnostics["matched_factor_rows"]
    }
    provider_values = {}
    if not pit_blocked:
        for name, legs in provider.items():
            if len(legs) == 1:
                provider_values[name] = external_values[legs[0]]
            else:
                provider_values[name] = _ratio(
                    external_values[legs[0]], external_values[legs[1]]
                ).replace([np.inf, -np.inf], np.nan)
    values = pd.concat([
        members, local_values, external_values.reindex(columns=external),
        pd.DataFrame(provider_values, index=members.index),
    ], axis=1).reindex(
        columns=[*_KEYS, *selected]
    )

    manifest = []
    first_attempt = {}
    warnings = []
    available_counts = values.loc[:, list(selected)].notna().sum()
    preceding_sessions = int((calendar < start).sum())
    for attempt, (name, group) in enumerate(resolved["feature_requests"], start=1):
        record = {
            "feature": name,
            "attempt": attempt,
            "feature_group": group,
            **metadata[name],
            "available_rows": int(available_counts[name]),
            "missing_rows": len(members) - int(available_counts[name]),
        }
        if name in PRICE_VOLUME_CATALOG:
            record["missing_columns"] = missing_columns[name]
            legs = provider.get(name)
            if legs:
                record["local_formula"] = record.pop("formula")
                record.pop("minimum_sessions")
                record["local_required_columns"] = record.pop("required_columns")
                record.update(_rolling_metadata(legs, data_manifest, historical))
                record["provider_diagnostics"] = {
                    leg: external_diagnostics.get(leg, {}) for leg in legs
                }
            else:
                record["pre_start_calendar_sessions"] = preceding_sessions
        elif name in external_diagnostics:
            record.update(external_diagnostics[name])
        if name in first_attempt:
            record.update(status="duplicate", duplicate_of=first_attempt[name])
        else:
            first_attempt[name] = attempt
            if record["available_rows"]:
                record["status"] = "ok"
            else:
                record["status"] = "unavailable"
                if "reason" not in record:
                    if pit_blocked:
                        record["reason"] = "unverified_pit"
                    elif name in undisclosed or undisclosed.intersection(provider.get(name, ())):
                        record["reason"] = "no_verified_disclosures"
                    elif missing_columns.get(name) and name not in provider:
                        record["reason"] = "missing_columns"
                    else:
                        record["reason"] = "no_usable_observations"
                warnings.append(f"feature {name} has no usable A-pool observations")
        manifest.append(record)

    output = {"feature_values": values, "feature_manifest": manifest}
    if pit_blocked:
        output.update(status="blocked", warnings=["feature history has no verified point-in-time evidence"])
    elif undisclosed:
        output.update(status="blocked", warnings=[
            *warnings, f"authorized features have no verified disclosure dates: {sorted(undisclosed)}",
        ])
    elif warnings:
        output.update(status="partial", warnings=warnings)
    return output
