"""Build a static-data SQLite database from SDE JSONL table files.

The database is built in a new file and only becomes live when the caller
renames it into place (see ``sync``). A failure at any point leaves the
previous database untouched.
"""

from __future__ import annotations

import gzip
import json
import logging
import sqlite3
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from industrytool.sde import models as m
from industrytool.store import connect

# Bump when SCHEMA or the loaders change, so existing databases are rebuilt.
SCHEMA_VERSION = 2

# Tables we import, in the order they are loaded.
REQUIRED_TABLES: tuple[str, ...] = (
    "categories",
    "groups",
    "metaGroups",
    "marketGroups",
    "types",
    "blueprints",
    "dogmaAttributes",
    "typeDogma",
    "industryModifierSources",
    "industryTargetFilters",
    "mapRegions",
    "mapSolarSystems",
    "npcStations",
)

# Activity names: blueprints use snake_case, industryModifierSources camelCase.
_ACTIVITY_ALIASES = {
    "researchMaterial": "research_material",
    "researchTime": "research_time",
}
ACTIVITIES = (
    "manufacturing",
    "reaction",
    "invention",
    "copying",
    "research_material",
    "research_time",
)

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE categories (
    category_id INTEGER PRIMARY KEY, name TEXT NOT NULL, published INTEGER NOT NULL);
CREATE TABLE groups (
    group_id INTEGER PRIMARY KEY, category_id INTEGER NOT NULL, name TEXT NOT NULL,
    published INTEGER NOT NULL);
CREATE TABLE meta_groups (meta_group_id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE market_groups (
    market_group_id INTEGER PRIMARY KEY, parent_group_id INTEGER, name TEXT NOT NULL);
CREATE TABLE types (
    type_id INTEGER PRIMARY KEY, name TEXT NOT NULL, group_id INTEGER NOT NULL,
    market_group_id INTEGER, meta_group_id INTEGER, tech_level INTEGER, volume REAL,
    packaged_volume REAL, portion_size INTEGER NOT NULL, published INTEGER NOT NULL,
    variation_parent_type_id INTEGER);
CREATE INDEX types_name ON types (name COLLATE NOCASE);
CREATE TABLE blueprints (
    blueprint_type_id INTEGER PRIMARY KEY, max_production_limit INTEGER NOT NULL);
CREATE TABLE blueprint_activities (
    blueprint_type_id INTEGER NOT NULL, activity TEXT NOT NULL, time INTEGER NOT NULL,
    PRIMARY KEY (blueprint_type_id, activity)) WITHOUT ROWID;
CREATE TABLE blueprint_materials (
    blueprint_type_id INTEGER NOT NULL, activity TEXT NOT NULL, type_id INTEGER NOT NULL,
    quantity INTEGER NOT NULL);
CREATE INDEX blueprint_materials_bp ON blueprint_materials (blueprint_type_id, activity);
CREATE TABLE blueprint_products (
    blueprint_type_id INTEGER NOT NULL, activity TEXT NOT NULL, type_id INTEGER NOT NULL,
    quantity INTEGER NOT NULL, probability REAL);
CREATE INDEX blueprint_products_type ON blueprint_products (type_id, activity);
CREATE TABLE blueprint_skills (
    blueprint_type_id INTEGER NOT NULL, activity TEXT NOT NULL, skill_type_id INTEGER NOT NULL,
    level INTEGER NOT NULL);
CREATE TABLE dogma_attributes (
    attribute_id INTEGER PRIMARY KEY, name TEXT NOT NULL, default_value REAL NOT NULL);
CREATE TABLE type_dogma (
    type_id INTEGER NOT NULL, attribute_id INTEGER NOT NULL, value REAL NOT NULL,
    PRIMARY KEY (type_id, attribute_id)) WITHOUT ROWID;
CREATE TABLE industry_modifiers (
    type_id INTEGER NOT NULL, activity TEXT NOT NULL, kind TEXT NOT NULL,
    attribute_id INTEGER NOT NULL, filter_id INTEGER);
CREATE TABLE industry_filters (filter_id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE industry_filter_members (
    filter_id INTEGER NOT NULL, member_kind TEXT NOT NULL, member_id INTEGER NOT NULL);
CREATE TABLE regions (region_id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE solar_systems (
    solar_system_id INTEGER PRIMARY KEY, region_id INTEGER NOT NULL, name TEXT NOT NULL,
    security_status REAL NOT NULL);
CREATE INDEX solar_systems_name ON solar_systems (name COLLATE NOCASE);
CREATE TABLE npc_stations (
    station_id INTEGER PRIMARY KEY, solar_system_id INTEGER NOT NULL, type_id INTEGER NOT NULL);
"""

R = TypeVar("R", bound=BaseModel)
log = logging.getLogger(__name__)


class SdeImportError(Exception):
    """The SDE files could not be imported. The previous data stays live."""


@dataclass(frozen=True)
class ReleaseInfo:
    release: str
    build_number: int
    release_date: str


def _read_jsonl(path: Path) -> Iterator[tuple[int, dict[str, Any]]]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        for line_number, line in enumerate(fh, start=1):
            if line.strip():
                yield line_number, json.loads(line)


def _records(table: str, path: Path, model: type[R]) -> Iterator[R]:
    for line_number, raw in _read_jsonl(path):
        try:
            yield model.model_validate(raw)
        except ValidationError as exc:
            raise SdeImportError(
                f"{table} line {line_number} does not match the expected format "
                f"(has the SDE schema changed?): {exc.errors()[:3]}"
            ) from exc


# Fewer rows than this means a truncated or broken download.
MIN_ROWS = {"types": 10_000, "blueprints": 1_000, "mapSolarSystems": 5_000, "typeDogma": 5_000}


def build_database(
    files: Mapping[str, Path],
    out_path: Path,
    release: ReleaseInfo,
    *,
    min_rows: Mapping[str, int] = MIN_ROWS,
) -> dict[str, int]:
    """Import every required table into a new database at ``out_path``.

    Returns row counts per SDE table. ``out_path`` must not exist yet.
    """
    missing = [t for t in REQUIRED_TABLES if t not in files]
    if missing:
        raise SdeImportError(f"missing SDE tables: {', '.join(missing)}")
    if out_path.exists():
        raise SdeImportError(f"{out_path} already exists")

    conn = connect(out_path)
    try:
        conn.execute("PRAGMA journal_mode=DELETE")  # a single self-contained file
        conn.execute("BEGIN")
        for statement in SCHEMA.split(";"):
            if statement.strip():
                conn.execute(statement)
        counts = {table: _LOADERS[table](conn, table, files[table]) for table in REQUIRED_TABLES}
        conn.executemany(
            "INSERT INTO meta (key, value) VALUES (?, ?)",
            [
                ("release", release.release),
                ("build_number", str(release.build_number)),
                ("release_date", release.release_date),
                ("schema_version", str(SCHEMA_VERSION)),
            ],
        )
        _validate(conn, counts, min_rows)
        conn.execute("COMMIT")
        conn.execute("ANALYZE")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.close()
        out_path.unlink(missing_ok=True)
        raise
    conn.close()
    return counts


def _validate(
    conn: sqlite3.Connection, counts: Mapping[str, int], min_rows: Mapping[str, int]
) -> None:
    """Sanity checks: catch an empty or truncated table before it goes live."""
    for table, minimum in min_rows.items():
        if counts[table] < minimum:
            raise SdeImportError(f"{table} has only {counts[table]} rows (expected {minimum}+)")
    orphan = conn.execute(
        "SELECT COUNT(*) FROM blueprint_products p LEFT JOIN types t ON t.type_id = p.type_id "
        "WHERE t.type_id IS NULL"
    ).fetchone()[0]
    total = conn.execute("SELECT COUNT(*) FROM blueprint_products").fetchone()[0]
    # CCP's data has a few products pointing at removed types (20 of ~6,000 in
    # 2026-12). Those blueprints are skipped later; a large share means breakage.
    if orphan > total * 0.02:
        raise SdeImportError(f"{orphan} of {total} blueprint products refer to unknown types")
    if orphan:
        log.warning("%s blueprint products refer to unknown types; they will be ignored", orphan)


# -- loaders: one per SDE table, each returns its record count -----------------


def _load_categories(conn: sqlite3.Connection, table: str, path: Path) -> int:
    rows = [(r.categoryID, r.name.en, r.published) for r in _records(table, path, m.CategoryRecord)]
    conn.executemany("INSERT INTO categories VALUES (?, ?, ?)", rows)
    return len(rows)


def _load_groups(conn: sqlite3.Connection, table: str, path: Path) -> int:
    rows = [
        (r.groupID, r.categoryID, r.name.en, r.published)
        for r in _records(table, path, m.GroupRecord)
    ]
    conn.executemany("INSERT INTO groups VALUES (?, ?, ?, ?)", rows)
    return len(rows)


def _load_meta_groups(conn: sqlite3.Connection, table: str, path: Path) -> int:
    rows = [(r.metaGroupID, r.name.en) for r in _records(table, path, m.MetaGroupRecord)]
    conn.executemany("INSERT INTO meta_groups VALUES (?, ?)", rows)
    return len(rows)


def _load_market_groups(conn: sqlite3.Connection, table: str, path: Path) -> int:
    rows = [
        (r.marketGroupID, r.parentGroupID, r.name.en)
        for r in _records(table, path, m.MarketGroupRecord)
    ]
    conn.executemany("INSERT INTO market_groups VALUES (?, ?, ?)", rows)
    return len(rows)


def _load_types(conn: sqlite3.Connection, table: str, path: Path) -> int:
    rows = [
        (
            r.typeID,
            r.name.en,
            r.groupID,
            r.marketGroupID,
            r.metaGroupID,
            r.techLevel,
            r.volume,
            r.packagedVolume,
            r.portionSize,
            r.published,
            r.variationParentTypeID,
        )
        for r in _records(table, path, m.TypeRecord)
    ]
    conn.executemany("INSERT INTO types VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    return len(rows)


def _load_blueprints(conn: sqlite3.Connection, table: str, path: Path) -> int:
    count = 0
    for bp in _records(table, path, m.BlueprintRecord):
        count += 1
        bp_id = bp.blueprintTypeID
        conn.execute("INSERT INTO blueprints VALUES (?, ?)", (bp_id, bp.maxProductionLimit))
        for activity, data in bp.activities.items():
            if activity not in ACTIVITIES:
                raise SdeImportError(f"blueprint {bp_id}: unknown activity {activity!r}")
            conn.execute(
                "INSERT INTO blueprint_activities VALUES (?, ?, ?)", (bp_id, activity, data.time)
            )
            conn.executemany(
                "INSERT INTO blueprint_materials VALUES (?, ?, ?, ?)",
                [(bp_id, activity, q.typeID, q.quantity) for q in data.materials],
            )
            conn.executemany(
                "INSERT INTO blueprint_products VALUES (?, ?, ?, ?, ?)",
                [(bp_id, activity, p.typeID, p.quantity, p.probability) for p in data.products],
            )
            conn.executemany(
                "INSERT INTO blueprint_skills VALUES (?, ?, ?, ?)",
                [(bp_id, activity, s.typeID, s.level) for s in data.skills],
            )
    return count


def _load_dogma_attributes(conn: sqlite3.Connection, table: str, path: Path) -> int:
    rows = [
        (r.attributeID, r.name, r.defaultValue)
        for r in _records(table, path, m.DogmaAttributeRecord)
    ]
    conn.executemany("INSERT INTO dogma_attributes VALUES (?, ?, ?)", rows)
    return len(rows)


def _load_type_dogma(conn: sqlite3.Connection, table: str, path: Path) -> int:
    count = 0
    for r in _records(table, path, m.TypeDogmaRecord):
        count += 1
        conn.executemany(
            "INSERT INTO type_dogma VALUES (?, ?, ?)",
            [(r.typeID, a.attributeID, a.value) for a in r.dogmaAttributes],
        )
    return count


def _load_modifier_sources(conn: sqlite3.Connection, table: str, path: Path) -> int:
    count = 0
    for line_number, raw in _read_jsonl(path):
        count += 1
        try:
            type_id = m.IndustryModifierSourceRecord.model_validate(raw).typeID
            for key, value in raw.items():
                if key == "typeID":
                    continue
                activity = _ACTIVITY_ALIASES.get(key, key)
                if activity not in ACTIVITIES:
                    raise SdeImportError(f"{table} line {line_number}: unknown activity {key!r}")
                mods = m.ActivityModifiers.model_validate(value)
                for kind, refs in (
                    ("material", mods.material),
                    ("time", mods.time),
                    ("cost", mods.cost),
                ):
                    conn.executemany(
                        "INSERT INTO industry_modifiers VALUES (?, ?, ?, ?, ?)",
                        [
                            (type_id, activity, kind, ref.dogmaAttributeID, ref.filterID)
                            for ref in refs
                        ],
                    )
        except ValidationError as exc:
            raise SdeImportError(f"{table} line {line_number}: {exc.errors()[:3]}") from exc
    return count


def _load_target_filters(conn: sqlite3.Connection, table: str, path: Path) -> int:
    count = 0
    for r in _records(table, path, m.TargetFilterRecord):
        count += 1
        conn.execute("INSERT INTO industry_filters VALUES (?, ?)", (r.targetFilterID, r.name))
        conn.executemany(
            "INSERT INTO industry_filter_members VALUES (?, ?, ?)",
            [(r.targetFilterID, "category", c) for c in r.categoryIDs]
            + [(r.targetFilterID, "group", g) for g in r.groupIDs],
        )
    return count


def _load_regions(conn: sqlite3.Connection, table: str, path: Path) -> int:
    rows = [(r.regionID, r.name.en) for r in _records(table, path, m.RegionRecord)]
    conn.executemany("INSERT INTO regions VALUES (?, ?)", rows)
    return len(rows)


def _load_solar_systems(conn: sqlite3.Connection, table: str, path: Path) -> int:
    rows = [
        (r.solarSystemID, r.regionID, r.name.en, r.securityStatus)
        for r in _records(table, path, m.SolarSystemRecord)
    ]
    conn.executemany("INSERT INTO solar_systems VALUES (?, ?, ?, ?)", rows)
    return len(rows)


def _load_npc_stations(conn: sqlite3.Connection, table: str, path: Path) -> int:
    rows = [
        (r.stationID, r.solarSystemID, r.typeID) for r in _records(table, path, m.NpcStationRecord)
    ]
    conn.executemany("INSERT INTO npc_stations VALUES (?, ?, ?)", rows)
    return len(rows)


_LOADERS = {
    "categories": _load_categories,
    "groups": _load_groups,
    "metaGroups": _load_meta_groups,
    "marketGroups": _load_market_groups,
    "types": _load_types,
    "blueprints": _load_blueprints,
    "dogmaAttributes": _load_dogma_attributes,
    "typeDogma": _load_type_dogma,
    "industryModifierSources": _load_modifier_sources,
    "industryTargetFilters": _load_target_filters,
    "mapRegions": _load_regions,
    "mapSolarSystems": _load_solar_systems,
    "npcStations": _load_npc_stations,
}
