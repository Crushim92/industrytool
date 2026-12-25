"""Blueprint originals a plan needs (catalog.blueprint_needs)."""

from __future__ import annotations

from decimal import Decimal as D

from industrytool.catalog.blueprint_needs import BlueprintNeed, _most_at_once
from industrytool.catalog.character_blueprints import original_counts
from industrytool.engine.schedule import Job, Placed, SlotKind

S = SlotKind.SCIENCE
BP = 100


def placed(key: str, start: int, seconds: int, kind: SlotKind = S) -> Placed:
    return Placed(Job(key, kind, D(seconds)), 0, D(start), D(start + seconds))


def test_originals_are_counted_across_characters_and_copies_are_not() -> None:
    alice = [{"type_id": BP, "quantity": -1}, {"type_id": BP, "quantity": -2}]
    corp = [{"type_id": BP, "quantity": -1}, {"type_id": 7, "quantity": -1}]
    assert original_counts([alice, corp]) == {BP: 2, 7: 1}


def test_jobs_side_by_side_need_an_original_each() -> None:
    jobs = [placed("0:copy:30:0", 0, 100), placed("0:copy:30:1", 0, 100)]
    assert _most_at_once(jobs, {"copy:30": BP}, {}) == {BP: 2}


def test_jobs_one_after_another_share_one_original() -> None:
    jobs = [placed("0:copy:30:0", 0, 100), placed("1:copy:30:0", 100, 100)]
    assert _most_at_once(jobs, {"copy:30": BP}, {}) == {BP: 1}


def test_an_original_stays_in_its_job_until_the_login_that_delivers_it() -> None:
    # The first job ends at 100 but is delivered at the login at 1000.
    jobs = [placed("0:copy:30:0", 0, 100), placed("1:copy:30:0", 500, 100)]
    assert _most_at_once(jobs, {"copy:30": BP}, {S: D(1000)}) == {BP: 2}


def test_two_items_copied_from_one_blueprint_count_together() -> None:
    # A Venture is copied for both the Endurance and the Prospect.
    jobs = [placed("0:copy:30:0", 0, 100), placed("0:copy:31:0", 50, 100)]
    assert _most_at_once(jobs, {"copy:30": BP, "copy:31": BP}, {}) == {BP: 2}


def test_missing_and_its_cost() -> None:
    need = BlueprintNeed(BP, "Venture Blueprint", ("copy for Endurance",), False, 3, 1, D(10))
    assert need.missing == 2 and need.missing_cost == 20
    assert BlueprintNeed(BP, "x", (), True, 1, 4, None).missing_cost == 0


def test_originals_seen_in_jobs_that_need_one() -> None:
    from industrytool.catalog.character_blueprints import originals_in_jobs

    corp_jobs = [
        {"activity_id": 9, "blueprint_type_id": 1, "blueprint_id": 11},  # reaction
        {"activity_id": 9, "blueprint_type_id": 1, "blueprint_id": 11},  # same formula again
        {"activity_id": 9, "blueprint_type_id": 1, "blueprint_id": 12},
        {"activity_id": 5, "blueprint_type_id": 2, "blueprint_id": 21},  # copying
        {"activity_id": 1, "blueprint_type_id": 3, "blueprint_id": 31},  # could be a copy
    ]
    assert originals_in_jobs([corp_jobs]) == {1: 2, 2: 1}
