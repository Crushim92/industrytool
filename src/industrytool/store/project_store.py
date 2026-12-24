"""Persist projects: several items with units and decryptors, planned together."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal

from industrytool.catalog.planning import BEST, MAX_UNITS, ProjectItem
from industrytool.store.db import migrate
from industrytool.store.schema import APP_MIGRATIONS


@dataclass
class Project:
    project_id: int
    name: str
    items: list[ProjectItem] = field(default_factory=list)
    sites: list[str] | None = None  # stockpiles to use; None = all
    build_all: bool = False
    confidence: Decimal = Decimal(90)  # percent
    updated_at: float = 0.0
    # Inputs this project always builds, whatever the settings' build-or-buy says
    # (a production line's components and reactions).
    always_build: list[int] = field(default_factory=list)
    # Inputs this project always buys (a line's fuel blocks, say).
    always_buy: list[int] = field(default_factory=list)

    def options(self) -> str:
        return json.dumps(
            {
                "sites": self.sites,
                "build_all": self.build_all,
                "confidence": str(self.confidence),
                "always_build": self.always_build,
                "always_buy": self.always_buy,
            }
        )


class ProjectStore:
    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], float] = time.time) -> None:
        self._db = conn
        self._clock = clock
        migrate(conn, APP_MIGRATIONS)

    def list(self) -> list[tuple[int, str, int]]:
        """(id, name, number of items), most recently changed first."""
        return [
            (pid, name, count)
            for pid, name, count in self._db.execute(
                "SELECT p.project_id, p.name, COUNT(i.type_id) FROM projects p "
                "LEFT JOIN project_items i USING (project_id) "
                "GROUP BY p.project_id ORDER BY p.updated_at DESC, p.project_id DESC"
            )
        ]

    def current(self) -> Project | None:
        projects = self.list()
        return self.get(projects[0][0]) if projects else None

    def get(self, project_id: int) -> Project | None:
        row = self._db.execute(
            "SELECT name, options, updated_at FROM projects WHERE project_id = ?", (project_id,)
        ).fetchone()
        if row is None:
            return None
        name, options, updated = row
        opts = json.loads(options)
        items = [
            ProjectItem(t, u, d)
            for t, u, d in self._db.execute(
                "SELECT type_id, units, decryptor FROM project_items "
                "WHERE project_id = ? ORDER BY position",
                (project_id,),
            )
        ]
        return Project(
            project_id,
            name,
            items,
            opts.get("sites"),
            bool(opts.get("build_all")),
            Decimal(opts.get("confidence", "90")),
            updated,
            [int(t) for t in opts.get("always_build", [])],
            [int(t) for t in opts.get("always_buy", [])],
        )

    def create(self, name: str) -> Project:
        name = name.strip() or "New project"
        project = Project(0, name)
        cur = self._db.execute(
            "INSERT INTO projects (name, options, updated_at) VALUES (?, ?, ?)",
            (name, project.options(), self._clock()),
        )
        project.project_id = int(cur.lastrowid or 0)
        return project

    def save(self, project: Project) -> None:
        """Write the project's name, options and items, and make it the current one.

        Units are kept from 1 to MAX_UNITS.
        """
        project.items = [
            ProjectItem(i.type_id, max(1, min(i.units, MAX_UNITS)), i.decryptor)
            for i in project.items
        ]
        self._db.execute("BEGIN")
        try:
            self._db.execute(
                "UPDATE projects SET name = ?, options = ?, updated_at = ? WHERE project_id = ?",
                (project.name, project.options(), self._clock(), project.project_id),
            )
            self._db.execute(
                "DELETE FROM project_items WHERE project_id = ?", (project.project_id,)
            )
            self._db.executemany(
                "INSERT INTO project_items (project_id, position, type_id, units, decryptor) "
                "VALUES (?, ?, ?, ?, ?)",
                [
                    (project.project_id, n, i.type_id, i.units, i.decryptor)
                    for n, i in enumerate(project.items)
                ],
            )
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def add(self, project: Project, additions: Iterable[tuple[int, int]]) -> None:
        """Add units of items; an item already in the project gets the units added."""
        by_type = {i.type_id: n for n, i in enumerate(project.items)}
        for type_id, units in additions:
            if units < 1:
                continue
            if type_id in by_type:
                old = project.items[by_type[type_id]]
                project.items[by_type[type_id]] = ProjectItem(
                    type_id, old.units + units, old.decryptor
                )
            else:
                by_type[type_id] = len(project.items)
                project.items.append(ProjectItem(type_id, units, BEST))
        self.save(project)

    def delete(self, project_id: int) -> None:
        self._db.execute("DELETE FROM projects WHERE project_id = ?", (project_id,))
