"""Your industry jobs, from ESI's job lists: what finished when, and what is still running.

A character's list holds the jobs it installed for itself; a corporation's holds
every member's, kept here to the ones your characters installed. EVE keeps about 90
days of finished jobs. A job ends ``delivered`` once its output is collected (then
the output is in the assets), or sits finished until then. EVE's asset lists lag its
job lists by up to an hour, so output delivered since the asset list was made isn't in
it yet.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from industrytool.engine.schedule import SlotKind
from industrytool.engine.types import Activity

# ESI's activity IDs. Reactions are 9 in ESI's job lists (11 in the static data).
MANUFACTURING_ID = 1
REACTION_IDS = frozenset({9, 11})
ACTIVITIES = {MANUFACTURING_ID: Activity.MANUFACTURING, 9: Activity.REACTION, 11: Activity.REACTION}
# Statuses whose output is not in the assets yet.
NOT_DELIVERED = frozenset({"active", "paused", "ready"})
FINISHED = frozenset({"delivered", "ready"})


@dataclass(frozen=True)
class Job:
    job_id: int
    kind: SlotKind
    status: str
    product_type_id: int | None
    units: int  # output units: runs x units per run; 0 for science jobs
    start: datetime
    end: datetime
    location_id: int  # the station or structure it runs in
    installer_id: int
    # Delivered, but after the asset list was made: the output isn't in it yet.
    missing_from_assets: bool = False

    def finished_by(self, when: datetime) -> bool:
        return self.status in FINISHED or (self.status in NOT_DELIVERED and self.end <= when)


def slot_kind(activity_id: int) -> SlotKind:
    if activity_id == MANUFACTURING_ID:
        return SlotKind.MANUFACTURING
    if activity_id in REACTION_IDS:
        return SlotKind.REACTION
    return SlotKind.SCIENCE  # research, copying, invention, reverse engineering


def parse_jobs(
    character_jobs: Iterable[Iterable[dict[str, Any]]],
    corporation_jobs: Iterable[Iterable[dict[str, Any]]],
    character_ids: Collection[int],
    units_per_run: Callable[[int, Activity], int | None],
) -> list[Job]:
    """Your jobs, each once. ``units_per_run(blueprint type, activity)`` gives a
    manufacturing or reaction blueprint's output per run. A job's ``assets_modified_at``
    (added to ESI's entry) is when its owner's asset list was made, where known."""
    raw: dict[int, dict[str, Any]] = {}
    for listing in character_jobs:
        for j in listing:
            raw[int(j["job_id"])] = j
    for listing in corporation_jobs:
        for j in listing:
            if j.get("installer_id") in character_ids:
                raw[int(j["job_id"])] = j
    jobs = []
    for job_id, j in raw.items():
        activity = ACTIVITIES.get(int(j["activity_id"]))
        per_run = units_per_run(int(j["blueprint_type_id"]), activity) if activity else None
        product = j.get("product_type_id")
        jobs.append(
            Job(
                job_id=job_id,
                kind=slot_kind(int(j["activity_id"])),
                status=str(j["status"]),
                product_type_id=int(product) if product is not None else None,
                units=int(j["runs"]) * per_run if per_run else 0,
                start=_when(j["start_date"]),
                end=_when(j["end_date"]),
                location_id=int(j.get("location_id") or j.get("station_id") or j["facility_id"]),
                installer_id=int(j["installer_id"]),
                missing_from_assets=_delivered_since(j, j.get("assets_modified_at")),
            )
        )
    return sorted(jobs, key=lambda job: job.end)


def on_the_way(jobs: Iterable[Job]) -> dict[int, Counter[int]]:
    """Location -> type -> units that running or uncollected jobs will deliver there,
    and those just delivered that the asset list doesn't show yet."""
    result: dict[int, Counter[int]] = {}
    for job in jobs:
        coming = job.status in NOT_DELIVERED or job.missing_from_assets
        if coming and job.units and job.product_type_id is not None:
            result.setdefault(job.location_id, Counter())[job.product_type_id] += job.units
    return result


@dataclass(frozen=True)
class WeekReport:
    since: datetime
    until: datetime
    finished: Counter[SlotKind]  # jobs that finished in the period
    running: Counter[SlotKind]  # jobs still running at its end
    made: Counter[int]  # type -> units from manufacturing and reactions finished in it


def week_report(jobs: Iterable[Job], since: datetime, until: datetime) -> WeekReport:
    finished: Counter[SlotKind] = Counter()
    running: Counter[SlotKind] = Counter()
    made: Counter[int] = Counter()
    for job in jobs:
        if job.status in ("cancelled", "reverted"):
            continue
        if since < job.end <= until and job.finished_by(until):
            finished[job.kind] += 1
            if job.units and job.product_type_id is not None:
                made[job.product_type_id] += job.units
        elif job.start <= until < job.end:
            running[job.kind] += 1
    return WeekReport(since, until, finished, running, made)


def _delivered_since(job: dict[str, Any], assets_modified_at: float | None) -> bool:
    completed = job.get("completed_date")
    if job["status"] != "delivered" or not completed or assets_modified_at is None:
        return False
    return _when(completed).timestamp() > assets_modified_at


def _when(raw: str) -> datetime:
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))
