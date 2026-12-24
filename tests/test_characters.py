"""Logged-in characters: token renewal, the corporation and roles check, corp coverage."""

from __future__ import annotations

import time

import pytest

from industrytool.config import EsiConfig
from industrytool.esi import EsiClient, HttpCache
from industrytool.esi.characters import (
    RENEW_EARLY_SECONDS,
    NotLoggedIn,
    Sessions,
    can_read,
    check,
    corporation_reads,
)
from industrytool.esi.sso import SCOPES, LoginRefused, Sso
from industrytool.store import connect
from industrytool.store.character_store import Character, CharacterStore
from tests.sso_fake import CONFIG, FakeEsi, FakeLogin


def setup(fake: FakeLogin, clock: list[float] | None = None) -> tuple[Sessions, CharacterStore]:
    store = CharacterStore(connect(":memory:"))
    store.save(fake.character_id, fake.name, "owner", SCOPES, "refresh-0")
    sso = Sso(CONFIG, "test-agent", transport=fake.transport())
    now = clock or [time.time()]
    return Sessions(lambda: sso, lambda: store, clock=lambda: now[0]), store


def token_requests(fake: FakeLogin) -> int:
    return sum(r.url.path == "/v2/oauth/token" for r in fake.requests)


def test_access_tokens_are_reused_until_nearly_expired() -> None:
    fake = FakeLogin()
    now = [time.time()]
    sessions, store = setup(fake, now)

    first = sessions.access_token(fake.character_id)
    assert sessions.access_token(fake.character_id) == first
    assert token_requests(fake) == 1
    # EVE sent a new refresh token with the renewal: it replaces the stored one.
    assert store.get(fake.character_id).refresh_token == "refresh-1"  # type: ignore[union-attr]

    now[0] += 1200 - RENEW_EARLY_SECONDS + 1
    sessions.access_token(fake.character_id)
    assert token_requests(fake) == 2
    assert fake.form()["refresh_token"] == ["refresh-1"]


def test_a_refused_login_and_a_removed_one() -> None:
    fake = FakeLogin()
    sessions, store = setup(fake)
    fake.refuse_refresh = True
    with pytest.raises(LoginRefused):
        sessions.access_token(fake.character_id)
    store.delete(fake.character_id)
    with pytest.raises(NotLoggedIn):
        sessions.access_token(fake.character_id)


def test_check_reads_corporation_and_roles_with_the_login() -> None:
    fake = FakeLogin()
    sessions, _ = setup(fake)
    fake_esi = FakeEsi(fake, roles=["Accountant", "Factory_Manager"])
    cache = HttpCache(":memory:")
    esi = EsiClient(EsiConfig(contact="t@example.com"), cache, transport=fake_esi.transport())
    try:
        found = check(esi, sessions.login(fake.character_id))
    finally:
        esi.close()
        cache.close()
    assert found.corporation_id == 98000001
    assert found.corporation_name == "Test Corp [TEST]"
    assert found.roles == ("Accountant", "Factory_Manager")
    public = [r for r in fake_esi.requests if "roles" not in r.url.path]
    assert all("authorization" not in r.headers for r in public)


def test_logged_in_responses_are_cached_per_character() -> None:
    fake = FakeLogin()
    sessions, _ = setup(fake)
    fake_esi = FakeEsi(fake)
    cache = HttpCache(":memory:")
    esi = EsiClient(EsiConfig(contact="t@example.com"), cache, transport=fake_esi.transport())
    path = f"/characters/{fake.character_id}/roles/"
    try:
        esi.get(path, login=sessions.login(fake.character_id))
        assert cache.get(f"character:{fake.character_id} {path}?") is not None
        assert cache.get(f"{path}?") is None
    finally:
        esi.close()
        cache.close()


def character(name: str, corp: int, roles: tuple[str, ...], problem: str = "") -> Character:
    return Character(
        len(name), name, "o", SCOPES, "r", 0.0, 0.0, corp, f"Corp {corp}", roles, 1.0, problem
    )


def test_who_can_read_each_kind_of_corporation_data() -> None:
    assert can_read(["Director"], "esi-assets.read_corporation_assets.v1")
    assert can_read(["Trader"], "esi-markets.read_corporation_orders.v1")
    assert not can_read(["Trader"], "esi-industry.read_corporation_jobs.v1")

    corps = corporation_reads(
        [
            character("Ann", 1, ("Factory_Manager",)),
            character("Bo", 1, ("Director",)),
            character("Cy", 2, ("Trader",)),
            character("Dee", 2, ("Director",), problem="refused"),
        ]
    )
    one, two = corps
    assert one.readers["esi-industry.read_corporation_jobs.v1"] == ("Ann", "Bo")
    assert one.readers["esi-assets.read_corporation_assets.v1"] == ("Bo",)
    assert two.readers["esi-markets.read_corporation_orders.v1"] == ("Cy",)
    assert two.readers["esi-assets.read_corporation_assets.v1"] == ()  # Dee's login failed
