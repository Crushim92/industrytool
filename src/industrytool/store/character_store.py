"""Characters logged in with EVE SSO, and their refresh tokens.

The tokens stay in the local database (gitignored). A refresh token lets this app
read the character's data until the character's owner revokes it at
https://community.eveonline.com/support/third-party-applications/.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from industrytool.store.db import migrate
from industrytool.store.schema import APP_MIGRATIONS


@dataclass(frozen=True)
class Character:
    character_id: int
    name: str
    owner: str
    scopes: tuple[str, ...]
    refresh_token: str
    added_at: float
    updated_at: float  # the last login
    # From the last check (see esi/characters.py); None and empty before one.
    corporation_id: int | None = None
    corporation_name: str = ""
    roles: tuple[str, ...] = ()
    checked_at: float | None = None
    # Why the last check failed, e.g. the login was revoked; empty if it worked.
    problem: str = ""


class CharacterStore:
    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], float] = time.time) -> None:
        self._db = conn
        self._clock = clock
        migrate(conn, APP_MIGRATIONS)

    def list(self) -> list[Character]:
        rows = self._db.execute(f"SELECT {_COLUMNS} FROM characters ORDER BY name")
        return [_character(r) for r in rows]

    def get(self, character_id: int) -> Character | None:
        row = self._db.execute(
            f"SELECT {_COLUMNS} FROM characters WHERE character_id = ?", (character_id,)
        ).fetchone()
        return None if row is None else _character(row)

    def save(
        self,
        character_id: int,
        name: str,
        owner: str,
        scopes: Sequence[str],
        refresh_token: str,
    ) -> None:
        """Add a character, or replace its login (keeping when it was first added).

        A new login clears the last check's problem.
        """
        now = self._clock()
        self._db.execute(
            """
            INSERT INTO characters
                (character_id, name, owner, scopes, refresh_token, added_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (character_id) DO UPDATE SET
                name = excluded.name, owner = excluded.owner, scopes = excluded.scopes,
                refresh_token = excluded.refresh_token, updated_at = excluded.updated_at,
                problem = ''
            """,
            (character_id, name, owner, " ".join(scopes), refresh_token, now, now),
        )

    def set_refresh_token(self, character_id: int, refresh_token: str) -> None:
        """Store a renewed refresh token. ``updated_at`` stays the last login's time."""
        self._db.execute(
            "UPDATE characters SET refresh_token = ? WHERE character_id = ?",
            (refresh_token, character_id),
        )

    def set_checked(
        self,
        character_id: int,
        corporation_id: int,
        corporation_name: str,
        roles: Sequence[str],
    ) -> None:
        """Record a successful check of the character's corporation and roles."""
        self._db.execute(
            """
            UPDATE characters SET corporation_id = ?, corporation_name = ?, roles = ?,
                checked_at = ?, problem = '' WHERE character_id = ?
            """,
            (corporation_id, corporation_name, " ".join(roles), self._clock(), character_id),
        )

    def set_problem(self, character_id: int, problem: str) -> None:
        self._db.execute(
            "UPDATE characters SET problem = ?, checked_at = ? WHERE character_id = ?",
            (problem, self._clock(), character_id),
        )

    def delete(self, character_id: int) -> None:
        self._db.execute("DELETE FROM characters WHERE character_id = ?", (character_id,))


_COLUMNS = (
    "character_id, name, owner, scopes, refresh_token, added_at, updated_at,"
    " corporation_id, corporation_name, roles, checked_at, problem"
)


def _character(row: tuple[Any, ...]) -> Character:
    (character_id, name, owner, scopes, refresh_token, added_at, updated_at) = row[:7]
    corporation_id, corporation_name, roles, checked_at, problem = row[7:]
    return Character(
        character_id,
        name,
        owner,
        tuple(scopes.split()),
        refresh_token,
        added_at,
        updated_at,
        corporation_id,
        corporation_name,
        tuple(roles.split()),
        checked_at,
        problem,
    )
