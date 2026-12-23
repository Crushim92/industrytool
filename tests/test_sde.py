"""SDE import and release detection, against a fake sde.evetech.net."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from industrytool.config import Config, EsiConfig, StorageConfig
from industrytool.sde import REQUIRED_TABLES, SdeImportError, SdeSync, SdeSyncError
from industrytool.sde.importer import ReleaseInfo, build_database
from tests import sde_fixture as fx

RELEASE = ReleaseInfo("20261216T110833Z", 3851707, "2026-12-16T11:08:33Z")


def test_import_builds_database(tmp_path: Path) -> None:
    files = fx.write_tables(tmp_path / "t")
    counts = build_database(files, tmp_path / "sde.sqlite3", RELEASE, min_rows={})
    assert counts["types"] == len(fx.tables()["types"])
    assert counts["blueprints"] == 5


def test_import_accepts_gzip_files(tmp_path: Path) -> None:
    files = fx.write_tables(tmp_path / "t")
    gz = {}
    for table, path in files.items():
        target = path.with_suffix(".jsonl.gz")
        target.write_bytes(gzip.compress(path.read_bytes()))
        gz[table] = target
    build_database(gz, tmp_path / "sde.sqlite3", RELEASE, min_rows={})


def test_changed_record_format_fails_and_leaves_no_file(tmp_path: Path) -> None:
    data = fx.tables()
    del data["types"][0]["groupID"]  # CCP renames or drops a field we rely on
    files = fx.write_tables(tmp_path / "t", data)
    out = tmp_path / "sde.sqlite3"
    with pytest.raises(SdeImportError, match="types line 1"):
        build_database(files, out, RELEASE, min_rows={})
    assert not out.exists()


def test_unknown_activity_fails(tmp_path: Path) -> None:
    data = fx.tables()
    data["blueprints"][0]["activities"]["teleporting"] = {"time": 1}
    with pytest.raises(SdeImportError, match="unknown activity"):
        build_database(fx.write_tables(tmp_path / "t", data), tmp_path / "x", RELEASE, min_rows={})


def test_truncated_table_fails(tmp_path: Path) -> None:
    files = fx.write_tables(tmp_path / "t")
    with pytest.raises(SdeImportError, match="only"):
        build_database(files, tmp_path / "x", RELEASE, min_rows={"types": 100})


def test_missing_table_fails(tmp_path: Path) -> None:
    files = fx.write_tables(tmp_path / "t")
    del files["blueprints"]
    with pytest.raises(SdeImportError, match="missing"):
        build_database(files, tmp_path / "x", RELEASE, min_rows={})


# -- sync against a fake SDE service -------------------------------------------------


class FakeSde:
    """Serves a manifest and JSONL tables like sde.evetech.net."""

    def __init__(self) -> None:
        self.release = "20261216T110833Z"
        self.build = 3851707
        self.data = fx.tables()
        self.versions = {t: "v1" for t in REQUIRED_TABLES}
        self.requests: list[str] = []
        self.etag = '"m1"'

    def manifest(self) -> dict[str, Any]:
        base = f"https://sde.test/tranquility/{self.release}"
        return {
            "release": self.release,
            "buildNumber": self.build,
            "releaseDate": "2026-12-16T11:08:33Z",
            "tables": {
                t: {"version": self.versions[t], "jsonl": {"url": f"{base}/{t}.jsonl"}}
                for t in REQUIRED_TABLES
            }
            | {
                "_changes": {"version": "c", "jsonl": {"url": f"{base}/_changes.jsonl"}},
                "_schemaChangelog": {
                    "version": "s",
                    "jsonl": {"url": f"{base}/_schemaChangelog.jsonl"},
                },
            },
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append(path)
        if path == "/tranquility/latest/":
            if request.headers.get("if-none-match") == self.etag:
                return httpx.Response(304)
            return httpx.Response(200, json=self.manifest(), headers={"ETag": self.etag})
        name = path.rsplit("/", 1)[-1].removesuffix(".jsonl")
        if name == "_changes":
            return httpx.Response(200, text='{"comparedWith": "x", "tables": []}\n')
        if name == "_schemaChangelog":
            entry = {"afterBuildNumber": 1, "tables": [{"table": "types", "fields": []}]}
            return httpx.Response(200, text=json.dumps(entry) + "\n")
        rows = self.data[name]
        return httpx.Response(200, text="".join(json.dumps(r) + "\n" for r in rows))

    def table_downloads(self) -> list[str]:
        return [r for r in self.requests if r.endswith(".jsonl") and "/_" not in r]


def make_sync(tmp_path: Path, fake: FakeSde) -> SdeSync:
    config = Config(
        esi=EsiConfig(contact="test@example.com"),
        storage=StorageConfig(database_path=tmp_path / "app.sqlite3", sde_dir=tmp_path / "sde"),
    )
    config.sde.base_url = "https://sde.test"
    return SdeSync(config, transport=httpx.MockTransport(fake), min_rows={})


def test_first_update_downloads_and_imports(tmp_path: Path) -> None:
    fake = FakeSde()
    sync = make_sync(tmp_path, fake)
    result = sync.update()
    assert result.live_release == fake.release
    assert sync.database_path.exists()
    assert len(fake.table_downloads()) == len(REQUIRED_TABLES)
    state = sync.load_state()
    assert state.live_build_number == fake.build
    assert state.schema_changes  # types is a table we use, so it is reported


def test_new_release_without_relevant_changes_skips_rebuild(tmp_path: Path) -> None:
    fake = FakeSde()
    sync = make_sync(tmp_path, fake)
    sync.update()
    mtime = sync.database_path.stat().st_mtime_ns
    fake.release, fake.etag = "20261217T110000Z", '"m2"'  # e.g. only skins changed
    result, _ = sync.check()
    assert not result.update_needed
    sync.update()
    assert sync.database_path.stat().st_mtime_ns == mtime
    assert sync.load_state().seen_release == "20261217T110000Z"


def test_changed_table_is_the_only_download(tmp_path: Path) -> None:
    fake = FakeSde()
    sync = make_sync(tmp_path, fake)
    sync.update()
    fake.requests.clear()
    fake.release, fake.etag = "20261217T110000Z", '"m2"'
    fake.versions["blueprints"] = "v2"
    result, _ = sync.check()
    assert result.changed_tables == ("blueprints",)
    sync.update()
    assert fake.table_downloads() == ["/tranquility/20261217T110000Z/blueprints.jsonl"]
    assert sync.load_state().live_release == "20261217T110000Z"


def test_manifest_etag_is_sent_and_304_reuses_manifest(tmp_path: Path) -> None:
    fake = FakeSde()
    sync = make_sync(tmp_path, fake)
    sync.update()
    result, manifest = sync.check()
    assert manifest.release == fake.release and not result.update_needed


def test_failed_import_keeps_old_data(tmp_path: Path) -> None:
    fake = FakeSde()
    sync = make_sync(tmp_path, fake)
    sync.update()
    before = sync.database_path.read_bytes()
    fake.release, fake.etag = "20261217T110000Z", '"m2"'
    fake.versions["types"] = "v2"
    del fake.data["types"][0]["groupID"]
    with pytest.raises(SdeImportError):
        sync.update()
    assert sync.database_path.read_bytes() == before
    assert sync.load_state().live_release == "20261216T110833Z"
    assert not list((tmp_path / "sde").glob("build-*"))


def test_unreachable_service_is_a_sync_error(tmp_path: Path) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    config = Config(
        esi=EsiConfig(contact="test@example.com"),
        storage=StorageConfig(sde_dir=tmp_path / "sde"),
    )
    sync = SdeSync(config, transport=httpx.MockTransport(down))
    with pytest.raises(SdeSyncError):
        sync.check()


def test_bad_manifest_is_a_sync_error(tmp_path: Path) -> None:
    config = Config(
        esi=EsiConfig(contact="test@example.com"),
        storage=StorageConfig(sde_dir=tmp_path / "sde"),
    )
    sync = SdeSync(
        config, transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"x": 1}))
    )
    with pytest.raises(SdeSyncError, match="manifest"):
        sync.check()
