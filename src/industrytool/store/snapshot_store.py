"""The latest read of each dataset for each character and corporation, as ESI sent it.

A failed read records why and keeps the last good copy.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from industrytool.store.db import migrate
from industrytool.store.schema import APP_MIGRATIONS


@dataclass(frozen=True)
class Snapshot:
    kind: str  # "character" or "corporation"
    owner_id: int
    dataset: str
    rows: int
    fetched_at: float | None  # None: never read successfully
    read_by: int | None  # the character whose login read it
    problem: str
    modified_at: float | None = None  # when EVE made the data; None: not known


class SnapshotStore:
    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], float] = time.time) -> None:
        self._db = conn
        self._clock = clock
        migrate(conn, APP_MIGRATIONS)

    def save(
        self,
        kind: str,
        owner_id: int,
        dataset: str,
        data: Any,
        rows: int,
        read_by: int,
        modified_at: float | None = None,
    ) -> None:
        self._db.execute(
            """
            INSERT OR REPLACE INTO snapshots
                (kind, owner_id, dataset, json, rows, fetched_at, read_by, problem,
                 modified_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, '', ?)
            """,
            (kind, owner_id, dataset, json.dumps(data), rows, self._clock(), read_by, modified_at),
        )

    def save_problem(
        self, kind: str, owner_id: int, dataset: str, problem: str, read_by: int | None
    ) -> None:
        self._db.execute(
            """
            INSERT INTO snapshots (kind, owner_id, dataset, json, rows, read_by, problem)
            VALUES (?, ?, ?, 'null', 0, ?, ?)
            ON CONFLICT (kind, owner_id, dataset) DO UPDATE SET
                problem = excluded.problem, read_by = excluded.read_by
            """,
            (kind, owner_id, dataset, read_by, problem),
        )

    def list(self) -> list[Snapshot]:
        rows = self._db.execute(
            """
            SELECT kind, owner_id, dataset, rows, fetched_at, read_by, problem, modified_at
            FROM snapshots ORDER BY kind, owner_id, dataset
            """
        )
        return [Snapshot(*r) for r in rows]

    def load(self, kind: str, owner_id: int, dataset: str) -> Any:
        """The last good copy, or None."""
        row = self._db.execute(
            "SELECT json FROM snapshots WHERE kind = ? AND owner_id = ? AND dataset = ?",
            (kind, owner_id, dataset),
        ).fetchone()
        return None if row is None else json.loads(row[0])

    def delete_owner(self, kind: str, owner_id: int) -> None:
        self._db.execute("DELETE FROM snapshots WHERE kind = ? AND owner_id = ?", (kind, owner_id))
