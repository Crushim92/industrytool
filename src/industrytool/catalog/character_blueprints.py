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


def original_counts(blueprint_lists: Iterable[Iterable[dict[str, Any]]]) -> dict[int, int]:
    """Blueprint type ID -> how many originals are held, across all the lists."""
    counts: dict[int, int] = {}
    for listing in blueprint_lists:
        for bp in listing:
            if int(bp.get("quantity", 0)) == ORIGINAL:
                type_id = int(bp["type_id"])
                counts[type_id] = counts.get(type_id, 0) + 1
    return counts


# ESI industry job activities that only run from an original: TE and ME research,
# copying, and reactions (ESI numbers reactions 9; the static data uses 11).
_ORIGINAL_ONLY_ACTIVITIES = frozenset({3, 4, 5, 9, 11})


def originals_in_jobs(job_lists: Iterable[Iterable[dict[str, Any]]]) -> dict[int, int]:
    """Blueprint type ID -> distinct originals seen in jobs that need one.

    Catches originals in a corporation's hangars when its blueprint list can't be
    read (that needs the Director role) but its jobs can. Manufacturing is left out:
    it runs from copies too.
    """
    seen: dict[int, set[int]] = {}
    for listing in job_lists:
        for job in listing:
            if int(job.get("activity_id", 0)) in _ORIGINAL_ONLY_ACTIVITIES:
                seen.setdefault(int(job["blueprint_type_id"]), set()).add(int(job["blueprint_id"]))
    return {type_id: len(ids) for type_id, ids in seen.items()}
