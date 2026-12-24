"""Industry jobs from ESI: dedupe, your installers only, output on its way, the week report."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from industrytool.engine.schedule import SlotKind
from industrytool.engine.types import Activity
from industrytool.stock.jobs import on_the_way, parse_jobs, slot_kind, week_report

ME, STRANGER = 1, 99
PLANT, OTHER = 1_000_000_000_001, 60003760


def job(
    job_id: int, activity: int, status: str, start: str, end: str, **extra: Any
) -> dict[str, Any]:
    return {"job_id": job_id, "activity_id": activity, "status": status, "runs": 2,
            "blueprint_type_id": 100 + activity, "product_type_id": 200 + activity,
            "start_date": f"2026-12-{start}T00:00:00Z", "end_date": f"2026-12-{end}T00:00:00Z",
            "installer_id": ME, "facility_id": PLANT, **extra}  # fmt: skip


def per_run(blueprint: int, activity: Activity) -> int | None:
    return {(101, Activity.MANUFACTURING): 1, (109, Activity.REACTION): 200}.get(
        (blueprint, activity)
    )


JOBS = parse_jobs(
    [
        [
            job(1, 9, "delivered", "10", "12", station_id=PLANT),
            job(2, 1, "active", "15", "20", station_id=PLANT),  # finished, not yet collected
            job(3, 8, "delivered", "16", "17", station_id=PLANT),  # invention: no units
            job(4, 1, "active", "18", "30", station_id=PLANT),  # still running
        ]
    ],
    [
        [
            job(1, 9, "delivered", "10", "12", location_id=PLANT),  # same job: once
            job(5, 9, "active", "19", "28", location_id=OTHER),
            job(6, 1, "delivered", "16", "18", location_id=PLANT, installer_id=STRANGER),
            job(7, 1, "cancelled", "16", "18", location_id=PLANT),
        ]
    ],
    {ME},
    per_run,
)


def at(day: int) -> datetime:
    return datetime(2026, 12, day, tzinfo=UTC)


def test_slot_kinds() -> None:
    assert [slot_kind(a) for a in (1, 9, 11, 3, 4, 5, 8)] == [
        SlotKind.MANUFACTURING, SlotKind.REACTION, SlotKind.REACTION,
        *[SlotKind.SCIENCE] * 4,
    ]  # fmt: skip


def test_your_jobs_once_with_their_output() -> None:
    assert sorted(j.job_id for j in JOBS) == [1, 2, 3, 4, 5, 7]  # 6 is another member's
    units = {j.job_id: j.units for j in JOBS}
    assert units == {1: 400, 2: 2, 3: 0, 4: 2, 5: 400, 7: 2}


def test_output_on_its_way_until_collected() -> None:
    # 2 (finished, not collected) and 4 (running) at the plant; 5 elsewhere. 1 is delivered.
    assert on_the_way(JOBS) == {PLANT: {201: 4}, OTHER: {209: 400}}


def test_week_report() -> None:
    report = week_report(JOBS, at(14), at(21))
    assert report.finished == {SlotKind.MANUFACTURING: 1, SlotKind.SCIENCE: 1}  # 2 and 3
    assert report.running == {SlotKind.MANUFACTURING: 1, SlotKind.REACTION: 1}  # 4 and 5
    assert report.made == {201: 2}
    earlier = week_report(JOBS, at(7), at(14))
    assert earlier.finished == {SlotKind.REACTION: 1} and earlier.made == {209: 400}
