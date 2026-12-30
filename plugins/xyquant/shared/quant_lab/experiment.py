"""Run Quant Lab plans with project-local lineage and one-use test periods."""

import hashlib
import json
import math
from datetime import date, datetime, timedelta, timezone
from importlib import import_module
from inspect import getsourcefile
from pathlib import Path
from uuid import uuid4

import pandas as pd

from .contracts import identifier, json_copy, validate_inputs, validate_result
from .planner import FROZEN_OPERATIONS, OPERATIONS, validate_plan
from .project import _database, _run_lock, open_project


_RUNTIME_VERSION = {"protocol": 1, "pandas": pd.__version__}


class ExperimentConflictError(ValueError):
    """An existing experiment or attempt precludes starting a fresh run."""


def _now():
    return datetime.now(timezone.utc).isoformat()


def _json(value):
    return json.dumps(value, allow_nan=False, ensure_ascii=False, sort_keys=True)


def _summary_value(value):
    if isinstance(value, dict):
        return {key: _summary_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_summary_value(item) for item in value]
    if value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if getattr(value, "ndim", None) == 0:
        return _summary_value(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _operation(operation):
    if operation == "validate_evaluate_frozen":
        return import_module(".adapters", __package__).validate_evaluate_frozen
    module, function = OPERATIONS[operation]
    return getattr(import_module(f".{module}", __package__), function)


def _experiment(db, experiment_id):
    row = db.execute("SELECT * FROM experiments WHERE id = ?", (experiment_id,)).fetchone()
    if row is None:
        raise ValueError(f"experiment {experiment_id} does not exist in this project")
    return {**dict(row), "plan": json.loads(row["plan"])}


def _last_attempt(db, experiment_id):
    return db.execute(
        "SELECT * FROM attempts WHERE experiment_id = ? ORDER BY rowid DESC LIMIT 1",
        (experiment_id,),
    ).fetchone()


def _insert_experiment(db, experiment_id, plan, parent_id):
    if parent_id is not None:
        _experiment(db, identifier(parent_id, "parent_id"))
    if db.execute("SELECT 1 FROM experiments WHERE id = ?", (experiment_id,)).fetchone():
        raise ExperimentConflictError(f"experiment {experiment_id} already exists")
    db.execute("INSERT INTO experiments VALUES (?, ?, ?, ?)",
               (experiment_id, parent_id, _json(plan), _now()))


def create_experiment(project_dir, experiment_id, plan, *, parent_id=None):
    experiment_id = identifier(experiment_id, "experiment_id")
    plan = validate_plan(plan)
    root = Path(open_project(project_dir)["project_dir"])
    with _database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        _insert_experiment(db, experiment_id, plan, parent_id)
        return _experiment(db, experiment_id)


def _read_experiment(db, experiment_id):
    view = _experiment(db, experiment_id)
    view["attempts"] = [
        dict(row) for row in db.execute(
            "SELECT * FROM attempts WHERE experiment_id = ? ORDER BY rowid", (experiment_id,)
        )
    ]
    for attempt in view["attempts"]:
        attempt["steps"] = [
            {**dict(row), **{
                key: json.loads(row[key]) if row[key] is not None else None
                for key in ("summary", "warnings", "parameters")
            }}
            for row in db.execute(
                "SELECT * FROM steps WHERE attempt_id = ? ORDER BY sequence", (attempt["id"],)
            )
        ]
    view["test_uses"] = [
        dict(row) for row in db.execute(
            """SELECT test_uses.* FROM test_uses JOIN attempts ON test_uses.attempt_id = attempts.id
               WHERE attempts.experiment_id = ? ORDER BY attempts.rowid""",
            (experiment_id,),
        )
    ]
    return view


def get_experiment(project_dir, experiment_id):
    root = Path(open_project(project_dir)["project_dir"])
    with _database(root) as db:
        db.execute("BEGIN")
        return _read_experiment(db, identifier(experiment_id, "experiment_id"))


def compare_experiments(project_dir, left_id, right_id):
    root = Path(open_project(project_dir)["project_dir"])
    with _database(root) as db:
        db.execute("BEGIN")
        left = _read_experiment(db, identifier(left_id, "left_id"))
        right = _read_experiment(db, identifier(right_id, "right_id"))
    return {
        "summary": {"left": left, "right": right, "same_plan": left["plan"] == right["plan"]},
        "tables": {},
        "warnings": [],
    }


def _begin_attempt(root, experiment_id, mode, *, plan=None, parent_id=None):
    with _database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        if plan is not None:
            plan = validate_plan(plan)
            _insert_experiment(db, experiment_id, plan, parent_id)
        else:
            plan = validate_plan(_experiment(db, experiment_id)["plan"])
        previous = _last_attempt(db, experiment_id)
        if mode == "initial" and previous is not None:
            raise ExperimentConflictError("experiment already attempted; use resume or explicit new_attempt")
        if mode == "resume" and (previous is None or previous["status"] == "succeeded"):
            raise ValueError("resume requires a failed or interrupted experiment")
        if mode == "new" and previous is None:
            raise ValueError("new_attempt requires a previous attempt")
        if previous is not None and previous["status"] == "running":
            db.execute(
                "UPDATE attempts SET status = 'interrupted', finished_at = ? WHERE id = ?",
                (_now(), previous["id"]),
            )
        attempt_id = uuid4().hex
        parent_attempt_id = previous["id"] if previous is not None else None
        db.execute(
            """INSERT INTO attempts(id, experiment_id, parent_attempt_id, mode, started_at, status)
               VALUES (?, ?, ?, ?, ?, 'running')""",
            (attempt_id, experiment_id, parent_attempt_id, mode, _now()),
        )
        return plan, attempt_id


def _finish_attempt(root, attempt_id, status, step_id=None, error=None):
    with _database(root) as db:
        db.execute(
            "UPDATE attempts SET finished_at = ?, status = ?, failed_step = ?, error = ? WHERE id = ?",
            (_now(), status, step_id, error, attempt_id),
        )


def _data_id(inputs):
    from .freeze import _frame_id

    table_ids = {name: _frame_id(table) for name, table in inputs.items()}
    return hashlib.sha256(_json(table_ids).encode("utf-8")).hexdigest()


def _record_step(root, attempt_id, step_id, spec, inputs, operation, handler):
    input_id = _data_id(inputs)
    version = dict(_RUNTIME_VERSION)
    source = getsourcefile(handler if hasattr(handler, "__code__") else type(handler))
    if source and Path(source).is_file():
        version["operation_source"] = hashlib.sha256(Path(source).read_bytes()).hexdigest()
    parameters = _json({"operation": operation, "spec": spec, "version": version})
    with _database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute(
            """WITH RECURSIVE lineage(id, parent_attempt_id, mode, depth) AS (
                   SELECT id, parent_attempt_id, mode, 0 FROM attempts WHERE id = ?
                   UNION ALL
                   SELECT a.id, a.parent_attempt_id, a.mode, lineage.depth + 1
                   FROM attempts a JOIN lineage ON a.id = lineage.parent_attempt_id
                   WHERE lineage.mode = 'resume'
               )
               SELECT steps.input_id, steps.parameters
               FROM lineage JOIN steps ON steps.attempt_id = lineage.id
               WHERE steps.id = ? AND lineage.depth > 0 ORDER BY depth LIMIT 1""",
            (attempt_id, step_id),
        ).fetchone()
        if prior and (prior["input_id"], prior["parameters"]) != (input_id, parameters):
            raise ValueError(f"resume inputs or parameters changed at {step_id}; start a new attempt")
        sequence = db.execute("SELECT COUNT(*) FROM steps WHERE attempt_id = ?", (attempt_id,)).fetchone()[0]
        db.execute(
            """INSERT INTO steps(attempt_id, id, sequence, input_id, parameters)
               VALUES (?, ?, ?, ?, ?)""",
            (attempt_id, step_id, sequence, input_id, parameters),
        )
    return input_id


def _record_result(root, attempt_id, step_id, result, freeze_context=None):
    summary = json_copy(_summary_value(result["summary"]))
    with _database(root) as db:
        db.execute(
            "UPDATE steps SET summary = ?, warnings = ? WHERE attempt_id = ? AND id = ?",
            (_json(summary), _json(result["warnings"]), attempt_id, step_id),
        )
        if freeze_context is not None:
            manifest = json_copy(result["summary"].get("frozen"))
            if not isinstance(manifest, dict) or not isinstance(manifest.get("freeze_id"), str):
                raise ValueError("freeze did not return a complete manifest with freeze_id")
            if not manifest["freeze_id"]:
                raise ValueError("freeze returned an empty freeze_id")
            db.execute("INSERT INTO freezes VALUES (?, ?, ?, ?, ?)",
                       (attempt_id, step_id, manifest["freeze_id"], _json(manifest), _json(freeze_context)))
    return summary


def _read_freeze(root, step, experiment_id, attempt_id):
    reference = step.get("frozen_ref") or {
        "experiment_id": experiment_id, "attempt_id": attempt_id, "step_id": step["frozen_from"],
    }
    with _database(root) as db:
        row = db.execute(
            """SELECT freezes.* FROM freezes JOIN attempts ON freezes.attempt_id = attempts.id
               WHERE attempts.experiment_id = ? AND freezes.attempt_id = ? AND step_id = ?""",
            (reference["experiment_id"], reference["attempt_id"], reference["step_id"]),
        ).fetchone()
    if row is None:
        raise ValueError("freeze reference does not exist in this project")
    return row["freeze_id"], json.loads(row["manifest"]), json.loads(row["context"])


def _reserve_test(root, attempt_id, step_id, freeze_id, bounds):
    with _database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        used = db.execute(
            "SELECT 1 FROM test_uses WHERE start <= ? AND end >= ?",
            (bounds["end"], bounds["start"]),
        ).fetchone()
        if used:
            raise ValueError("test interval overlaps a test interval already consumed in this project")
        db.execute(
            """INSERT INTO test_uses(attempt_id, step_id, freeze_id, start, end, consumed_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (attempt_id, step_id, freeze_id, bounds["start"], bounds["end"], _now()),
        )


def _dated_slice(inputs, start, end, *, calendar_start=None, skip=None, allow_undated=False):
    tables = {}
    for name, table in inputs.items():
        if "date" not in table:
            if not allow_undated:
                raise ValueError(f"{name} cannot enter temporal isolation without date")
            tables[name] = table.copy()
            continue
        dates = table["date"]
        if not pd.api.types.is_datetime64_any_dtype(dates) or dates.dt.tz is not None:
            raise ValueError(f"{name}.date must contain timezone-naive timestamps")
        lower = calendar_start if name == "calendar" and calendar_start is not None else start
        mask = dates.le(pd.Timestamp(end))
        if lower is not None:
            mask &= dates.ge(pd.Timestamp(lower))
        if skip is not None and name != "calendar":
            mask &= ~dates.between(*skip)
        sliced = table.loc[mask].copy()
        sliced.attrs.clear()
        for column in sliced.select_dtypes(include="category"):
            sliced[column] = sliced[column].cat.remove_unused_categories()
        tables[name] = sliced
    return tables


def _split_result(result, periods, split):
    tables = result["tables"]
    for key, table in tables.items():
        period, dot, name = key.partition(".")
        if not dot or period not in periods or not name or "date" not in table:
            raise ValueError("split outputs must be dated tables named period.table")
        bounds = split[period]
        if not table["date"].between(pd.Timestamp(bounds["start"]), pd.Timestamp(bounds["end"])).all():
            raise ValueError(f"split returned out-of-period rows in {key}")
    if any(f"{period}.calendar" not in tables for period in periods):
        raise ValueError("split did not return a calendar for each requested period")
    return tables


def _period_inputs(tables, period):
    prefix = period + "."
    return {key[len(prefix):]: value.copy() for key, value in tables.items() if key.startswith(prefix)}


class _Run:
    def __init__(self, root, experiment_id, attempt_id, plan, input_loader):
        self.root = root
        self.experiment_id = experiment_id
        self.attempt_id = attempt_id
        self.plan = plan
        self.base = {key: value for key, value in plan.items() if key != "steps"}
        self.split = plan.get("split")
        self.input_loader = input_loader
        self.learning = {}
        self.results = {}
        self.warnings = []
        self.step_id = None

    def invoke(self, step_id, operation, spec, inputs, *, freeze_context=None, handler=None):
        handler = handler or _operation(operation)
        _record_step(self.root, self.attempt_id, step_id, spec, inputs, operation, handler)
        result = validate_result(handler(json_copy(spec), inputs))
        summary = _record_result(self.root, self.attempt_id, step_id, result, freeze_context)
        self.warnings.extend(result["warnings"])
        return {**result, "summary": summary}

    def execute(self, inputs):
        validate_inputs(inputs)
        if self.input_loader is not None and (not callable(self.input_loader) or not self.split or inputs):
            raise ValueError("input_loader requires a split plan and an empty inputs dictionary")
        for step in self.plan["steps"]:
            self.step_id = step["id"]
            operation = step["operation"]
            if operation == "load":
                spec = self.load_spec(step["spec"])
                handler = _operation(operation)
                result = self.invoke(
                    self.step_id, operation, spec, {key: table.copy() for key, table in inputs.items()},
                    handler=handler,
                )
                inputs = {key: table for key, table in result["tables"].items() if key != "missing_audit"}
                validate_inputs(inputs)
                _record_step(self.root, self.attempt_id, f"{self.step_id}:output", spec,
                             inputs, operation, handler)
            elif operation == "split":
                result = self.split_learning(inputs)
            elif operation == "freeze":
                result = self.freeze(step, inputs)
            elif operation in FROZEN_OPERATIONS:
                result = self.evaluate(step, inputs)
            else:
                result = self.research(step, inputs)
            self.results[self.step_id] = result
        return {
            "summary": {"experiment_id": self.experiment_id, "attempt_id": self.attempt_id,
                        "result": result["summary"]},
            "tables": result["tables"],
            "warnings": self.warnings,
        }

    def load_spec(self, step_spec):
        spec = {**step_spec, "as_of": self.base["as_of"]}
        sources = spec.get("sources", {})
        if not isinstance(sources, dict):
            raise ValueError("load sources must be a JSON object")
        directory = (self.root / sources.get("project", ".")).resolve()
        if not directory.is_relative_to(self.root):
            raise ValueError("load sources must belong to this project")
        spec["sources"] = {**sources, "project": str(directory)}
        return spec

    def load_partition(self, period):
        if self.input_loader is None:
            raise ValueError("partition loader is unavailable")
        value = validate_result(self.input_loader(period))
        tables = {name: table for name, table in value["tables"].items() if name != "missing_audit"}
        validate_inputs(tables)
        step_id = f"{self.step_id}:load:{period}"
        _record_step(self.root, self.attempt_id, step_id, {**self.base, "period": period},
                     tables, "load", self.input_loader)
        audit = dict(value["summary"])
        if "missing_audit" in value["tables"]:
            audit["missing_audit"] = value["tables"]["missing_audit"].to_dict("records")
        _record_result(self.root, self.attempt_id, step_id, {**value, "summary": audit})
        self.warnings.extend(value["warnings"])
        return tables

    def load_learning(self):
        train = self.load_partition("train")
        validation = self.load_partition("validation")
        return {
            key: pd.concat([tables[key] for tables in (train, validation) if key in tables], ignore_index=True)
            for key in sorted(train.keys() | validation.keys())
        }

    def split_learning(self, inputs):
        periods = ["train", "validation"]
        if self.input_loader is not None:
            inputs = self.load_learning()
        gap_start = date.fromisoformat(self.split["train"]["end"]) + timedelta(days=1)
        gap_end = date.fromisoformat(self.split["validation"]["start"]) - timedelta(days=1)
        learning_input = _dated_slice(
            inputs, self.split["train"]["start"], self.split["validation"]["end"],
            skip=(pd.Timestamp(gap_start), pd.Timestamp(gap_end)),
        )
        result = self.invoke(self.step_id, "split", {**self.base, "periods": periods}, learning_input)
        self.learning = _split_result(result, periods, self.split)
        return result

    def learning_inputs(self, inputs):
        if self.split:
            return {key: table.copy() for key, table in self.learning.items()}
        return _dated_slice(inputs, None, self.base["as_of"], allow_undated=True)

    def freeze(self, step, inputs):
        config = dict(step["spec"])
        if "strategy_from" in step:
            config["strategy"] = self.results[step["strategy_from"]]["summary"].get("strategy")
        if not isinstance(config.get("strategy"), dict):
            raise ValueError("freeze requires a strategy dictionary")
        context = {"plan": self.base, "config": {k: v for k, v in config.items() if k != "strategy"}}
        return self.invoke(self.step_id, "freeze", {**self.base, **config},
                           self.learning_inputs(inputs), freeze_context=context)

    def evaluate(self, step, inputs):
        trusted_id, manifest, context = _read_freeze(self.root, step, self.experiment_id, self.attempt_id)
        operation = step["operation"]
        spec = {**self.step_spec(step), "frozen": manifest, "expected_freeze_id": trusted_id}
        if operation == "screen_frozen":
            return self.invoke(self.step_id, operation, spec, self.step_inputs(step, inputs))
        if context["plan"] != self.base:
            raise ValueError("frozen record does not match the plan's original date, split and versions")
        verify_spec = {
            **context["plan"], **context["config"],
            "frozen": manifest, "expected_freeze_id": trusted_id,
        }
        if operation == "verify":
            return self.invoke(self.step_id, operation, verify_spec, self.learning_inputs(inputs))
        handler = _operation(operation)
        self.invoke(f"{self.step_id}:verify", "verify", verify_spec, self.learning_inputs(inputs))

        splitter = _operation("split")
        preflight = _operation("validate_evaluate_frozen")
        preflight_spec = {key: spec[key] for key in ("as_of", "frozen", "expected_freeze_id")}
        preflight_id = f"{self.step_id}:preflight"
        _record_step(self.root, self.attempt_id, preflight_id, preflight_spec,
                     {}, "validate_evaluate_frozen", preflight)
        preflight(json_copy(preflight_spec))
        _record_result(self.root, self.attempt_id, preflight_id,
                       {"summary": {"validated": True}, "warnings": []})
        bounds = self.split["test"]
        _reserve_test(self.root, self.attempt_id, self.step_id, trusted_id, bounds)
        if self.input_loader is not None:
            inputs = self.load_partition("test")
        calendar_start = (date.fromisoformat(self.split["validation"]["end"]) + timedelta(days=1)).isoformat()
        access_input = _dated_slice(inputs, bounds["start"], bounds["end"], calendar_start=calendar_start)
        with _database(self.root) as db:
            db.execute("UPDATE test_uses SET snapshot_id = ? WHERE attempt_id = ?",
                       (_data_id(access_input), self.attempt_id))
        test_split = self.invoke(f"{self.step_id}:split", "split", {**self.base, "periods": ["test"]},
                                 access_input, handler=splitter)
        access_tables = _split_result(test_split, ["test"], self.split)
        return self.invoke(self.step_id, operation, spec, _period_inputs(access_tables, "test"),
                           handler=handler)

    def step_spec(self, step):
        period = step.get("period")
        cutoff = self.split[period]["end"] if period else self.base["as_of"]
        spec = {**step["spec"], "as_of": cutoff}
        if period:
            spec["period"] = period
        return spec

    def step_inputs(self, step, inputs):
        period = step.get("period")
        if period:
            tables = _period_inputs(self.learning, period)
        else:
            tables = self.learning_inputs(inputs)
        if "from_step" in step:
            upstream = self.results[step["from_step"]]["tables"]
            if set(upstream).intersection(tables):
                raise ValueError("upstream outputs cannot replace input tables")
            tables.update({key: table.copy() for key, table in upstream.items()})
        return tables

    def research(self, step, inputs):
        return self.invoke(self.step_id, step["operation"], self.step_spec(step), self.step_inputs(step, inputs))


def _run(project_dir, experiment_id, inputs, mode, input_loader, *, plan=None, parent_id=None):
    root = Path(open_project(project_dir)["project_dir"])
    identifier(experiment_id, "experiment_id")
    with _run_lock(root):
        plan, attempt_id = _begin_attempt(root, experiment_id, mode, plan=plan, parent_id=parent_id)
        runner = _Run(root, experiment_id, attempt_id, plan, input_loader)
        try:
            result = runner.execute(inputs)
        except BaseException as exc:
            status = "failed" if isinstance(exc, Exception) else "interrupted"
            _finish_attempt(root, attempt_id, status, runner.step_id,
                            f"{type(exc).__name__}: {exc}"[:4096])
            raise
        _finish_attempt(root, attempt_id, "succeeded")
        return result


def run_experiment(project_dir, experiment_id, inputs, *, new_attempt=False, input_loader=None,
                   plan=None, parent_id=None):
    """Run a saved experiment, or atomically create one with its first attempt."""
    if type(new_attempt) is not bool:
        raise ValueError("new_attempt must be a boolean")
    if plan is None and parent_id is not None:
        raise ValueError("parent_id requires a plan for the new experiment")
    if plan is not None and new_attempt:
        raise ValueError("new_attempt requires a previously attempted experiment")
    return _run(project_dir, experiment_id, inputs, "new" if new_attempt else "initial", input_loader,
                plan=plan, parent_id=parent_id)


def resume_experiment(project_dir, experiment_id, inputs, *, input_loader=None):
    """Rerun a failed or interrupted attempt, checking prior input identities."""
    return _run(project_dir, experiment_id, inputs, "resume", input_loader)
