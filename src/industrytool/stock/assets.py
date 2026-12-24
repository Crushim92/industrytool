"""What sits in hangars, by station or structure, from ESI's asset lists.

An asset's ``location_id`` is a station, a structure, a solar system (in space) or
another asset (a container, a ship, a corporation office). Items inside other
assets count at the station or structure the outermost one sits in.

Counted: packaged and stacked items. Not counted: assembled things (ships in use,
containers, blueprint copies: ESI marks them ``is_singleton``), modules fitted to a
ship, and anything in space.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

# EVE's ID ranges (CCP's documented ID ranges).
STATIONS = range(60_000_000, 64_000_000)
FIRST_STRUCTURE = 1_000_000_000_000
# Flags of modules fitted to a ship.
FITTED = ("HiSlot", "MedSlot", "LoSlot", "RigSlot", "SubSystemSlot", "ServiceSlot")


def is_dockable(location_id: int) -> bool:
    """A station or a player structure."""
    return location_id in STATIONS or location_id >= FIRST_STRUCTURE


def hangar_stock(asset_lists: Iterable[list[dict[str, Any]]]) -> dict[int, Counter[int]]:
    """Station or structure ID -> type ID -> units, from one or more asset lists.

    Each list is resolved on its own (a character's or a corporation's), since an
    asset's container is always in the same list.
    """
    result: dict[int, Counter[int]] = {}
    for assets in asset_lists:
        parent = {int(a["item_id"]): int(a["location_id"]) for a in assets}
        for a in assets:
            if a.get("is_singleton") or str(a.get("location_flag", "")).startswith(FITTED):
                continue
            root = _root(int(a["location_id"]), parent)
            if root is None or not is_dockable(root):
                continue
            result.setdefault(root, Counter())[int(a["type_id"])] += int(a["quantity"])
    return result


def _root(location_id: int, parent: Mapping[int, int]) -> int | None:
    """Follow containers out to the place they sit; None for a loop."""
    seen = set()
    while location_id in parent:
        if location_id in seen:
            return None
        seen.add(location_id)
        location_id = parent[location_id]
    return location_id
