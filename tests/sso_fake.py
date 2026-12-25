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
# Where the fake character's assets are: Tritanium at a station, Pyerite at a structure.
STATION, STRUCTURE = 60003760, 1035466617946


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


def job(
    job_id: int, status: str, start: str, end: str, runs: int = 1, installer: int = 90000001
) -> dict[str, Any]:
    """An industry job as ESI sends it: Damage Control II at the structure."""
    return {
        "job_id": job_id, "activity_id": 1, "status": status, "runs": runs,
        "blueprint_type_id": 2049, "product_type_id": 2048,
        "start_date": start, "end_date": end, "installer_id": installer,
        "facility_id": STRUCTURE, "location_id": STRUCTURE, "output_location_id": STRUCTURE,
    }  # fmt: skip


class FakeEsi:
    """ESI's character, corporation and data routes. Logged-in routes need a token
    that ``login`` issued for that character; corporation routes need roles."""

    def __init__(self, login: FakeLogin, roles: list[str] | None = None) -> None:
        self.login = login
        self.roles = roles if roles is not None else ["Factory_Manager"]
        self.requests: list[httpx.Request] = []
        c, corp = f"/characters/{login.character_id}/", "/corporations/98000001/"
        # Logged-in routes and what they send; lists are paged two to a page if asked.
        self.data: dict[str, Any] = {
            f"{c}orders/": [
                {
                    "order_id": 1,
                    "type_id": 2048,
                    "price": 999999.0,
                    "volume_remain": 3,
                    "volume_total": 5,
                    "location_id": STATION,
                    "region_id": 10000002,
                    "issued": "2026-12-20T00:00:00Z",
                    "duration": 90,
                    "is_corporation": False,
                }
            ],
            f"{c}industry/jobs/": [
                job(1, "delivered", "2026-12-20T00:00:00Z", "2026-12-21T00:00:00Z"),
                job(2, "active", "2026-12-20T00:00:00Z", "2099-01-01T00:00:00Z", runs=4),
            ],
            f"{c}assets/": [
                {
                    "item_id": n,
                    "location_id": STATION,
                    "location_flag": "Hangar",
                    "type_id": 34,
                    "quantity": 100,
                    "is_singleton": False,
                }
                for n in range(4)
            ]
            + [
                {
                    "item_id": 9,
                    "location_id": STRUCTURE,
                    "location_flag": "Hangar",
                    "type_id": 35,
                    "quantity": 7,
                    "is_singleton": False,
                }
            ],
            f"{c}skills/": {
                "skills": [
                    {"skill_id": 3380, "active_skill_level": 4, "trained_skill_level": 4},
                    {"skill_id": 3388, "active_skill_level": 2, "trained_skill_level": 2},
                ],
                "total_sp": 1,
            },
            f"{c}blueprints/": [],
            f"{c}wallet/transactions/": [
                {
                    "transaction_id": 7,
                    "date": "2026-12-22T10:00:00Z",
                    "type_id": 2048,
                    "quantity": 2,
                    "unit_price": 500000.0,
                    "is_buy": False,
                    "is_personal": True,
                    "location_id": STATION,
                    "client_id": 1,
                    "journal_ref_id": 70,
                },
            ],
            f"{c}wallet/journal/": [
                {
                    "id": 70,
                    "date": "2026-12-22T10:00:00Z",
                    "ref_type": "market_transaction",
                    "amount": 1000000.0,
                    "description": "sold",
                },
                {
                    "id": 71,
                    "date": "2026-12-22T10:00:00Z",
                    "ref_type": "transaction_tax",
                    "amount": -36000.0,
                },
                {
                    "id": 72,
                    "date": "2026-12-21T08:00:00Z",
                    "ref_type": "industry_job_tax",
                    "amount": -12000.0,
                },
            ],
            f"{corp}industry/jobs/": [
                job(10, "delivered", "2026-12-20T00:00:00Z", "2026-12-21T00:00:00Z"),
                job(11, "delivered", "2026-12-20T00:00:00Z", "2026-12-22T00:00:00Z"),
                job(
                    12, "delivered", "2026-12-20T00:00:00Z", "2026-12-22T00:00:00Z", installer=12345
                ),  # another member's
            ],
            **{f"{corp}wallets/{d}/transactions/": [{"transaction_id": d}] for d in range(1, 8)},
        }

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
        if path == f"/universe/stations/{STATION}/":
            return httpx.Response(200, json={"name": "Jita IV - Moon 4"})
        auth = request.headers.get("authorization", "")
        if not auth:
            return httpx.Response(401, json={"error": "not logged in"})
        claims = jwt.decode(auth.removeprefix("Bearer "), options={"verify_signature": False})
        if claims["sub"] != f"CHARACTER:EVE:{cid}":
            return httpx.Response(403, json={"error": "token is for someone else"})
        if path == f"/characters/{cid}/roles/":
            return httpx.Response(200, json={"roles": self.roles})
        if path == f"/universe/structures/{STRUCTURE}/":
            return httpx.Response(200, json={"name": "KQK - Sotiyo"})
        corp = "/corporations/98000001/"
        needs = {f"{corp}industry/jobs/": "Factory_Manager", f"{corp}wallets/": "Accountant"}
        for prefix, role in needs.items():
            if path.startswith(prefix) and role not in self.roles:
                return httpx.Response(403, json={"error": "missing role"})
        data = self.data.get(path)
        if data is None:
            return httpx.Response(404, json={"error": "not found"})
        if isinstance(data, list) and "page" in request.url.params:
            pages = [data[i : i + 2] for i in range(0, len(data), 2)] or [[]]
            return httpx.Response(
                200,
                json=pages[int(request.url.params["page"]) - 1],
                headers={
                    "X-Pages": str(len(pages)),
                    "Last-Modified": "Thu, 24 Dec 2026 12:00:00 GMT",
                },
            )
        return httpx.Response(200, json=data)
