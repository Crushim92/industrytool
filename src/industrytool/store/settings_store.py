"""Persist the user's build settings as one JSON document."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable

from industrytool.catalog.settings import Settings
from industrytool.store.db import migrate
from industrytool.store.schema import APP_MIGRATIONS


class SettingsStore:
    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], float] = time.time) -> None:
        self._db = conn
        self._clock = clock
        migrate(conn, APP_MIGRATIONS)

    def load(self) -> Settings:
        row = self._db.execute("SELECT json FROM settings WHERE id = 1").fetchone()
        return Settings() if row is None else Settings.model_validate_json(row[0])

    def save(self, settings: Settings) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO settings (id, json, updated_at) VALUES (1, ?, ?)",
            (settings.model_dump_json(), self._clock()),
        )
