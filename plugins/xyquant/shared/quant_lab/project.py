"""Storage for explicit Quant Lab projects."""

import errno
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4


_STORAGE = ".quant-lab"
_DB = "experiments.sqlite3"
_SCHEMA = (
    """CREATE TABLE project (
        id TEXT PRIMARY KEY, root TEXT NOT NULL
    )""",
    """CREATE TABLE experiments (
        id TEXT PRIMARY KEY, parent_id TEXT REFERENCES experiments(id),
        plan TEXT NOT NULL, created_at TEXT NOT NULL
    )""",
    """CREATE TABLE attempts (
        id TEXT PRIMARY KEY, experiment_id TEXT NOT NULL REFERENCES experiments(id),
        parent_attempt_id TEXT REFERENCES attempts(id), mode TEXT NOT NULL,
        started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL,
        failed_step TEXT, error TEXT
    )""",
    """CREATE TABLE steps (
        attempt_id TEXT NOT NULL REFERENCES attempts(id), id TEXT NOT NULL,
        sequence INTEGER NOT NULL, input_id TEXT NOT NULL, parameters TEXT NOT NULL,
        summary TEXT, warnings TEXT, PRIMARY KEY(attempt_id, id)
    )""",
    """CREATE TABLE freezes (
        attempt_id TEXT NOT NULL, step_id TEXT NOT NULL,
        freeze_id TEXT NOT NULL, manifest TEXT NOT NULL, context TEXT NOT NULL,
        PRIMARY KEY(attempt_id, step_id),
        FOREIGN KEY(attempt_id, step_id) REFERENCES steps(attempt_id, id)
    )""",
    """CREATE TABLE test_uses (
        attempt_id TEXT PRIMARY KEY REFERENCES attempts(id),
        step_id TEXT NOT NULL, freeze_id TEXT NOT NULL,
        start TEXT NOT NULL, end TEXT NOT NULL, consumed_at TEXT NOT NULL,
        snapshot_id TEXT
    )""",
)


class ProjectLockBusyError(ValueError):
    """Another runner currently holds the project lock."""


def _checked_path(path):
    if not isinstance(path, (str, os.PathLike)) or not os.fspath(path).strip():
        raise ValueError("provide an explicit project directory")
    candidate = Path(os.path.abspath(path))
    if candidate.resolve() != candidate:
        raise ValueError("project state paths cannot use symlinks or junctions")
    return candidate


def _state_path(root, name):
    path = _checked_path(root / _STORAGE / name)
    if path.exists() and (not path.is_file() or path.stat().st_nlink > 1):
        raise ValueError(f"unsafe project state file: {name}")
    return path


@contextmanager
def _database(root, *, create=False):
    database = _state_path(root, _DB)
    for suffix in ("-journal", "-wal", "-shm"):
        _state_path(root, _DB + suffix)
    mode = "rwc" if create else "rw"
    try:
        connection = sqlite3.connect(f"{database.as_uri()}?mode={mode}", uri=True, timeout=10)
    except sqlite3.OperationalError as exc:
        raise ValueError("cannot open Quant Lab state in the explicit project") from exc
    with closing(connection), connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA temp_store=MEMORY")
        yield connection


def _metadata(db, root):
    if db.execute("PRAGMA user_version").fetchone()[0] != 1:
        raise ValueError("missing or incompatible Quant Lab project schema")
    rows = db.execute("SELECT id, root FROM project").fetchall()
    if len(rows) != 1 or rows[0]["root"] != os.path.normcase(str(root)):
        raise ValueError("Quant Lab state belongs to another project directory")
    return {"project_id": rows[0]["id"], "project_dir": str(root), "schema_version": 1}


def init_project(project_dir):
    """Initialize the explicit directory, or open it if already initialized."""
    root = _checked_path(project_dir)
    root.mkdir(parents=True, exist_ok=True)
    _checked_path(root / _STORAGE).mkdir(exist_ok=True)
    with _database(root, create=True) as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA user_version").fetchone()[0] == 0:
            if db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                raise ValueError("existing database is not Quant Lab project state")
            for statement in _SCHEMA:
                db.execute(statement)
            db.execute("INSERT INTO project VALUES (?, ?)", (uuid4().hex, os.path.normcase(str(root))))
            db.execute("PRAGMA user_version=1")
        return _metadata(db, root)


def open_project(project_dir):
    """Open only the named project. State is bound to its original root."""
    root = _checked_path(project_dir)
    with _database(root) as db:
        return _metadata(db, root)


@contextmanager
def _run_lock(root):
    """Hold an OS lock that is released automatically if the runner exits."""
    with _state_path(root, "runner.lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt

            acquire = lambda: msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            release = lambda: msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            acquire = lambda: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            release = lambda: fcntl.flock(lock, fcntl.LOCK_UN)
        try:
            acquire()
        except OSError as exc:
            if exc.errno in {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK}:
                raise ProjectLockBusyError("a Quant Lab runner already holds the project lock") from exc
            raise
        try:
            yield
        finally:
            release()
