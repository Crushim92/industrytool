"""EVE character login (EVE SSO, OAuth 2 with PKCE).

How it works (CCP's docs: https://developers.eveonline.com/docs/services/sso/):

1. ``LoginStarts.start`` makes a random ``state`` and a PKCE verifier. The user's
   browser goes to CCP's authorize URL with the verifier's hash.
2. CCP sends the browser back to the callback URL with a one-time ``code`` and the
   same ``state``. ``LoginStarts.take`` checks the state and returns the verifier.
3. ``Sso.exchange`` trades the code and verifier for an access token (about 20
   minutes) and a refresh token (until revoked).
4. Every access token is checked: signed by one of CCP's published keys, issued by
   CCP, meant for this app, and not expired.

PKCE proves the same app started and finished the login, so the client secret is
never needed and never stored. Only read scopes are asked for.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode

import httpx
import jwt

from industrytool.config import SsoConfig

# Read-only scopes. Changing this list means everyone must log in again, and the
# app registered at developers.eveonline.com must allow every scope here.
CHARACTER_SCOPES = (
    "esi-markets.read_character_orders.v1",
    "esi-industry.read_character_jobs.v1",
    "esi-assets.read_assets.v1",
    "esi-skills.read_skills.v1",
    "esi-characters.read_blueprints.v1",
    "esi-wallet.read_character_wallet.v1",
    "esi-characters.read_corporation_roles.v1",
    # Names of player structures where the character's assets are.
    "esi-universe.read_structures.v1",
)
# Each also needs a role in the corporation: see CORPORATION_ROLES.
CORPORATION_SCOPES = (
    "esi-markets.read_corporation_orders.v1",
    "esi-industry.read_corporation_jobs.v1",
    "esi-assets.read_corporation_assets.v1",
    "esi-corporations.read_blueprints.v1",
    "esi-wallet.read_corporation_wallets.v1",
)
SCOPES = CHARACTER_SCOPES + CORPORATION_SCOPES
ORDERS_SCOPE = "esi-markets.read_corporation_orders.v1"
WALLETS_SCOPE = "esi-wallet.read_corporation_wallets.v1"
# What each corporation read shows, and the in-game roles that allow it (any one).
# From ESI's spec (x-required-roles).
CORPORATION_ROLES: dict[str, tuple[str, tuple[str, ...]]] = {
    "esi-markets.read_corporation_orders.v1": ("market orders", ("Accountant", "Trader")),
    "esi-industry.read_corporation_jobs.v1": ("industry jobs", ("Factory_Manager",)),
    "esi-assets.read_corporation_assets.v1": ("assets", ("Director",)),
    "esi-corporations.read_blueprints.v1": ("blueprints", ("Director",)),
    "esi-wallet.read_corporation_wallets.v1": (
        "wallets",
        ("Accountant", "Junior_Accountant"),
    ),
}

# CCP's docs: accept either form of the issuer and nothing else.
ISSUERS = frozenset({"login.eveonline.com", "https://login.eveonline.com"})
AUDIENCE = "EVE Online"
ALGORITHMS = ["RS256", "ES256"]
# A login not finished within this long is forgotten. CCP's code lasts 5 minutes.
LOGIN_TIMEOUT_SECONDS = 600.0
MAX_PENDING_LOGINS = 20
# Seconds of clock difference allowed when checking a token's expiry.
LEEWAY_SECONDS = 30


class SsoError(Exception):
    """A login or token refresh failed."""


class LoginRefused(SsoError):
    """EVE refused a code or refresh token: the character must log in again."""


@dataclass(frozen=True)
class Token:
    access_token: str
    refresh_token: str
    expires_at: float  # unix seconds
    character_id: int
    name: str
    # Changes when the character moves to another EVE account.
    owner: str
    scopes: tuple[str, ...]


def pkce_pair() -> tuple[str, str]:
    """A PKCE (verifier, challenge): 32 random bytes and their SHA-256, base64url."""
    verifier = _b64(secrets.token_bytes(32))
    return verifier, _b64(hashlib.sha256(verifier.encode("ascii")).digest())


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class LoginStarts:
    """Logins started but not finished: state -> PKCE verifier. Thread-safe."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._pending: dict[str, tuple[str, float]] = {}

    def start(self) -> tuple[str, str]:
        """A new login's (state, PKCE challenge)."""
        state = secrets.token_urlsafe(24)
        verifier, challenge = pkce_pair()
        with self._lock:
            self._expire()
            while len(self._pending) >= MAX_PENDING_LOGINS:
                del self._pending[next(iter(self._pending))]  # oldest first
            self._pending[state] = (verifier, self._clock())
        return state, challenge

    def take(self, state: str) -> str | None:
        """The verifier of the login with this state, once; None if unknown or expired."""
        with self._lock:
            self._expire()
            entry = self._pending.pop(state, None)
        return entry[0] if entry else None

    def _expire(self) -> None:
        cutoff = self._clock() - LOGIN_TIMEOUT_SECONDS
        for state in [s for s, (_, at) in self._pending.items() if at < cutoff]:
            del self._pending[state]


class Sso:
    """Talks to CCP's login server. Reads its endpoints and keys from its metadata."""

    def __init__(
        self,
        config: SsoConfig,
        user_agent: str,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not config.client_id:
            raise SsoError("no client ID: set sso.client_id in config/config.yaml")
        self._cfg = config
        self._clock = clock
        self._lock = threading.Lock()
        self._metadata: dict[str, Any] | None = None
        self._keys: jwt.PyJWKSet | None = None
        self._http = httpx.Client(
            timeout=config.timeout_seconds,
            transport=transport,
            headers={"User-Agent": user_agent, "Accept": "application/json"},
        )

    def close(self) -> None:
        self._http.close()

    def authorize_url(self, state: str, challenge: str) -> str:
        """Where to send the browser to log in."""
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self._cfg.client_id,
                "redirect_uri": self._cfg.callback_url,
                "scope": " ".join(SCOPES),
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
            quote_via=quote,  # spaces as %20, as CCP's docs show
        )
        return f"{self._endpoint('authorization_endpoint')}?{query}"

    def exchange(self, code: str, verifier: str) -> Token:
        """Trade the callback's one-time code for tokens."""
        return self._token(
            {"grant_type": "authorization_code", "code": code, "code_verifier": verifier}
        )

    def refresh(self, refresh_token: str) -> Token:
        """A new access token. Store the refresh token it returns: CCP may change it."""
        return self._token({"grant_type": "refresh_token", "refresh_token": refresh_token})

    def _token(self, form: Mapping[str, str]) -> Token:
        try:
            response = self._http.post(
                self._endpoint("token_endpoint"),
                data={**form, "client_id": self._cfg.client_id},
            )
        except httpx.HTTPError as e:
            raise SsoError(f"could not reach EVE's login server: {e}") from e
        if response.status_code in (400, 401):
            raise LoginRefused(f"EVE refused the login ({response.status_code}): {response.text}")
        if response.status_code != 200:
            raise SsoError(f"EVE's login server refused ({response.status_code}): {response.text}")
        body = response.json()
        try:
            access, refresh = str(body["access_token"]), str(body["refresh_token"])
        except (KeyError, TypeError) as e:
            raise SsoError("EVE's login server sent no tokens") from e
        claims = self.validate(access)
        return Token(
            access_token=access,
            refresh_token=refresh,
            expires_at=float(claims["exp"]),
            character_id=character_id(claims),
            name=str(claims.get("name", "")),
            owner=str(claims.get("owner", "")),
            scopes=scopes(claims),
        )

    def validate(self, access_token: str) -> dict[str, Any]:
        """The token's claims, once its signature, issuer, audience and expiry check out."""
        try:
            kid = jwt.get_unverified_header(access_token).get("kid")
            key = self._key(kid)
            claims: dict[str, Any] = jwt.decode(
                access_token,
                key.key,
                algorithms=ALGORITHMS,
                audience=self._cfg.client_id,
                leeway=LEEWAY_SECONDS,
                options={"require": ["exp", "sub", "aud", "iss"]},
            )
        except jwt.PyJWTError as e:
            raise SsoError(f"EVE's login token did not check out: {e}") from e
        if claims["iss"] not in ISSUERS:
            raise SsoError(f"token issued by {claims['iss']!r}, not EVE's login server")
        audience = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
        if AUDIENCE not in audience:
            raise SsoError("token is not meant for EVE Online")
        return claims

    # -- CCP's metadata and keys ---------------------------------------------------

    def _endpoint(self, name: str) -> str:
        value = self._meta().get(name)
        if not isinstance(value, str) or not value.startswith("https://"):
            raise SsoError(f"EVE's login metadata has no {name}")
        return value

    def _meta(self) -> dict[str, Any]:
        with self._lock:
            if self._metadata is None:
                url = f"{self._cfg.login_url.rstrip('/')}/.well-known/oauth-authorization-server"
                self._metadata = self._get_json(url)
            return self._metadata

    def _key(self, kid: str | None) -> jwt.PyJWK:
        """The signing key with this id. Keys are fetched again once if it is unknown."""
        for refetch in (False, True):
            keys = self._keys if self._keys is not None and not refetch else self._fetch_keys()
            for key in keys.keys:
                if kid is None or key.key_id == kid:
                    return key
        raise SsoError(f"EVE's login server has no signing key {kid!r}")

    def _fetch_keys(self) -> jwt.PyJWKSet:
        keys = jwt.PyJWKSet.from_dict(self._get_json(self._endpoint("jwks_uri")))
        with self._lock:
            self._keys = keys
        return keys

    def _get_json(self, url: str) -> dict[str, Any]:
        try:
            response = self._http.get(url)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as e:
            raise SsoError(f"could not read {url}: {e}") from e
        if not isinstance(data, dict):
            raise SsoError(f"unexpected reply from {url}")
        return data


def character_id(claims: Mapping[str, Any]) -> int:
    """The character ID from a token's subject, ``CHARACTER:EVE:<id>``."""
    sub = str(claims.get("sub", ""))
    kind, _, number = sub.rpartition(":")
    if kind != "CHARACTER:EVE" or not number.isdigit():
        raise SsoError(f"token is not for a character: {sub!r}")
    return int(number)


def scopes(claims: Mapping[str, Any]) -> tuple[str, ...]:
    """The scopes granted. CCP sends a string when there is only one."""
    raw = claims.get("scp", [])
    return (raw,) if isinstance(raw, str) else tuple(str(s) for s in raw)
