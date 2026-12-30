"""Quant Lab bridges to the retained RC10 research, selection and timing engines."""

import pandas as pd

from . import data
from ._adapter_legacy import (
    backtest_calendar, by_day, dated_records, frame, frame_date_strings, market_map, panels,
    screen_modules,
)
from .data import load_inputs, partition_loader


def _envelope(summary, tables, warnings=()):
    return {"summary": summary, "tables": tables, "warnings": list(warnings)}


def _strategy(spec):
    from .freeze import verify_manifest

    verified = verify_manifest(spec.get("frozen"), expected_freeze_id=spec.get("expected_freeze_id"))
    config = verified["config"]
    split = config.get("split")
    learned_through = split["validation"]["end"] if split else config["as_of"]
    return config["strategy"], data.date_param(learned_through), verified["freeze_id"], split


def _known_industries(inputs, cutoff):
    if "industries" not in inputs:
        return {}
    industries = frame(inputs, "industries", cutoff).dropna(subset=["industry"])
    return by_day(industries, "industry")


def _listed_scope(inputs, prices, cutoff, *, start=None):
    members = frame(inputs, "universe", cutoff, start=start)
    return data.listed_universe(prices, members)


def _screen_members(inputs, cutoff):
    members = frame(inputs, "universe", cutoff, start=cutoff)
    covered = not members.empty
    if "universe_status" in inputs:
        status = frame(inputs, "universe_status", cutoff, start=cutoff)
        if not status.empty:
            covered = bool(status["known"].fillna(False).iloc[0])
    if not covered or ("in_universe" in members and members["in_universe"].isna().any()):
        raise ValueError("Historical universe coverage is unknown on the screen date")
    if "in_universe" in members:
        members = members.loc[members["in_universe"]]
    return members


def _screen_scope(inputs, cutoff):
    members = _screen_members(inputs, cutoff)
    if members.empty:
        return members
    prices = frame(inputs, "prices", cutoff, start=cutoff)
    return data.listed_universe(prices, members)


def _empty_screen(cutoff, warnings=()):
    return _envelope({"as_of": cutoff.date().isoformat(), "status": "no_result",
                      "reason": "confirmed_empty_historical_universe",
                      "historical_scope": 0, "selected": 0},
                     {"selections": _selection_table([]), "boundary": _selection_table([])}, warnings)


def _selected_rows(rows, day):
    return [{"date": day, "stock_code": row["code"], **{k: v for k, v in row.items() if k != "code"}}
            for row in rows]


def _selection_table(rows):
    if rows:
        return pd.DataFrame(rows)
    return pd.DataFrame({"date": pd.Series(dtype="datetime64[ns]"), "stock_code": pd.Series(dtype=str)})


def _screen_rule(rule, inputs, cutoff, *, ties="cash", extra_warnings=()):
    (engine,) = screen_modules("screen_engine")
    if ties not in {"cash", "code"}:
        raise ValueError("ties must be cash or code")
    rule = {**rule, "date": cutoff.date().isoformat()}
    _, names = engine.validate(rule)
    members = _screen_scope(inputs, cutoff)
    scope = members["stock_code"].tolist()
    if rule["pool"]["type"] == "custom":
        scope = sorted(set(scope) & set(engine.codes(rule["pool"]["codes"])))
    if not scope:
        return _empty_screen(cutoff, extra_warnings)
    day = cutoff.date()
    factor_df = data.decision_factors(data.required_table(inputs, "factors"), cutoff, start=cutoff)
    daily = panels(factor_df, names).get(day, {})
    labels_by_day = _known_industries(inputs, cutoff)
    if rule.get("industry") in {"snapshot", "mcp-sw1", "mcp-zx1"} and day not in labels_by_day:
        raise ValueError("Missing point-in-time industry labels on the screen date")
    screen = engine.calculate(rule, {name: daily.get(name, {}) for name in names}, scope,
                              labels_by_day.get(day, {}))
    selected = list(screen["candidates"])
    if ties == "code":
        selected.extend(screen["boundary"][:screen["remaining_slots"]])
    summary = {key: val for key, val in screen.items() if key not in {"candidates", "boundary"}}
    summary.update(as_of=rule["date"], selected=len(selected), historical_scope=len(scope))
    tables = {"selections": _selection_table(_selected_rows(selected, cutoff)),
              "boundary": _selection_table(_selected_rows(screen["boundary"], cutoff))}
    return _envelope(summary, tables, extra_warnings)


def run_strategy_backtest(spec, inputs):
    """Replay an RC10 screen-v2 recipe on explicitly dated inputs without publishing artifacts."""
    engine, screen, report = screen_modules("backtest_engine", "screen_engine", "backtest")
    cutoff = data.date_param(spec["as_of"])
    config = dict(spec["backtest"])
    start, end = (data.date_param(config[key]) for key in ("start", "end"))
    if start > end or end > cutoff:
        raise ValueError("Require backtest.start <= backtest.end <= as_of")
    _validate_backtest(config)
    calendar = backtest_calendar(inputs, end, config.pop("next_session", None))
    recent = config.get("recent", 20)
    _, signals = engine.schedule(calendar, start.date(), end.date(), config.get("frequency", "weekly"),
                                 config.get("delay", 1), config.get("every_n", 1))
    executable = {day for day, fill in signals.items() if fill is not None and fill <= end.date()}
    rule = {**spec["rule"], "date": config["start"]}
    _, names = screen.validate(rule)
    prices = frame(inputs, "prices", end, start=start)
    members = _listed_scope(inputs, prices, end, start=start)
    universe = {date.date(): rows["stock_code"].tolist() for date, rows in members.groupby("date")}
    factors = data.decision_factors(data.required_table(inputs, "factors"), end, start=start)
    same_day = panels(factors[factors["date"].isin(pd.to_datetime(sorted(executable)))], names)
    factor_map = {day: {name: same_day.get(day, {}).get(name, {}) for name in names} for day in executable}
    market, warnings = market_map(prices, config.get("price", "close"))
    benchmark = None
    if "benchmark" in inputs:
        values = frame(inputs, "benchmark", end, start=start)
        benchmark = {row.date.date(): float(row.adj_close) for row in values.itertuples()
                     if pd.notna(row.adj_close)}
    ledger = engine.run(rule, config, calendar, market, factor_map, universe,
                        benchmark=benchmark, industries=_known_industries(inputs, end))
    performance = report.performance(ledger["daily"], recent)
    summary = {**performance[0], "status": "evaluated", "engine": engine.VERSION,
               "as_of": spec["as_of"], "start": config["start"], "end": config["end"],
               "final_nav": ledger["daily"][-1]["nav"], "trade_count": len(ledger["trades"]),
               "signal_count": len(ledger["signals"]), "benchmark_status": ledger["benchmark_status"]}
    tables = {key: dated_records(ledger[key]) for key in ("daily", "trades", "positions", "signals")}
    tables["performance"] = dated_records(performance)
    return _envelope(summary, tables, warnings)


def _old_frozen(strategy):
    from shared.factor_selection_engine import FrozenSelectionSpec, verify_frozen_spec

    rules = strategy["downstream_rules"]
    raw = rules.get("frozen_spec", rules)
    kwargs = {**raw, "selected_factors": tuple(raw["selected_factors"]),
              "train_range": tuple(raw["train_range"]),
              "val_range": tuple(raw["val_range"]) if raw.get("val_range") is not None else None,
              "baseline_factors": tuple(raw.get("baseline_factors", ()))}
    if "min_factor_availability" not in raw:
        raise ValueError("Legacy frozen spec must explicitly bind min_factor_availability")
    frozen = FrozenSelectionSpec(**kwargs)
    verify_frozen_spec(frozen)
    return frozen


def _legacy_factor_screen(strategy, inputs, cutoff):
    (bridge,) = screen_modules("screening_bridge")
    frozen = _old_frozen(strategy)
    if cutoff <= data.date_param(frozen.selection_as_of):
        raise ValueError("Screen date must follow the RC10 factor-selection freeze")
    universe = _screen_scope(inputs, cutoff)
    if universe.empty:
        return _empty_screen(cutoff)
    factors = data.decision_factors(data.required_table(inputs, "factors"), cutoff, start=cutoff)
    day = cutoff.date().isoformat()
    screen = strategy.get("screen", {})
    minimum = screen.get("minimum", 20)
    recipe = bridge.synthesize_from_frozen_rules(
        strategy["downstream_rules"], frame_date_strings(factors), dates=[day],
        universe_by_date={day: universe["stock_code"].tolist()},
        scoring_mode=screen.get("scoring_mode", "exact_selection_recipe"), min_stocks=minimum,
    )
    if recipe["mode"] == "single_factor_direct_screen":
        factor_id, direction = recipe["single_factor"], recipe["single_direction"]
        screen_inputs = inputs
    else:
        factor_id, direction = bridge.COMPOSITE_FACTOR_ID, "descending"
        derived = [{"date": cutoff, "stock_code": code, "factor": factor_id,
                    "value": value, "available_date": cutoff}
                   for code, value in recipe["scores_by_date"].get(day, {}).items()]
        screen_inputs = {**inputs, "factors": pd.DataFrame(derived, columns=data.SCHEMAS["factors"])}
    rule = {"pool": {"type": "authorized"}, "industry": screen.get("industry", "off"),
            "minimum": minimum, "top": screen.get("top", 20),
            "score": [{"id": factor_id, "direction": direction, "weight": "1"}]}
    result = _screen_rule(rule, screen_inputs, cutoff, ties=screen.get("ties", "cash"),
                          extra_warnings=recipe["warnings"])
    result["summary"]["routing_mode"] = recipe["mode"]
    result["tables"]["reconciliation"] = dated_records(recipe["reconciliation"])
    result["tables"]["coverage"] = dated_records(recipe["coverage_log"])
    return result


def _legacy_factor_evaluation(strategy, inputs, start, cutoff):
    from shared.factor_lab_engine import SnapshotMeta
    from shared.factor_selection_engine import evaluate_frozen_selection

    frozen = _old_frozen(strategy)
    if start <= data.date_param(frozen.selection_as_of):
        raise ValueError("Evaluation start must follow the RC10 factor-selection freeze")
    prices = frame(inputs, "prices", cutoff, start=start)
    listed = _listed_scope(inputs, prices, cutoff, start=start)
    factors = data.decision_factors(data.required_table(inputs, "factors"), cutoff, start=start)
    factors = factors.merge(listed, on=["date", "stock_code"], validate="many_to_one")
    dates = frame(inputs, "calendar", cutoff, start=start)["date"].dt.strftime("%Y-%m-%d").tolist()
    if not dates:
        raise ValueError("Evaluation calendar has no sessions in the evaluation interval")
    prices["listed"] = prices["listed"].astype(float)
    config, directions = _research_config(strategy, frozen)
    exposures = None
    if "exposures" in inputs:
        exposures = frame_date_strings(frame(inputs, "exposures", cutoff, start=start))
    benchmark = None
    if "benchmark" in inputs:
        benchmark = frame_date_strings(frame(inputs, "benchmark", cutoff, start=start))
        benchmark = benchmark.rename(columns={"adj_close": "close"})
    result = evaluate_frozen_selection(
        frozen, frame_date_strings(factors), frame_date_strings(prices),
        eval_start=start.date().isoformat(), eval_end=cutoff.date().isoformat(), config=config,
        calendar=dates, exposures_df=exposures, benchmark_df=benchmark,
        universes={frozen.universe: frame_date_strings(listed.assign(in_universe=True))},
        snapshot_meta=SnapshotMeta(as_of_date=cutoff.date().isoformat(), calendar_through=dates[-1]),
        all_candidate_directions=directions,
    )
    return _envelope({"status": result.status, "eval_range": list(result.eval_range)},
                     {"comparison": result.comparison_table, "per_factor_oos": result.per_factor_oos,
                      "coverage": result.composite_coverage_log}, result.warnings)


def _timing(strategy, inputs, cutoff, *, start=None):
    from shared.stock_timing.events import evaluate_events
    from shared.stock_timing.indicators import compute_indicators
    from shared.stock_timing.signals import screen

    timing = strategy["timing"]
    prices = frame(inputs, "prices", cutoff, start=start)
    scope = _listed_scope(inputs, prices, cutoff, start=start).assign(scope_member=True)
    prices = prices.merge(scope, on=["date", "stock_code"], how="left", validate="one_to_one")
    prices["scope_member"] = prices["scope_member"].eq(True)
    prices["close"] = prices["adj_close"]
    prices["valid"] = prices["listed"].fillna(False) & prices["close"].gt(0)
    calendar = frame(inputs, "calendar", cutoff, start=start)["date"].tolist()
    bars = compute_indicators(prices, as_of=cutoff, trading_dates=calendar,
                              timeframe=timing.get("timeframe", "D"), config=timing.get("indicators"))
    rules = dict(timing["rule"])
    pool = rules.get("pool", {})
    if "column" in pool or "calendar" in rules:
        raise ValueError("Timing pool column and calendar come from the input tables")
    rules["pool"] = {**pool, "column": "scope_member"}
    factor_snapshot = None
    if "factors" in inputs:
        factors = data.visible_factors(data.required_table(inputs, "factors"), cutoff, start=start)
        keys = ["date", "stock_code"]
        values = factors.pivot(index=keys, columns="factor", values="value")
        announced = factors.groupby(keys)["available_date"].max().rename("available_at")
        factor_snapshot = values.join(announced).reset_index()
    signals = screen(bars, rules, as_of=cutoff, factors=factor_snapshot)
    view = signals if start is not None else signals[signals["date"].eq(cutoff)]
    selections = view.loc[view["selected"], ["date", "stock_code"]].reset_index(drop=True)
    summary = {"status": "evaluated" if start is not None else "screened", "selected": len(selections)}
    tables = {"selections": selections, "signals": view.reset_index(drop=True)}
    if start is not None:
        signals.attrs.update(timing.get("event_options", {}))
        if "benchmark" in inputs:
            benchmark = frame(inputs, "benchmark", cutoff, start=start).rename(columns={"adj_close": "close"})
            prices.attrs["benchmark"] = benchmark.assign(valid=benchmark["close"].gt(0))
        report = evaluate_events(signals, prices, as_of=cutoff, calendar=calendar,
                                 horizons=timing.get("horizons", (5, 10, 20, 60)))
        tables.update(events=dated_records(report["events"]), event_summary=pd.DataFrame(report["summary"]))
        summary.update(event_counts=report["event_counts"], event_metadata=report["metadata"])
    return _envelope(summary, tables)


def _kind(strategy):
    routes = [key for key in ("rule", "downstream_rules", "timing", "pattern_rule") if key in strategy]
    if len(routes) != 1:
        raise ValueError("Frozen strategy requires exactly one of rule, downstream_rules, timing or pattern_rule")
    return routes[0]


def screen_frozen(spec, inputs):
    strategy, frozen_day, freeze_id, _ = _strategy(spec)
    cutoff = data.date_param(spec["as_of"])
    if cutoff < frozen_day:
        raise ValueError("Screen as_of precedes the strategy freeze")
    kind = _kind(strategy)
    if kind == "pattern_rule":
        from .pattern import score_patterns

        members = _screen_members(inputs, cutoff)
        if members.empty:
            result = _empty_screen(cutoff)
            result["summary"]["scored_rows"] = 0
            result["tables"]["scores"] = _selection_table([]).assign(score=pd.Series(dtype=float))
        else:
            scoped = {**inputs, "universe": members, "factors": data.visible_factors(
                data.required_table(inputs, "factors"), cutoff, start=cutoff,
            )}
            result = score_patterns({"as_of": spec["as_of"], "start": spec["as_of"], "rule": strategy[kind]}, scoped)
            result["summary"]["scored_rows"] = int(result["tables"]["scores"]["score"].notna().sum())
    elif kind == "timing":
        result = _empty_screen(cutoff) if _screen_scope(inputs, cutoff).empty else _timing(strategy, inputs, cutoff)
    elif kind == "downstream_rules":
        result = _legacy_factor_screen(strategy, inputs, cutoff)
    else:
        result = _screen_rule(strategy["rule"], inputs, cutoff, ties=strategy.get("backtest", {}).get("ties", "cash"))
    result["summary"].update(freeze_id=freeze_id)
    return result


def _validate_backtest(config):
    allowed = {"start", "end", "frequency", "delay", "every_n", "price", "capital",
               "buy_bps", "sell_bps", "ties", "benchmark", "recent", "next_session"}
    if not isinstance(config, dict) or set(config) - allowed:
        raise ValueError("Invalid RC10 backtest configuration fields")
    start, end = (data.date_param(config[key]) for key in ("start", "end"))
    if start > end:
        raise ValueError("backtest.start exceeds backtest.end")
    frequency = config.get("frequency", "weekly")
    if frequency not in {"daily", "weekly", "biweekly", "monthly", "quarterly", "every_n"}:
        raise ValueError("Invalid RC10 rebalance frequency")
    for key, default in (("delay", 1), ("every_n", 1), ("recent", 20)):
        value = config.get(key, default)
        if type(value) is not int or value < 1:
            raise ValueError(f"backtest.{key} must be a positive integer")
    if config.get("ties", "cash") not in {"cash", "code"} or config.get("price", "close") not in {"close", "open", "vwap"}:
        raise ValueError("Invalid RC10 backtest price or tie policy")
    for key, default in (("capital", 1_000_000), ("buy_bps", 0), ("sell_bps", 0)):
        value = config.get(key, default)
        if (type(value) not in (int, float) or not float("-inf") < value < float("inf")
                or not (value > 0 if key == "capital" else 0 <= value < 10_000)):
            raise ValueError(f"Invalid RC10 backtest {key}")
    if "next_session" in config and data.date_param(config["next_session"]) <= end:
        raise ValueError("next_session must be later than backtest.end")


def _research_config(strategy, frozen):
    from shared.factor_lab_engine import CostModel, LabConfig
    from shared.factor_selection_engine import SelectionConfig

    options = dict(strategy.get("research", {}))
    quantile_groups = options.pop("quantile_groups", 5)
    directions = options.pop("all_candidate_directions", None)
    if directions is not None:
        if not isinstance(directions, dict) or any(type(value) is not int or value not in (-1, 1)
                                                   for value in directions.values()):
            raise ValueError("research.all_candidate_directions requires directions -1 or 1")
        for factor in directions:
            data.legacy.validate_factor_id(factor)
    if "cost_model" in options:
        options["cost_model"] = CostModel(**options["cost_model"])
    lab = LabConfig(**{**options, "horizons": (frozen.target_horizon,),
                      "neutralization_modes": (frozen.neutralization_mode,), "universes": (frozen.universe,),
                      "quantiles": (quantile_groups,)})
    config = SelectionConfig(lab_config=lab, target_horizon=frozen.target_horizon,
                             universe=frozen.universe, neutralization_mode=frozen.neutralization_mode,
                             quantile_groups=quantile_groups, weighting_scheme=frozen.weighting_scheme,
                             standardize_method=frozen.standardize_method,
                             min_factor_availability=frozen.min_factor_availability)
    return config, directions


def _validate_timing(strategy, cutoff):
    from shared.stock_timing.events import _options

    timing = strategy["timing"]
    if not isinstance(timing, dict) or set(timing) - {"rule", "timeframe", "indicators", "event_options", "horizons"}:
        raise ValueError("Invalid RC10 timing configuration")
    _options(timing.get("event_options", {}), timing.get("horizons", (5, 10, 20, 60)))
    # Exercise the existing rule validator using a single synthetic session, never user tables.
    dummy = {"date": [cutoff], "stock_code": ["000001.SZ"]}
    example = {"prices": pd.DataFrame({**dummy, "adj_close": [1.0], "listed": [True]}),
               "universe": pd.DataFrame(dummy), "calendar": pd.DataFrame({"date": [cutoff]})}
    _timing(strategy, example, cutoff)


def validate_evaluate_frozen(spec):
    """Verify freeze identity, evaluation bounds and engine settings before opening test tables."""
    strategy, frozen_day, freeze_id, split = _strategy(spec)
    cutoff = data.date_param(spec["as_of"])
    kind = _kind(strategy)
    evaluation = strategy.get("evaluation", {})
    if not isinstance(evaluation, dict) or set(evaluation) - {"start", "end", "next_session"}:
        raise ValueError("Invalid strategy.evaluation fields")
    start = data.date_param(evaluation["start"]) if "start" in evaluation else frozen_day + pd.Timedelta(days=1)
    end = data.date_param(evaluation["end"]) if "end" in evaluation else cutoff
    if split:
        lower, upper = (data.date_param(split["test"][key]) for key in ("start", "end"))
        start = start if "start" in evaluation else lower
        end = end if "end" in evaluation else min(upper, cutoff)
        if start < lower or end > upper:
            raise ValueError("Evaluation falls outside the frozen test partition")
    if not frozen_day < start <= end <= cutoff:
        raise ValueError("Require learning cutoff < evaluation start <= evaluation end <= as_of")
    config = None
    if kind == "pattern_rule":
        from .pattern import _read_rule

        _read_rule({"rule": strategy[kind]})
        if not data.date_param(strategy[kind]["trained_through"]) <= frozen_day:
            raise ValueError("Pattern trained_through exceeds the learning freeze")
    elif kind == "timing":
        _validate_timing(strategy, end)
    elif kind == "downstream_rules":
        old = _old_frozen(strategy)
        if not data.date_param(old.selection_as_of) <= frozen_day:
            raise ValueError("RC10 selection_as_of exceeds the learning freeze")
        _research_config(strategy, old)
    else:
        (engine,) = screen_modules("screen_engine")
        if not isinstance(strategy.get("backtest"), dict) or not isinstance(strategy.get("rule"), dict):
            raise ValueError("Frozen ledger evaluation requires RC10 rule and backtest objects")
        _validate_backtest(strategy["backtest"])
        start_str, end_str = start.date().isoformat(), end.date().isoformat()
        engine.validate({**strategy["rule"], "date": start_str})
        config = {**strategy["backtest"], "start": start_str, "end": end_str}
        old_next = config.pop("next_session", None)
        if "next_session" in evaluation:
            config["next_session"] = evaluation["next_session"]
        elif strategy["backtest"]["end"] == end_str and old_next is not None:
            config["next_session"] = old_next
        if split and end == upper and "next_session" not in config:
            raise ValueError("Frozen evaluation through test.end requires strategy.evaluation.next_session")
        _validate_backtest(config)
    return {"strategy": strategy, "route": kind, "freeze_id": freeze_id,
            "start": start.date().isoformat(), "end": end.date().isoformat(), "backtest": config}


def evaluate_frozen(spec, inputs):
    plan = validate_evaluate_frozen(spec)
    strategy, kind, freeze_id = (plan[k] for k in ("strategy", "route", "freeze_id"))
    start, end = (data.date_param(plan[k]) for k in ("start", "end"))
    calendar = frame(inputs, "calendar", end, start=start)
    if calendar.empty:
        raise ValueError("Evaluation interval has no available test sessions")
    # The supplied partition calendar may begin after the fixed lower bound due to embargo.
    start = calendar["date"].iloc[0]
    if kind == "pattern_rule":
        from .pattern import evaluate_pattern_rule

        scoped = {**inputs, "factors": data.visible_factors(
            data.required_table(inputs, "factors"), end, start=start,
        )}
        result = evaluate_pattern_rule({"as_of": end.date().isoformat(), "start": start.date().isoformat(),
                                        "rule": strategy[kind]}, scoped)
    elif kind == "timing":
        result = _timing(strategy, inputs, end, start=start)
    elif kind == "downstream_rules":
        result = _legacy_factor_evaluation(strategy, inputs, start, end)
    else:
        config = {**plan["backtest"], "start": start.date().isoformat()}
        result = run_strategy_backtest({"as_of": spec["as_of"], "rule": strategy["rule"], "backtest": config}, inputs)
    result["summary"].update(freeze_id=freeze_id)
    return result
