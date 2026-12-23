"""Detect new SDE releases and keep the local static-data database current.

How CCP publishes the SDE (https://developers.eveonline.com/docs/services/static-data/,
checked 2026-12-16), and what we do about each point:

- ``{base}/{tenant}/latest/`` redirects to the current release's manifest. Its
  ``release`` field identifies the release; build numbers are not unique.
- Each table in the manifest has a ``version`` that changes only when that
  table's data changes. We download a table only if its version is new to us,
  and skip the rebuild entirely if none of our tables changed.
- Every URL in a manifest points into that one release, so a release landing
  mid-download cannot mix files.
- Only the current and previous releases are kept online, so we never rely on
  older URLs.
- ETag/If-None-Match is supported; we send it on the manifest check.

Layout under ``sde_dir``: ``sde.sqlite3`` (live data), ``state.json`` (what is
live and what was last seen), ``tables/{table}-{version}.jsonl.gz`` (download
cache).
"""

from __future__ import annotations

import gzip
import json
import logging
import os
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx

from industrytool import __version__
from industrytool.config import Config
from industrytool.sde.importer import (
    MIN_ROWS,
    REQUIRED_TABLES,
    SCHEMA_VERSION,
    ReleaseInfo,
    build_database,
)

log = logging.getLogger(__name__)

DATABASE_NAME = "sde.sqlite3"
STATE_NAME = "state.json"


class SdeSyncError(Exception):
    """The SDE service or its manifest could not be used. Nothing was changed."""


@dataclass(frozen=True)
class TableInfo:
    version: str
    jsonl_url: str


@dataclass(frozen=True)
class Manifest:
    release: str
    build_number: int
    release_date: str
    tables: dict[str, TableInfo]

    @property
    def info(self) -> ReleaseInfo:
        return ReleaseInfo(self.release, self.build_number, self.release_date)


@dataclass
class SyncState:
    """Persisted between runs as ``state.json``."""

    live_release: str | None = None  # release the live database was built from
    live_build_number: int | None = None
    live_release_date: str | None = None
    table_versions: dict[str, str] = field(default_factory=dict)  # of the live database
    seen_release: str | None = None  # newest release checked (may equal live_release)
    checked_at: float | None = None
    imported_at: float | None = None
    manifest_etag: str | None = None
    # Changes reported by CCP in releases since the previous import, for the UI.
    recent_changes: list[dict[str, Any]] = field(default_factory=list)
    schema_changes: list[dict[str, Any]] = field(default_factory=list)
    schema_version: int | None = None  # our importer's schema when the live DB was built


@dataclass(frozen=True)
class CheckResult:
    latest_release: str
    live_release: str | None
    changed_tables: tuple[str, ...]  # tables we use whose version differs from the live data

    @property
    def update_needed(self) -> bool:
        """No usable live data, or a table we use changed."""
        return self.live_release is None or bool(self.changed_tables)


def parse_manifest(raw: Any) -> Manifest:
    try:
        tables = {
            name: TableInfo(version=str(t["version"]), jsonl_url=str(t["jsonl"]["url"]))
            for name, t in raw["tables"].items()
        }
        return Manifest(
            release=str(raw["release"]),
            build_number=int(raw["buildNumber"]),
            release_date=str(raw["releaseDate"]),
            tables=tables,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SdeSyncError(f"unexpected SDE manifest format: {exc!r}") from exc


class SdeSync:
    def __init__(
        self,
        config: Config,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        min_rows: Mapping[str, int] = MIN_ROWS,
    ) -> None:
        self._cfg = config.sde
        self._min_rows = min_rows
        self._dir = config.storage.sde_dir
        self._clock = clock
        self._http = httpx.Client(
            timeout=self._cfg.timeout_seconds,
            transport=transport,
            follow_redirects=True,
            headers={
                "User-Agent": f"{config.esi.app_name}/{__version__} ({config.esi.contact})",
                "Accept-Encoding": "gzip",
            },
        )

    @property
    def database_path(self) -> Path:
        return self._dir / DATABASE_NAME

    # -- state ----------------------------------------------------------------

    def load_state(self) -> SyncState:
        path = self._dir / STATE_NAME
        if not path.exists():
            return SyncState()
        return SyncState(**json.loads(path.read_text(encoding="utf-8")))

    def _save_state(self, state: SyncState) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        tmp = self._dir / f"{STATE_NAME}.tmp"
        tmp.write_text(json.dumps(asdict(state), indent=2), encoding="utf-8")
        os.replace(tmp, self._dir / STATE_NAME)

    # -- public API -------------------------------------------------------------

    def check(self) -> tuple[CheckResult, Manifest]:
        """Fetch the latest manifest and compare it with the live data."""
        state = self.load_state()
        manifest = self._fetch_manifest(state)
        changed = tuple(
            t
            for t in REQUIRED_TABLES
            if t not in manifest.tables or state.table_versions.get(t) != manifest.tables[t].version
        )
        missing = [t for t in REQUIRED_TABLES if t not in manifest.tables]
        if missing:
            raise SdeSyncError(f"SDE release {manifest.release} lacks tables: {missing}")
        state.seen_release = manifest.release
        state.checked_at = self._clock()
        self._save_state(state)
        live_ok = (
            state.live_release is not None
            and self.database_path.exists()
            and state.schema_version == SCHEMA_VERSION
        )
        return (
            CheckResult(manifest.release, state.live_release if live_ok else None, changed),
            manifest,
        )

    def update(self, *, force: bool = False) -> CheckResult:
        """Bring the live database up to the latest release if any table we use changed."""
        result, manifest = self.check()
        state = self.load_state()
        if not (result.update_needed or force):
            log.info(
                "SDE %s: no table we use changed; keeping %s", manifest.release, state.live_release
            )
            return result

        files = {t: self._download_table(t, manifest.tables[t]) for t in REQUIRED_TABLES}
        build_path = self._dir / f"build-{manifest.release}.sqlite3"
        build_path.unlink(missing_ok=True)
        counts = build_database(files, build_path, manifest.info, min_rows=self._min_rows)
        os.replace(build_path, self.database_path)

        state = self.load_state()
        state.recent_changes = self._fetch_meta_table(manifest, "_changes")
        state.schema_changes = [
            entry
            for entry in self._fetch_meta_table(manifest, "_schemaChangelog")
            if int(entry.get("afterBuildNumber", 0)) >= (state.live_build_number or 0)
            and any(t.get("table") in REQUIRED_TABLES for t in entry.get("tables", []))
        ]
        state.live_release = manifest.release
        state.live_build_number = manifest.build_number
        state.live_release_date = manifest.release_date
        state.table_versions = {t: manifest.tables[t].version for t in REQUIRED_TABLES}
        state.imported_at = self._clock()
        state.schema_version = SCHEMA_VERSION
        self._save_state(state)
        self._prune_cache(state.table_versions.items())
        log.info("SDE %s imported: %s", manifest.release, counts)
        return CheckResult(manifest.release, manifest.release, ())

    def close(self) -> None:
        self._http.close()

    # -- internals ----------------------------------------------------------------

    def _fetch_manifest(self, state: SyncState) -> Manifest:
        url = f"{self._cfg.base_url}/{self._cfg.tenant}/latest/"
        cached = self._dir / "manifest.json"
        headers = {}
        if state.manifest_etag and cached.exists():
            headers["If-None-Match"] = state.manifest_etag
        try:
            response = self._http.get(url, headers=headers)
        except httpx.HTTPError as exc:
            raise SdeSyncError(f"could not reach {url}: {exc}") from exc
        if response.status_code == 304:
            return parse_manifest(json.loads(cached.read_text(encoding="utf-8")))
        if response.status_code != 200:
            raise SdeSyncError(f"{url} returned {response.status_code}")
        try:
            raw = response.json()
        except ValueError as exc:
            raise SdeSyncError(f"{url} did not return JSON") from exc
        manifest = parse_manifest(raw)
        self._dir.mkdir(parents=True, exist_ok=True)
        cached.write_text(json.dumps(raw), encoding="utf-8")
        state.manifest_etag = response.headers.get("etag")
        return manifest

    def _table_path(self, table: str, version: str) -> Path:
        return self._dir / "tables" / f"{table}-{version}.jsonl.gz"

    def _download_table(self, table: str, info: TableInfo) -> Path:
        path = self._table_path(table, info.version)
        if path.exists():
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        log.info("downloading SDE table %s", table)
        try:
            with self._http.stream("GET", info.jsonl_url) as response:
                if response.status_code != 200:
                    raise SdeSyncError(f"{info.jsonl_url} returned {response.status_code}")
                with gzip.open(tmp, "wb") as out:
                    for chunk in response.iter_bytes():  # httpx decodes transfer gzip
                        out.write(chunk)
        except httpx.HTTPError as exc:
            tmp.unlink(missing_ok=True)
            raise SdeSyncError(f"download of {table} failed: {exc}") from exc
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        os.replace(tmp, path)
        return path

    def _fetch_meta_table(self, manifest: Manifest, table: str) -> list[dict[str, Any]]:
        """Read a small informational table. Failure here never blocks an import."""
        info = manifest.tables.get(table)
        if info is None:
            return []
        try:
            response = self._http.get(info.jsonl_url)
            if response.status_code != 200:
                return []
            return [json.loads(line) for line in response.text.splitlines() if line.strip()]
        except (httpx.HTTPError, ValueError):
            log.warning("could not read SDE %s", table)
            return []

    def _prune_cache(self, keep: Iterable[tuple[str, str]]) -> None:
        wanted = {self._table_path(t, v).name for t, v in keep}
        for path in (self._dir / "tables").glob("*.jsonl.gz"):
            if path.name not in wanted:
                path.unlink()
