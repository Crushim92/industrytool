"""What the app reads for logged-in characters and their corporations.

Each dataset is one ESI route. Characters read their own; a corporation's are read
once, through the first character whose roles allow it (see esi/characters.py).
Reads honour ESI's cache times through the client, so reading again early is free.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from industrytool.esi.client import EsiClient, EsiError, Login
from industrytool.stock.assets import STATIONS

STRUCTURE_SCOPE = "esi-universe.read_structures.v1"
# A corporation has seven wallet divisions, numbered 1 to 7.
WALLET_DIVISIONS = range(1, 8)


@dataclass(frozen=True)
class Dataset:
    name: str
    label: str
    scope: str
    # ``{id}`` is the character or corporation ID; ``{division}`` a wallet division.
    path: str
    paged: bool = False
    params: dict[str, Any] = field(default_factory=dict)
    by_division: bool = False


CHARACTER = "character"
CORPORATION = "corporation"

CHARACTER_DATASETS = (
    Dataset("orders", "market orders", "esi-markets.read_character_orders.v1",
            "/characters/{id}/orders/"),
    # Completed jobs too (EVE keeps about 90 days): "Week done" needs them.
    Dataset("jobs", "industry jobs", "esi-industry.read_character_jobs.v1",
            "/characters/{id}/industry/jobs/", params={"include_completed": "true"}),
    Dataset("assets", "assets", "esi-assets.read_assets.v1",
            "/characters/{id}/assets/", paged=True),
    Dataset("skills", "skills", "esi-skills.read_skills.v1", "/characters/{id}/skills/"),
    Dataset("blueprints", "blueprints", "esi-characters.read_blueprints.v1",
            "/characters/{id}/blueprints/", paged=True),
    Dataset("transactions", "wallet transactions", "esi-wallet.read_character_wallet.v1",
            "/characters/{id}/wallet/transactions/"),
    # Fees, taxes and job costs for the Results page (EVE keeps 30 days).
    Dataset("journal", "wallet journal", "esi-wallet.read_character_wallet.v1",
            "/characters/{id}/wallet/journal/", paged=True),
)  # fmt: skip

CORPORATION_DATASETS = (
    Dataset("orders", "market orders", "esi-markets.read_corporation_orders.v1",
            "/corporations/{id}/orders/", paged=True),
    Dataset("jobs", "industry jobs", "esi-industry.read_corporation_jobs.v1",
            "/corporations/{id}/industry/jobs/", paged=True,
            params={"include_completed": "true"}),
    Dataset("assets", "assets", "esi-assets.read_corporation_assets.v1",
            "/corporations/{id}/assets/", paged=True),
    Dataset("blueprints", "blueprints", "esi-corporations.read_blueprints.v1",
            "/corporations/{id}/blueprints/", paged=True),
    Dataset("transactions", "wallet transactions", "esi-wallet.read_corporation_wallets.v1",
            "/corporations/{id}/wallets/{division}/transactions/", by_division=True),
)  # fmt: skip


def read(esi: EsiClient, login: Login, dataset: Dataset, owner_id: int) -> Any:
    """The dataset's data for this character or corporation, as ESI sends it.

    Wallet transactions of a corporation come from each division in turn; each
    entry gets its ``division``.
    """
    if dataset.by_division:
        entries: list[Any] = []
        for division in WALLET_DIVISIONS:
            path = dataset.path.format(id=owner_id, division=division)
            for entry in esi.get(path, dataset.params or None, login=login).data:
                entries.append({**entry, "division": division})
        return entries
    path = dataset.path.format(id=owner_id)
    if dataset.paged:
        return esi.get_all_pages(path, dataset.params or None, login=login)
    return esi.get(path, dataset.params or None, login=login).data


def modified_at(esi: EsiClient, login: Login, dataset: Dataset, owner_id: int) -> float | None:
    """When EVE made the data just read, or None if it didn't say."""
    if dataset.by_division:
        return None
    params = {**dataset.params, "page": 1} if dataset.paged else dataset.params or None
    return esi.cached_modified(dataset.path.format(id=owner_id), params, login=login)


def count(data: Any) -> int:
    """Entries in a dataset: list items, or a character's skills."""
    if isinstance(data, dict):
        return len(data.get("skills", []))
    return len(data) if isinstance(data, list) else 0


def location_name(esi: EsiClient, location_id: int, login: Login | None) -> str | None:
    """A station's name (public), or a structure's (needs a login with STRUCTURE_SCOPE
    and docking access there). None if EVE won't say."""
    if location_id in STATIONS:
        return str(esi.get(f"/universe/stations/{location_id}/").data["name"])
    if login is None:
        return None
    try:
        return str(esi.get(f"/universe/structures/{location_id}/", login=login).data["name"])
    except EsiError as e:
        if e.status_code in (401, 403, 404):
            return None
        raise
