"""Logged-in characters: access tokens on demand, and each character's corporation and roles.

Refresh tokens live in the character store. Access tokens (about 20 minutes) are
kept in memory only, and renewed from the refresh token when they are about to
expire. EVE may send a new refresh token with each renewal: it replaces the
stored one at once, since the old one may stop working.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from industrytool.esi.client import EsiClient
from industrytool.esi.sso import CORPORATION_ROLES, Sso, SsoError
from industrytool.store.character_store import Character, CharacterStore

# Renew an access token this long before it expires.
RENEW_EARLY_SECONDS = 60.0
# A Director holds every role (EVE's rule), so can do every corporation read.
DIRECTOR = "Director"


class NotLoggedIn(Exception):
    """The character has no stored login (it was removed)."""


class Sessions:
    """Access tokens for logged-in characters, renewed as needed. Thread-safe."""

    def __init__(
        self,
        sso: Callable[[], Sso],
        store: Callable[[], CharacterStore],
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._sso = sso
        self._store = store
        self._clock = clock
        self._lock = threading.Lock()
        self._tokens: dict[int, tuple[str, float]] = {}

    def login(self, character_id: int) -> CharacterLogin:
        return CharacterLogin(self, character_id)

    def access_token(self, character_id: int) -> str:
        """A valid access token. Raises LoginRefused when EVE refuses the stored login."""
        with self._lock:
            cached = self._tokens.get(character_id)
            if cached and cached[1] - RENEW_EARLY_SECONDS > self._clock():
                return cached[0]
            store = self._store()
            character = store.get(character_id)
            if character is None:
                raise NotLoggedIn(f"character {character_id} is not logged in")
            token = self._sso().refresh(character.refresh_token)
            if token.character_id != character_id:
                raise SsoError(f"EVE renewed the login of another character ({token.name})")
            if token.refresh_token != character.refresh_token:
                store.set_refresh_token(character_id, token.refresh_token)
            self._tokens[character_id] = (token.access_token, token.expires_at)
            return token.access_token

    def forget(self, character_id: int) -> None:
        with self._lock:
            self._tokens.pop(character_id, None)


@dataclass(frozen=True)
class CharacterLogin:
    """One character's login, as the ESI client takes it."""

    sessions: Sessions
    character_id: int

    def access_token(self) -> str:
        return self.sessions.access_token(self.character_id)


@dataclass(frozen=True)
class Affiliation:
    corporation_id: int
    corporation_name: str
    roles: tuple[str, ...]


def check(esi: EsiClient, login: CharacterLogin) -> Affiliation:
    """The character's corporation (public) and its roles there (needs the login)."""
    character_id = login.character_id
    public = esi.get(f"/characters/{character_id}/").data
    corporation_id = int(public["corporation_id"])
    corporation = esi.get(f"/corporations/{corporation_id}/").data
    roles = esi.get(f"/characters/{character_id}/roles/", login=login).data
    return Affiliation(
        corporation_id,
        f"{corporation.get('name', '')} [{corporation.get('ticker', '')}]",
        tuple(str(r) for r in roles.get("roles", [])),
    )


def can_read(roles: Iterable[str], scope: str) -> bool:
    """Whether these roles allow the corporation read of this scope."""
    held = set(roles)
    return DIRECTOR in held or bool(held & set(CORPORATION_ROLES[scope][1]))


@dataclass(frozen=True)
class CorporationReads:
    """Who can read each kind of corporation data: scope -> character names."""

    corporation_id: int
    name: str
    readers: Mapping[str, tuple[str, ...]]


def corporation_reads(characters: Iterable[Character]) -> list[CorporationReads]:
    """For each corporation of a checked character, who can do each corporation read."""
    by_corporation: dict[int, list[Character]] = {}
    for c in characters:
        if c.corporation_id is not None and not c.problem:
            by_corporation.setdefault(c.corporation_id, []).append(c)
    result = []
    for corporation_id, members in by_corporation.items():
        readers = {
            scope: tuple(c.name for c in members if scope in c.scopes and can_read(c.roles, scope))
            for scope in CORPORATION_ROLES
        }
        result.append(CorporationReads(corporation_id, members[0].corporation_name, readers))
    return sorted(result, key=lambda r: r.name)
