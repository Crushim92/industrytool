"""Persist stockpiles: units of each item held at each build site."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Mapping

from industrytool.store.db import migrate
from industrytool.store.schema import APP_MIGRATIONS


class StockStore:
    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], float] = time.time) -> None:
        self._db = conn
        self._clock = clock
        migrate(conn, APP_MIGRATIONS)

    def sites(self) -> dict[str, float]:
        """Site name -> when its stock last changed."""
        return dict(self._db.execute("SELECT site, updated_at FROM stockpiles ORDER BY site"))

    def load(self, site: str) -> dict[int, int]:
        rows = self._db.execute("SELECT type_id, quantity FROM stock_items WHERE site = ?", (site,))
        return dict(rows)

    def load_all(self) -> dict[str, dict[int, int]]:
        result: dict[str, dict[int, int]] = {s: {} for s in self.sites()}
        for site, type_id, quantity in self._db.execute(
            "SELECT site, type_id, quantity FROM stock_items"
        ):
            result[site][type_id] = quantity
        return result

    def save(self, site: str, quantities: Mapping[int, int], *, add: bool = False) -> None:
        """Replace the site's stock with ``quantities``, or add them to it."""
        site = site.strip()
        if not site:
            raise ValueError("a stockpile needs a site name")
        current = self.load(site) if add else {}
        for type_id, quantity in quantities.items():
            current[type_id] = current.get(type_id, 0) + quantity
        self._db.execute("BEGIN")
        try:
            self._db.execute(
                "INSERT OR REPLACE INTO stockpiles (site, updated_at) VALUES (?, ?)",
                (site, self._clock()),
            )
            self._db.execute("DELETE FROM stock_items WHERE site = ?", (site,))
            self._db.executemany(
                "INSERT INTO stock_items (site, type_id, quantity) VALUES (?, ?, ?)",
                [(site, t, q) for t, q in current.items() if q > 0],
            )
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def delete(self, site: str) -> None:
        self._db.execute("DELETE FROM stockpiles WHERE site = ?", (site,))
