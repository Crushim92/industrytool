from __future__ import annotations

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
