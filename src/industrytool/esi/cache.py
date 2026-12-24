"""SQLite-backed HTTP cache holding ETag, Last-Modified and Expires per request."""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path

from industrytool.store.db import owner_only

_SCHEMA = """
CREATE TABLE IF NOT EXISTS http_cache (
    cache_key     TEXT PRIMARY KEY,
    etag          TEXT,
    last_modified TEXT,
    expires_at    REAL NOT NULL,
    headers_json  TEXT NOT NULL,
    body          BLOB NOT NULL
)
"""


@dataclass(frozen=True)
class CacheEntry:
    etag: str | None
    last_modified: str | None
    expires_at: float  # unix seconds
    headers_json: str
    body: bytes


class HttpCache:
    """Small key/value store. Pass ``":memory:"`` for tests."""

    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            # Will hold characters' data once logged-in reads are cached.
            owner_only(Path(path))
        # Shared by the threads that fetch pages in parallel; the lock serializes use.
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._lock = threading.Lock()
        self._db.execute(_SCHEMA)
        self._db.commit()

    def get(self, key: str) -> CacheEntry | None:
        with self._lock:
            row = self._db.execute(
                "SELECT etag, last_modified, expires_at, headers_json, body "
                "FROM http_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
        return None if row is None else CacheEntry(*row)

    def put(self, key: str, entry: CacheEntry) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO http_cache "
                "(cache_key, etag, last_modified, expires_at, headers_json, body) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    key,
                    entry.etag,
                    entry.last_modified,
                    entry.expires_at,
                    entry.headers_json,
                    entry.body,
                ),
            )
            self._db.commit()

    def close(self) -> None:
        self._db.close()
