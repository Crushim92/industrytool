"""Logged-in characters: token renewal, the corporation and roles check, corp coverage."""

from __future__ import annotations

import time

import pytest

from industrytool.config import EsiConfig
from industrytool.esi import EsiClient, EsiError, HttpCache
from industrytool.esi.character_data import CHARACTER_DATASETS, CORPORATION_DATASETS, count, read
from industrytool.esi.characters import (
    RENEW_EARLY_SECONDS,
    CorporationReads,
    NotLoggedIn,
    Sessions,
    can_read,
    check,
    corporation_reads,
)
from industrytool.esi.sso import SCOPES, LoginRefused, Sso
from industrytool.store import connect
from industrytool.store.character_store import Character, CharacterStore
from industrytool.store.snapshot_store import SnapshotStore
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


def names(corp: CorporationReads, scope: str) -> list[str]:
    return [c.name for c in corp.readers[scope]]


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
    assert names(one, "esi-industry.read_corporation_jobs.v1") == ["Ann", "Bo"]
    assert names(one, "esi-assets.read_corporation_assets.v1") == ["Bo"]
    assert names(two, "esi-markets.read_corporation_orders.v1") == ["Cy"]
    assert names(two, "esi-assets.read_corporation_assets.v1") == []  # Dee's login failed


def test_reading_datasets() -> None:
    fake = FakeLogin()
    sessions, _ = setup(fake)
    fake_esi = FakeEsi(fake, roles=["Accountant"])
    cache = HttpCache(":memory:")
    esi = EsiClient(EsiConfig(contact="t@example.com"), cache, transport=fake_esi.transport())
    login = sessions.login(fake.character_id)
    mine = {d.name: d for d in CHARACTER_DATASETS}
    corp = {d.name: d for d in CORPORATION_DATASETS}
    try:
        assets = read(esi, login, mine["assets"], fake.character_id)
        assert [a["item_id"] for a in assets] == [0, 1, 2, 3, 9]  # three pages
        assert count(read(esi, login, mine["skills"], fake.character_id)) == 2
        read(esi, login, mine["jobs"], fake.character_id)
        assert fake_esi.requests[-1].url.params["include_completed"] == "true"
        journal = read(esi, login, mine["journal"], fake.character_id)
        assert [e["id"] for e in journal] == [70, 71, 72]  # two pages

        wallets = read(esi, login, corp["transactions"], 98000001)
        assert [w["division"] for w in wallets] == [1, 2, 3, 4, 5, 6, 7]
        with pytest.raises(EsiError) as refused:  # no Factory_Manager role
            read(esi, login, corp["jobs"], 98000001)
        assert refused.value.status_code == 403
    finally:
        esi.close()
        cache.close()
    assert count([]) == 0


def test_snapshots_keep_the_last_good_copy() -> None:
    now = [10.0]
    store = SnapshotStore(connect(":memory:"), clock=lambda: now[0])
    store.save("character", 1, "orders", [{"order_id": 1}], 1, read_by=1)
    now[0] = 20.0
    store.save_problem("character", 1, "orders", "ESI 500", read_by=1)
    store.save_problem("corporation", 5, "assets", "ESI 403", read_by=1)

    assert store.load("character", 1, "orders") == [{"order_id": 1}]
    assert store.load("corporation", 5, "assets") is None
    (orders,) = [s for s in store.list() if s.dataset == "orders"]
    assert (orders.rows, orders.fetched_at, orders.problem) == (1, 10.0, "ESI 500")

    store.delete_owner("character", 1)
    assert [s.kind for s in store.list()] == ["corporation"]
