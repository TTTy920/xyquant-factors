from __future__ import annotations

import json
import logging
import os
import re
from datetime import date
from pathlib import Path
from threading import Lock
from typing import Any


LOGGER = logging.getLogger(__name__)
MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024
VERSION = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}\Z")
STATES = ["upDown", "downUp", "neutral", "global"]
WINDOWS = [1, 3, 5, 10, 20, 40, 60, 120]


class SnapshotUnavailable(RuntimeError):
    pass


def valid_snapshot(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise ValueError("Unsupported snapshot schema.")
    if not isinstance(value.get("version"), str) or not VERSION.fullmatch(value["version"]):
        raise ValueError("Invalid snapshot version.")
    cutoff = value["source_cutoff"]
    if date.fromisoformat(cutoff).isoformat() != cutoff:
        raise ValueError("Invalid snapshot cutoff.")
    panel, detail, signal = (value[key] for key in ("panel", "detail", "signal"))
    if not all(isinstance(part, dict) for part in (panel, detail, signal)):
        raise ValueError("Missing snapshot sections.")
    if panel["dates"][1] != cutoff or panel["states"] != STATES or panel["windows"] != WINDOWS:
        raise ValueError("Incompatible backtest coverage.")
    industries = panel["industries"]
    if len(industries) != 31 or len(set(industries)) != 31:
        raise ValueError("Expected 31 industries.")
    required_rows = {"credit", "scale", "style", *industries}
    for state in STATES:
        for days in WINDOWS:
            rows = panel["panels"][state][str(days)]
            if set(rows) != required_rows or any(len(row) != 7 for row in rows.values()):
                raise ValueError("Incomplete return panels.")
    if len(panel["effects"]["tests"]) != 2 * len(WINDOWS) * len(required_rows):
        raise ValueError("Incomplete comparison tests.")
    for state in STATES[:2]:
        for days in WINDOWS:
            names = panel["summary"]["industryLeaders"][state][str(days)]["names"]
            if not names or not set(names).issubset(industries):
                raise ValueError("Invalid industry ranking.")
    assets = detail["assetColumns"]
    expected_codes = ["H00985", "CBA00101", "000300", "932000", "399371", "399370", "000985"]
    if len(assets) != 38 or [asset["code"] for asset in assets[:7]] != expected_codes:
        raise ValueError("Incompatible episode assets.")
    episodes = detail["episodes"]
    if not episodes or any(len(row) != 10 + len(assets) for row in episodes):
        raise ValueError("Incomplete episode records.")
    if len({row[0] for row in episodes}) != len(episodes):
        raise ValueError("Duplicate episode identifiers.")
    forward = detail["forward"]
    if len(forward) != len(episodes) * len(WINDOWS) or any(len(row) != 8 + len(assets) for row in forward):
        raise ValueError("Incomplete forward returns.")
    return value


def reject_constant(value: str) -> None:
    raise ValueError(f"Non-finite JSON constant: {value}")


def signature(info: os.stat_result) -> tuple[int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)


class SnapshotStore:
    """Use one validated version per request, retaining the last good release."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = Lock()
        self._attempted: tuple[int, ...] | None = None
        self._current: dict[str, Any] | None = None

    def get(self) -> dict[str, Any]:
        with self._lock:
            try:
                target = signature(self.path.stat())
                if target != self._attempted:
                    self._attempted = target
                    with self.path.open("rb") as handle:
                        self._attempted = signature(os.fstat(handle.fileno()))
                        contents = handle.read(MAX_SNAPSHOT_BYTES + 1)
                    if len(contents) > MAX_SNAPSHOT_BYTES:
                        raise ValueError("Snapshot is too large.")
                    candidate = valid_snapshot(json.loads(contents, parse_constant=reject_constant))
                    self._current = candidate
                    LOGGER.info("Loaded snapshot %s (%s)", candidate["version"], candidate["source_cutoff"])
            except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError) as exc:
                LOGGER.warning("Snapshot unavailable or invalid (%s)", type(exc).__name__)
            if self._current is None:
                raise SnapshotUnavailable("暂无可用回测数据，请联系数据维护人员。")
            return self._current
