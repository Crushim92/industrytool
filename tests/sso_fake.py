"""A stand-in for CCP's login server: metadata, signing keys and the token endpoint."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from industrytool.config import SsoConfig

LOGIN = "https://login.example"
CLIENT_ID = "test-client"
CONFIG = SsoConfig(client_id=CLIENT_ID, login_url=LOGIN)


def new_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeLogin:
    """Serves CCP's endpoints. Every request is recorded in ``requests``."""

    def __init__(self) -> None:
        self.key = new_key()
        self.kid = "key-1"
        self.requests: list[httpx.Request] = []
        self.character_id = 90000001
        self.name = "Test O'Pilot"
        self.scopes: Any = ["esi-skills.read_skills.v1"]
        # Tests change the token's claims through this.
        self.claims: Callable[[dict[str, Any]], dict[str, Any]] = lambda c: c
        self.refresh_tokens = iter(f"refresh-{n}" for n in range(1, 100))
        self.refuse_refresh = False  # as when the login was revoked

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def access_token(self, key: rsa.RSAPrivateKey | None = None, kid: str | None = None) -> str:
        claims = {
            "sub": f"CHARACTER:EVE:{self.character_id}",
            "name": self.name,
            "owner": "owner-hash",
            "scp": self.scopes,
            "aud": [CLIENT_ID, "EVE Online"],
            "iss": "https://login.eveonline.com",
            "exp": int(time.time()) + 1200,
        }
        return jwt.encode(
            self.claims(claims),
            key or self.key,
            algorithm="RS256",
            headers={"kid": kid or self.kid},
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/.well-known/oauth-authorization-server":
            return httpx.Response(
                200,
                json={
                    "issuer": "https://login.eveonline.com",
                    "authorization_endpoint": f"{LOGIN}/v2/oauth/authorize",
                    "token_endpoint": f"{LOGIN}/v2/oauth/token",
                    "jwks_uri": f"{LOGIN}/oauth/jwks",
                },
            )
        if path == "/oauth/jwks":
            public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
            return httpx.Response(
                200, json={"keys": [{**public, "kid": self.kid, "alg": "RS256", "use": "sig"}]}
            )
        if path == "/v2/oauth/token":
            form = parse_qs(request.content.decode())
            revoked = self.refuse_refresh and form.get("grant_type") == ["refresh_token"]
            if form.get("code") == ["bad"] or revoked:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(
                200,
                json={
                    "access_token": self.access_token(),
                    "expires_in": 1199,
                    "token_type": "Bearer",
                    "refresh_token": next(self.refresh_tokens),
                },
            )
        return httpx.Response(404)

    def token_request(self) -> httpx.Request:
        return [r for r in self.requests if r.url.path == "/v2/oauth/token"][-1]

    def form(self) -> dict[str, list[str]]:
        """The last token request's form."""
        return parse_qs(self.token_request().content.decode())


class FakeEsi:
    """ESI's character, corporation and roles routes. Logged-in routes need a token
    that ``login`` issued for that character."""

    def __init__(self, login: FakeLogin, roles: list[str] | None = None) -> None:
        self.login = login
        self.roles = roles if roles is not None else ["Factory_Manager"]
        self.requests: list[httpx.Request] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        cid = self.login.character_id
        if path == f"/characters/{cid}/":
            return httpx.Response(200, json={"name": self.login.name, "corporation_id": 98000001})
        if path == "/corporations/98000001/":
            return httpx.Response(200, json={"name": "Test Corp", "ticker": "TEST"})
        if path == f"/characters/{cid}/roles/":
            auth = request.headers.get("authorization", "")
            claims = jwt.decode(auth.removeprefix("Bearer "), options={"verify_signature": False})
            if claims["sub"] != f"CHARACTER:EVE:{cid}":
                return httpx.Response(403, json={"error": "token is for someone else"})
            return httpx.Response(200, json={"roles": self.roles})
        return httpx.Response(404, json={"error": "not found"})
