from __future__ import annotations

import stat
from pathlib import Path

import pytest

from industrytool.store import Migration, connect, migrate


def test_migrations_apply_in_order_once() -> None:
    conn = connect(":memory:")
    migrations = [
        Migration(1, "CREATE TABLE a (x INTEGER)"),
        Migration(2, "ALTER TABLE a ADD COLUMN y INTEGER; INSERT INTO a VALUES (1, 2)"),
    ]
    assert migrate(conn, migrations) == 2
    assert migrate(conn, migrations) == 2  # second run does nothing
    assert conn.execute("SELECT x, y FROM a").fetchall() == [(1, 2)]


def test_failed_migration_rolls_back() -> None:
    conn = connect(":memory:")
    migrate(conn, [Migration(1, "CREATE TABLE a (x INTEGER)")])
    with pytest.raises(Exception, match="no such table"):
        migrate(
            conn,
            [
                Migration(1, "CREATE TABLE a (x INTEGER)"),
                Migration(2, "CREATE TABLE b (y INTEGER); INSERT INTO missing VALUES (1)"),
            ],
        )
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables == {"a"}


def test_newer_database_is_refused() -> None:
    conn = connect(":memory:")
    conn.execute("PRAGMA user_version = 5")
    with pytest.raises(RuntimeError, match="newer"):
        migrate(conn, [Migration(1, "SELECT 1")])


def test_bad_migration_list() -> None:
    with pytest.raises(ValueError):
        migrate(connect(":memory:"), [Migration(2, "SELECT 1"), Migration(1, "SELECT 1")])


def test_databases_are_readable_by_their_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "data" / "app.sqlite3"
    path.parent.mkdir()
    path.parent.chmod(0o775)
    connect(path).execute("CREATE TABLE t (x)")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    # A folder that was there already may be shared: only one the app makes is closed.
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o775
    connect(tmp_path / "made" / "app.sqlite3").close()
    assert stat.S_IMODE((tmp_path / "made").stat().st_mode) == 0o700
    wal = path.with_name(path.name + "-wal")
    assert not wal.exists() or stat.S_IMODE(wal.stat().st_mode) == 0o600

    path.chmod(0o644)  # made by an older version
    connect(path).close()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
