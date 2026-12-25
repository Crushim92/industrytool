"""SQLite connections and a minimal versioned migration runner.

The schema version is kept in ``PRAGMA user_version``. Each migration runs in
one transaction, so a failed migration leaves the database at the previous
version.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Migration:
    version: int
    sql: str


def connect(path: Path | str, *, read_only: bool = False) -> sqlite3.Connection:
    """Open a database. ``":memory:"`` is accepted for tests."""
    if str(path) == ":memory:":
        conn = sqlite3.connect(":memory:", isolation_level=None)
    elif read_only:
        conn = sqlite3.connect(
            f"file:{Path(path).as_posix()}?mode=ro", uri=True, isolation_level=None
        )
    else:
        owner_only(Path(path))
        conn = sqlite3.connect(str(path), isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def owner_only(path: Path) -> None:
    """Make a database file and its WAL files readable by this user only, and its folder
    too if it's made here (one that was there already may be shared with others).

    The app database holds characters' login tokens. SQLite creates the -wal and -shm
    files with the database file's mode, so creating it 0600 covers them too; files
    made by older versions are tightened here.
    """
    if not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.parent.chmod(0o700)
    path.touch(mode=0o600, exist_ok=True)
    for file in (path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
        if file.exists():
            file.chmod(0o600)


def migrate(conn: sqlite3.Connection, migrations: Sequence[Migration]) -> int:
    """Apply every migration newer than the database. Returns the final version."""
    versions = [m.version for m in migrations]
    if versions != sorted(set(versions)) or (versions and versions[0] < 1):
        raise ValueError("migration versions must be unique, ascending and start at 1 or more")
    current: int = conn.execute("PRAGMA user_version").fetchone()[0]
    if versions and current > versions[-1]:
        raise RuntimeError(
            f"database schema version {current} is newer than this program ({versions[-1]})"
        )
    for migration in migrations:
        if migration.version <= current:
            continue
        try:
            conn.execute("BEGIN")
            for statement in _split_sql(migration.sql):
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {int(migration.version)}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        current = migration.version
    return current


def _split_sql(sql: str) -> list[str]:
    """Split a script into statements. Migrations must not put ';' inside literals."""
    return [s.strip() for s in sql.split(";") if s.strip()]
