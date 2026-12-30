"""Content-bound strategy manifests with verification against a trusted ID."""

import hashlib
import hmac
import json
import re

import numpy as np
import pandas as pd

from .contracts import json_copy
from .isolation import _ENDPOINTS, _dates, _day, _split_intervals


_SCHEMA = "quant-lab/frozen-strategy/v1"
_ID = re.compile(r"[0-9a-f]{64}")
_CONTROLS = {"frozen", "expected_freeze_id", "data_version"}


def _json(value):
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("frozen configuration must be finite JSON data") from exc


def _cell(value):
    """Encode supported scalar cells without coercing strings, timestamps or numbers."""
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, (pd.Timestamp, np.datetime64)):
        return ["timestamp", pd.Timestamp(value).isoformat()] if not pd.isna(value) else None
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        return ["float", float(value).hex()]
    if isinstance(value, str):
        return value
    if isinstance(value, tuple):
        return [_cell(item) for item in value]
    raise ValueError(f"unsupported snapshot cell type: {type(value).__name__}")


def _frame_id(frame):
    if not isinstance(frame, pd.DataFrame) or not frame.columns.is_unique or any(
        not isinstance(column, str) for column in frame.columns
    ):
        raise ValueError("freeze inputs must be DataFrames with unique string columns")
    digest = hashlib.sha256()
    dtypes = []
    for column in frame:
        dtype = frame[column].dtype
        if isinstance(dtype, pd.CategoricalDtype):
            dtypes.append([str(dtype), dtype.ordered, [_cell(item) for item in dtype.categories]])
        else:
            dtypes.append(str(dtype))
    digest.update(_json([list(frame.columns), dtypes, list(frame.index.names), len(frame)]))
    for index, row in zip(frame.index, frame.itertuples(index=False, name=None)):
        digest.update(b"\n")
        digest.update(_json([_cell(index), [_cell(value) for value in row]]))
    return digest.hexdigest()


def _snapshot(config, inputs, data_version):
    if not isinstance(inputs, dict) or not inputs or any(
        not isinstance(name, str) or not name for name in inputs
    ):
        raise ValueError("freeze requires non-empty named snapshot tables")
    as_of = _day(config["as_of"], "as_of")
    split = config.get("split")
    intervals = {}
    if split is None:
        if any(name.startswith("test.") for name in inputs):
            raise ValueError("test tables cannot enter a learning freeze")
    else:
        intervals = _split_intervals(split, as_of)
        if any(not name.startswith(("train.", "validation.")) for name in inputs):
            raise ValueError("split freeze accepts only train.* and validation.* learning tables")
    if data_version is not None and (not isinstance(data_version, str) or not data_version.strip()):
        raise ValueError("data_version must be a non-empty string")
    tables = {}
    for name in sorted(inputs):
        frame = inputs[name]
        if not isinstance(frame, pd.DataFrame) or not frame.columns.is_unique or "date" not in frame:
            raise ValueError(f"freeze table {name} needs a unique date column")
        date = _dates(frame["date"], f"{name}.date")
        period, _, table_name = name.partition(".")
        start, end = intervals.get(period, (None, as_of))
        if (start is not None and date.lt(start).any()) or date.gt(end).any():
            raise ValueError(f"{name} contains dates outside the learning snapshot")
        extra_endpoints = split.get("endpoint_columns", {}).get(table_name, []) if split else []
        for column in ("available_date", *_ENDPOINTS, *extra_endpoints):
            if column in frame and not _dates(frame[column], f"{name}.{column}").le(end).all():
                raise ValueError(f"{name} contains unobservable data for the freeze: {column}")
        tables[name] = _frame_id(frame)
    content_id = hashlib.sha256(_json(tables)).hexdigest()
    return {"version": data_version or content_id, "content_id": content_id, "tables": tables}


def _result(manifest):
    return {"summary": {"frozen": manifest}, "tables": {}, "warnings": []}


def freeze_spec(spec, inputs):
    """Bind the complete configuration to the learning snapshot supplied by the caller."""
    _day(spec.get("as_of"), "as_of")
    if not isinstance(spec.get("strategy"), dict) or not spec["strategy"]:
        raise ValueError("strategy must be a non-empty JSON object")
    if "frozen" in spec or "expected_freeze_id" in spec:
        raise ValueError("verification controls cannot be used to create a freeze")
    configuration = json_copy({key: value for key, value in spec.items() if key not in _CONTROLS})
    manifest = {
        "schema": _SCHEMA,
        "config": configuration,
        "snapshot": _snapshot(configuration, inputs, spec.get("data_version")),
    }
    manifest["freeze_id"] = hashlib.sha256(_json(manifest)).hexdigest()
    return _result(manifest)


def verify_manifest(manifest, *, expected_freeze_id):
    """Return a verified copy of the manifest without reading any data tables."""
    if not isinstance(expected_freeze_id, str) or not _ID.fullmatch(expected_freeze_id):
        raise ValueError("expected_freeze_id must come from the trusted freeze record")
    if not isinstance(manifest, dict) or set(manifest) != {"schema", "config", "snapshot", "freeze_id"}:
        raise ValueError("invalid freeze manifest")
    if manifest["schema"] != _SCHEMA:
        raise ValueError("unknown freeze manifest schema")
    claimed_id = manifest["freeze_id"]
    payload = {key: value for key, value in manifest.items() if key != "freeze_id"}
    actual_id = hashlib.sha256(_json(payload)).hexdigest()
    if claimed_id != actual_id or not hmac.compare_digest(expected_freeze_id, actual_id):
        raise ValueError("freeze manifest ID mismatch")
    configuration = manifest["config"]
    if (
        not isinstance(configuration, dict)
        or not isinstance(configuration.get("strategy"), dict)
        or not configuration["strategy"]
    ):
        raise ValueError("freeze manifest is missing its strategy configuration")
    as_of = _day(configuration.get("as_of"), "frozen as_of")
    if "split" in configuration:
        _split_intervals(configuration["split"], as_of)
    snapshot = manifest["snapshot"]
    if (
        not isinstance(snapshot, dict)
        or set(snapshot) != {"version", "content_id", "tables"}
        or not isinstance(snapshot["version"], str)
        or not snapshot["version"].strip()
        or not isinstance(snapshot["tables"], dict)
        or not snapshot["tables"]
        or any(
            not isinstance(name, str) or not name or not isinstance(digest, str) or not _ID.fullmatch(digest)
            for name, digest in snapshot["tables"].items()
        )
        or snapshot["content_id"] != hashlib.sha256(_json(snapshot["tables"])).hexdigest()
    ):
        raise ValueError("invalid learning snapshot in freeze manifest")
    return json_copy(manifest)


def verify_spec(spec, inputs):
    """Verify the trusted manifest, supplied configuration and learning data."""
    as_of = _day(spec.get("as_of"), "as_of")
    manifest = verify_manifest(spec.get("frozen"), expected_freeze_id=spec.get("expected_freeze_id"))
    configuration = manifest["config"]
    if _day(configuration.get("as_of"), "frozen as_of") != as_of:
        raise ValueError("freeze as_of mismatch")
    for key, value in spec.items():
        if key not in _CONTROLS and (key not in configuration or _json(configuration[key]) != _json(value)):
            raise ValueError(f"freeze configuration mismatch: {key}")
    actual_snapshot = _snapshot(configuration, inputs, spec.get("data_version"))
    if _json(actual_snapshot) != _json(manifest["snapshot"]):
        raise ValueError("freeze learning snapshot or data_version mismatch")
    return _result(manifest)
