"""Blueprint originals from characters' and corporations' blueprint lists (ESI).

ESI marks an original with ``quantity`` -1 (a copy is -2) and ``runs`` -1. Of
several originals of one blueprint, the best counts: highest ME, then TE.
Copies are left out: the steady-state plan invents its T2 copies anyway.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

ORIGINAL = -1


def originals(blueprint_lists: Iterable[Iterable[dict[str, Any]]]) -> dict[int, tuple[int, int]]:
    """Blueprint type ID -> (ME, TE) of the best original held."""
    best: dict[int, tuple[int, int]] = {}
    for listing in blueprint_lists:
        for bp in listing:
            if int(bp.get("quantity", 0)) != ORIGINAL:
                continue
            type_id = int(bp["type_id"])
            me_te = (int(bp["material_efficiency"]), int(bp["time_efficiency"]))
            best[type_id] = max(me_te, best.get(type_id, me_te))
    return best
