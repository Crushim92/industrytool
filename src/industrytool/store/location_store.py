"""Stations' and structures' names, and which build site each one's hangars stock."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable

from industrytool.store.db import migrate
from industrytool.store.schema import APP_MIGRATIONS


class LocationStore:
    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], float] = time.time) -> None:
        self._db = conn
        self._clock = clock
        migrate(conn, APP_MIGRATIONS)

    def names(self) -> dict[int, tuple[str, float]]:
        """Location ID -> (name, when looked up). An empty name: the lookup failed."""
        rows = self._db.execute("SELECT location_id, name, fetched_at FROM location_names")
        return {location_id: (name, at) for location_id, name, at in rows}

    def set_name(self, location_id: int, name: str) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO location_names (location_id, name, fetched_at)"
            " VALUES (?, ?, ?)",
            (location_id, name, self._clock()),
        )

    def sites(self) -> dict[int, str]:
        """Location ID -> the build site its hangars count as stock for."""
        return dict(self._db.execute("SELECT location_id, site FROM stock_locations"))

    def set_sites(self, sites: dict[int, str]) -> None:
        """Replace every assignment; a location left out counts for no site."""
        self._db.execute("BEGIN")
        try:
            self._db.execute("DELETE FROM stock_locations")
            self._db.executemany(
                "INSERT INTO stock_locations (location_id, site) VALUES (?, ?)",
                [(location_id, site) for location_id, site in sites.items() if site],
            )
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
