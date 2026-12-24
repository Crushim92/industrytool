"""EVE SSO: PKCE, login bookkeeping, token checks and the character store."""

from __future__ import annotations

import base64
import hashlib
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from industrytool.config import SsoConfig
from industrytool.esi.sso import (
    LOGIN_TIMEOUT_SECONDS,
    SCOPES,
    LoginStarts,
    Sso,
    SsoError,
    character_id,
    pkce_pair,
    scopes,
)
from industrytool.store import connect
from industrytool.store.character_store import CharacterStore
from tests.sso_fake import CLIENT_ID, CONFIG, FakeLogin, new_key


def make_sso(fake: FakeLogin) -> Sso:
    return Sso(CONFIG, "test-agent", transport=fake.transport())


def test_pkce_challenge_is_the_verifiers_hash() -> None:
    verifier, challenge = pkce_pair()
    assert len(verifier) == 43 and "=" not in verifier + challenge
    digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    assert challenge == digest.rstrip(b"=").decode()
    assert pkce_pair()[0] != verifier


def test_a_login_can_be_finished_once_and_only_in_time() -> None:
    now = [1000.0]
    logins = LoginStarts(clock=lambda: now[0])
    state, _ = logins.start()
    assert logins.take("other") is None
    assert logins.take(state) is not None
    assert logins.take(state) is None  # used up

    late, _ = logins.start()
    now[0] += LOGIN_TIMEOUT_SECONDS + 1
    assert logins.take(late) is None


def test_authorize_url_asks_for_the_read_scopes_with_pkce() -> None:
    fake = FakeLogin()
    url = urlsplit(make_sso(fake).authorize_url("st", "ch"))
    query = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert url.netloc == "login.example" and url.path == "/v2/oauth/authorize"
    assert query == {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": CONFIG.callback_url,
        "scope": " ".join(SCOPES),
        "state": "st",
        "code_challenge": "ch",
        "code_challenge_method": "S256",
    }
    assert all(".read_" in s for s in SCOPES)


def test_exchange_sends_the_verifier_and_no_secret() -> None:
    fake = FakeLogin()
    token = make_sso(fake).exchange("the-code", "the-verifier")
    assert token.character_id == fake.character_id
    assert token.name == "Test O'Pilot"
    assert token.owner == "owner-hash"
    assert token.scopes == ("esi-skills.read_skills.v1",)
    assert token.refresh_token == "refresh-1"
    assert token.expires_at > time.time()

    request = fake.token_request()
    assert request.method == "POST" and "authorization" not in request.headers
    assert fake.form() == {
        "grant_type": ["authorization_code"],
        "code": ["the-code"],
        "code_verifier": ["the-verifier"],
        "client_id": [CLIENT_ID],
    }


def test_refresh_returns_the_new_refresh_token() -> None:
    fake = FakeLogin()
    sso = make_sso(fake)
    token = sso.refresh("old")
    assert token.refresh_token == "refresh-1"
    assert fake.form()["grant_type"] == ["refresh_token"]
    assert fake.form()["refresh_token"] == ["old"]


def test_a_refused_code_is_an_error() -> None:
    with pytest.raises(SsoError, match="refused"):
        make_sso(FakeLogin()).exchange("bad", "v")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda c: {**c, "aud": ["someone-else", "EVE Online"]}, "(?i)audience"),
        (lambda c: {**c, "aud": [CLIENT_ID]}, "not meant for EVE Online"),
        (lambda c: {**c, "iss": "https://evil.example"}, "issued by"),
        (lambda c: {**c, "exp": int(time.time()) - 3600}, "expired"),
        (lambda c: {**c, "sub": "CORPORATION:EVE:1"}, "not for a character"),
    ],
)
def test_bad_tokens_are_refused(change: Any, message: str) -> None:
    fake = FakeLogin()
    fake.claims = change
    with pytest.raises(SsoError, match=message):
        make_sso(fake).exchange("code", "v")


def test_a_token_signed_by_another_key_is_refused() -> None:
    fake = FakeLogin()
    sso = make_sso(fake)
    with pytest.raises(SsoError, match="did not check out"):
        sso.validate(fake.access_token(key=new_key()))


def test_new_signing_keys_are_fetched_once() -> None:
    fake = FakeLogin()
    sso = make_sso(fake)
    sso.validate(fake.access_token())
    fake.key, fake.kid = new_key(), "key-2"  # CCP rotates its keys
    assert sso.validate(fake.access_token())["name"] == fake.name
    jwks = [r for r in fake.requests if r.url.path == "/oauth/jwks"]
    assert len(jwks) == 2

    with pytest.raises(SsoError, match="no signing key"):
        sso.validate(fake.access_token(kid="unknown"))


def test_no_client_id_means_no_login() -> None:
    with pytest.raises(SsoError, match="client ID"):
        Sso(SsoConfig(), "agent")


def test_claim_helpers() -> None:
    assert character_id({"sub": "CHARACTER:EVE:123"}) == 123
    assert scopes({"scp": "one"}) == ("one",)
    assert scopes({}) == ()


def test_character_store_keeps_when_first_added() -> None:
    now = [100.0]
    store = CharacterStore(connect(":memory:"), clock=lambda: now[0])
    store.save(1, "Bee", "o1", ["a", "b"], "r1")
    store.save(2, "Ann", "o2", [], "r2")
    now[0] = 200.0
    store.save(1, "Bee", "o3", ["a"], "r3")
    store.set_refresh_token(2, "r4")

    ann, bee = store.list()
    assert (ann.name, ann.refresh_token, ann.updated_at) == ("Ann", "r4", 100.0)
    assert (bee.owner, bee.scopes, bee.refresh_token) == ("o3", ("a",), "r3")
    assert (bee.added_at, bee.updated_at) == (100.0, 200.0)

    store.delete(1)
    assert store.get(1) is None
    assert [c.name for c in store.list()] == ["Ann"]
