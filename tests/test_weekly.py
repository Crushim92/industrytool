"""Weekly plan: item table rows as allocator candidates (web.weekly)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal as D

from industrytool.catalog.planning import BEST
from industrytool.catalog.settings import Settings
from industrytool.engine.allocate import Allocation
from industrytool.engine.schedule import SlotKind
from industrytool.market.signals import MarketSignals
from industrytool.web.state import Row, Sized
from industrytool.web.weekly import (
    candidates,
    limits,
    project_items,
    rescaled,
    screen,
    with_sizes,
)


def row(type_id: int, **extra: object) -> Row:
    base = Row(
        type_id, f"Item {type_id}", "g", "c", "II", "standard", "manufacturing", True,
        runs=10, quantity=10, seconds=None, cost=D(1000), revenue=None, fees=None,
        shipping=None, profit=D(200), roi=D("0.2"), isk_per_hour=None, isk_per_m3=None,
        me=None, te=None, on_market=5, decryptor=None, flags=(), units_per_day=D(100),
        manufacturing_days=D(1), reaction_days=D(2), science_days=D("0.5"), lead_days=D(3),
    )  # fmt: skip
    return replace(base, **extra)  # type: ignore[arg-type]


def test_a_row_becomes_a_candidate() -> None:
    settings = Settings()  # 5% market share, 7-day cycle
    result = candidates([row(1)], settings)
    (c,) = result.chosen
    assert c.units_per_step == 10 and c.profit == 200
    assert c.work[SlotKind.REACTION] == 2 * 86400
    assert c.work[SlotKind.SCIENCE] == D("0.5") * 86400
    # 5% of 100 a day over 7 days is 35 units: 3 whole steps of 10.
    assert c.max_steps == 3
    # Out for 3 days of building plus up to a 7-day cycle of selling: 2 batches at once.
    assert c.capital == 2000
    assert result.rows[1].name == "Item 1"


def test_an_invented_item_steps_by_whole_copies() -> None:
    settings = Settings()  # 5% market share, 7-day cycle
    settings.weekly.min_profit_per_job = D(0)
    # The row: 10 units cost 1000 and make 200; one invented copy makes 4.
    invented = row(1, units_per_job=4, decryptor="Accelerant Decryptor")
    (c,) = candidates([invented], settings).chosen
    assert c.units_per_step == 4
    assert c.profit == 80 and c.work[SlotKind.MANUFACTURING] == D("0.4") * 86400
    assert c.capital == 800  # 400 a copy, 2 batches out at once
    # The market takes 35 units: 8.75 copies, rounded to the nearest whole copy.
    assert c.max_steps == 9
    # Halves round up; under half a copy a cycle is none.
    half = replace(invented, units_per_job=7, units_per_day=D(10))  # 3.5 units: half a copy
    assert candidates([half], settings).chosen[0].max_steps == 1
    assert candidates([replace(invented, units_per_day=D(5))], settings).chosen[0].max_steps == 0
    # Not invented: whole row steps, rounded down as before.
    assert candidates([row(2)], settings).chosen[0].max_steps == 3


def test_an_invented_item_keeps_the_decryptor_its_copies_were_sized_for() -> None:
    rows = [
        row(1, units_per_job=4, decryptor="Accelerant Decryptor"),
        row(2, units_per_job=10, decryptor="No decryptor"),
        row(3),  # not invented
    ]
    settings = Settings()
    settings.weekly.min_profit_per_job = D(0)
    found = candidates(rows, settings)
    assert [found.decryptor(t) for t in (1, 2, 3, 99)] == [
        "Accelerant Decryptor",
        "none",
        BEST,
        BEST,
    ]
    items = project_items(Allocation({1: 2, 2: 1, 3: 1}, D(0), {}, D(0)), found)
    assert {i.type_id: (i.units, i.decryptor) for i in items} == {
        1: (8, "Accelerant Decryptor"),
        2: (10, "none"),
        3: (10, BEST),
    }


def test_unsold_stock_comes_off_what_the_market_takes() -> None:
    settings = Settings()
    # The market takes 35 units: 3 steps of 10; with 12 unsold, 23: 2 steps.
    found = candidates([row(1), row(2)], settings, surplus={1: 12, 2: 99})
    assert [c.max_steps for c in found.chosen] == [2, 0]


def test_rows_left_out() -> None:
    settings = Settings(blacklist=[5])
    rows = [
        row(1, profit=D(-1)),  # loses money
        row(2, units_per_day=None),  # no history yet
        row(3, flags=("no sell price",)),
        row(4, obtainable=False),
        row(5),  # blacklisted
        row(6),
    ]
    result = candidates(rows, settings)
    assert [c.type_id for c in result.chosen] == [6]
    assert result.no_history == 1 and result.flagged == 3


def test_build_only_filter() -> None:
    settings = Settings()
    settings.weekly.categories = ["Module", "Ship"]
    settings.weekly.techs = ["II"]
    rows = [
        row(1, category="Module"),
        row(2, category="Ship"),
        row(3, category="Charge"),  # not a chosen category
        row(4, category="Module", tech="I"),  # not a chosen tech level
        row(5, category="Charge", profit=D(-1)),  # losing money: not counted as filtered
    ]
    result = candidates(rows, settings)
    assert [c.type_id for c in result.chosen] == [1, 2]
    assert result.filtered == 2


def test_an_empty_filter_allows_anything() -> None:
    weekly = Settings().weekly
    assert weekly.wants("Charge", "faction")
    weekly.techs = ["II"]
    assert weekly.wants("Charge", "II") and not weekly.wants("Charge", "I")


def test_rigs_are_left_out_unless_wanted() -> None:
    weekly = Settings().weekly
    assert not weekly.wants("Module", "II", "Rig Shield")
    assert not weekly.wants("Structure Module", "II", "Structure Combat Rig L - Max Targets")
    assert weekly.wants("Module", "II", "Rigorous Module")  # "Rig" as a word only
    weekly.skip_rigs = False
    assert weekly.wants("Module", "II", "Rig Shield")


def healthy(**extra: object) -> MarketSignals:
    base = MarketSignals(
        units_per_day=D(100), trend=D(1), days_traded=30, premium=D(1),
        days_listed=D(5), near_best=3,
    )  # fmt: skip
    return replace(base, **extra)  # type: ignore[arg-type]


def test_the_market_screen() -> None:
    weekly = Settings().weekly
    ok = row(1)
    assert screen(ok, healthy(), weekly) is None
    assert screen(ok, None, weekly) is None  # no signals: only the per-job check applies
    assert screen(ok, healthy(premium=D("1.2")), weekly) == "price above its 30-day average"
    assert screen(ok, healthy(days_listed=D(20)), weekly) == "too much already listed"
    assert screen(ok, healthy(days_traded=10), weekly) == "not traded most days"
    assert screen(ok, healthy(trend=D("0.5")), weekly) == "sales falling"
    # Each check turns off at 0.
    weekly.max_price_premium = weekly.max_days_listed = D(0)
    weekly.min_days_traded, weekly.min_trend = 0, D(0)
    bad = healthy(premium=D(9), days_listed=D(99), days_traded=1, trend=D("0.1"))
    assert screen(ok, bad, weekly) is None


def test_profit_per_job_of_an_invented_item() -> None:
    weekly = Settings().weekly
    # 200 profit on 10 units; one copy makes 10: 200 a job.
    small = row(1, units_per_job=10)
    assert small.profit_per_job == 200
    assert screen(small, None, weekly) == "little profit per job"
    weekly.min_profit_per_job = D(200)
    assert screen(small, None, weekly) is None
    assert row(2).profit_per_job is None  # not invented: no minimum


def test_screened_rows_are_counted_by_reason() -> None:
    settings = Settings()
    rows = [row(1), row(2), row(3), row(4, units_per_job=1)]
    market = {1: healthy(), 2: healthy(trend=D("0.3")), 3: healthy(trend=D("0.2"))}
    result = candidates(rows, settings, market)
    assert [c.type_id for c in result.chosen] == [1]
    assert result.screened == {"sales falling": 2, "little profit per job": 1}


def test_limits_from_settings() -> None:
    settings = Settings()
    settings.slots.reaction = 30
    settings.weekly.capital = D(5_000_000_000)
    lim = limits(settings)
    assert lim.slots[SlotKind.REACTION] == 30
    assert lim.cycle == 7 * 86400
    assert lim.capital == 5_000_000_000 and lim.max_item_share == D("0.25")


def test_the_least_profit_a_week_is_per_cycle_in_the_limits() -> None:
    settings = Settings()
    assert settings.weekly.min_profit_per_week == 100_000_000
    settings.slots.cycle_days = D("3.5")
    assert limits(settings).min_profit == 50_000_000  # half a week's


def test_items_too_small_even_at_their_whole_market_are_counted() -> None:
    from industrytool.web.weekly import SMALL, too_small

    settings = Settings()
    settings.weekly.min_profit_per_job = D(0)
    settings.weekly.min_profit_per_week = D(500)
    # 200 a step; item 1's market takes 3 steps (600), item 2's 1 step (200).
    found = candidates([row(1), row(2, units_per_day=D(30))], settings)
    found = too_small(found, limits(settings))
    assert found.screened == {SMALL: 1}
    assert [c.type_id for c in found.chosen] == [1, 2]  # still candidates


def test_rescaled_multiplies_each_items_isk() -> None:
    found = candidates([row(1), row(2, cost=D(3000))], Settings())
    twice = rescaled(found, D(2))
    assert [c.capital for c in twice.chosen] == [2 * c.capital for c in found.chosen]
    assert [c.profit for c in twice.chosen] == [c.profit for c in found.chosen]


def test_weekly_sizes_replace_the_one_unit_costs() -> None:
    settings = Settings()
    rows = [row(1), row(2), row(3, units_per_job=10), row(4)]
    found = candidates(rows, settings)
    sizes = {
        1: Sized(30, profit=D(5), cash=D(80)),  # 50 a step of 10, not 200
        2: Sized(30, profit=D(-1), cash=D(80)),  # loses money at its weekly size
        3: Sized(30, profit=D(1), cash=D(80)),  # 10 a job, under the minimum
    }  # 4 isn't sized yet: kept on the table's numbers
    sized = with_sizes(found, sizes, settings)
    by_id = {c.type_id: c for c in sized.chosen}
    assert set(by_id) == {1, 4}
    assert by_id[1].profit == 50
    # 800 a step, out for 3 days of building plus a cycle: 2 batches at once.
    assert by_id[1].capital == 1600
    assert by_id[4] == next(c for c in found.chosen if c.type_id == 4)
    assert sized.screened == {"loses money at its weekly size": 1, "little profit per job": 1}
    assert with_sizes(found, {}, settings) == found


def test_rotated_out_items_stay_out_until_their_date() -> None:
    settings = Settings()
    settings.weekly.benched = {2: date(2027, 1, 21)}
    rows = [row(1), row(2)]
    during = candidates(rows, settings, today=date(2027, 1, 20))
    assert [c.type_id for c in during.chosen] == [1]
    assert during.screened == {"rotated out": 1}
    after = candidates(rows, settings, today=date(2027, 1, 21))
    assert [c.type_id for c in after.chosen] == [1, 2]


def test_an_invented_items_build_is_one_job_per_copy() -> None:
    settings = Settings()
    settings.weekly.min_profit_per_job = D(0)
    # 10 units take 1000 s to build; one copy makes 4: a 400 s job per step.
    (c,) = candidates([row(1, units_per_job=4, seconds=D(1000))], settings).chosen
    assert c.job == {SlotKind.MANUFACTURING: 400}
    assert candidates([row(2, seconds=D(1000))], settings).chosen[0].job == {}


def test_each_decryptor_is_an_option_and_the_best_for_the_limits_is_picked() -> None:
    from industrytool.web.weekly import pick_variants, with_decryptors

    settings = Settings()
    settings.weekly.min_profit_per_job = D(0)
    settings.weekly.min_profit_per_week = D(0)
    settings.slots.manufacturing_login_days = D(1)
    # 10-run copies, 2-hour builds; or 19-run copies, 4-hour builds, a little less
    # profit per unit. Built at daily logins, the longer copy fills more of each day.
    # The row is 10 units: 2 hours of building either way (4 hours for 19).
    base = dict(manufacturing_days=D(7200) / 86400, reaction_days=D(0), science_days=D(0))
    ten = row(1, units_per_job=10, seconds=D(7200), decryptor="No decryptor", **base)
    nineteen = row(
        1, units_per_job=19, seconds=D(7200), decryptor="Augmentation Decryptor",
        profit=D(180), **base,
    )  # fmt: skip
    found = candidates([replace(ten, variants=(nineteen,))], settings)
    assert [c.units_per_step for c, _ in found.variants[1]] == [19]
    picked = pick_variants(found, limits(settings))
    assert picked.chosen[0].units_per_step == 19
    assert picked.decryptor(1) == "Augmentation Decryptor"
    # A running plan's choice is kept.
    kept = with_decryptors(picked, {1: "none"})
    assert kept.chosen[0].units_per_step == 10 and kept.decryptor(1) == "none"
    # Manufacturing started whenever a slot frees: the most profit per unit wins.
    settings.slots.manufacturing_login_days = D(0)
    assert pick_variants(found, limits(settings)).decryptor(1) == "none"


def test_a_plan_over_a_limit_is_picked_again_under_a_tighter_one() -> None:
    from types import SimpleNamespace

    from industrytool.engine.allocate import Candidate, Limits, allocate, shrink
    from industrytool.web.weekly import MARGIN, tightened

    week = D(7 * 86400)
    m = SlotKind.MANUFACTURING
    # One copy of a ship worth 1000, and many small items at 10 each.
    ship = Candidate(1, 1, D(1000), {m: D(86400)}, D(100), 1)
    small = Candidate(2, 1, D(10), {m: D(3600)}, D(10), 1000)
    lim = Limits({m: 10}, week, D(1000), D(1))
    allocation = allocate([ship, small], lim)
    assert allocation.steps == {1: 1, 2: 90}
    # The real check finds the ISK 4% over the limit.
    settings = Settings()
    settings.weekly.capital = D(1000)
    checked = SimpleNamespace(
        peak_capital=D(1040), steady=SimpleNamespace(load={m: D("0.5")}, keeps_up=True)
    )
    # Cutting every item by the overrun rounds the one-copy ship away.
    assert 1 not in shrink(allocation, [ship, small], D(1000) / 1040 * MARGIN, lim).steps
    # A tighter ISK limit, picked again: the small items give way and the ship stays.
    tight = tightened(lim, allocation, checked, settings)  # type: ignore[arg-type]
    assert tight.capital == D(1000) * D(1000) / 1040 * MARGIN
    assert tight.max_item_share == 1  # the cap per item can't pass the whole
    again = allocate([ship, small], tight)
    assert again.steps[1] == 1 and again.capital <= tight.capital
    # Slots over: only that kind is cut, to the share that fits of what was used.
    over = SimpleNamespace(
        peak_capital=D(500), steady=SimpleNamespace(load={m: D(2)}, keeps_up=True)
    )
    tight = tightened(lim, allocation, over, settings)  # type: ignore[arg-type]
    assert tight.capital == lim.capital
    assert tight.slots[m] == allocation.work[m] / week / 2 * MARGIN


def test_the_isk_factor_is_bisected_between_a_fit_and_an_overrun() -> None:
    from industrytool.web.weekly import _next_factor

    # Nothing known yet: the ratio's factor.
    assert _next_factor(D("0.6"), None, None) == D("0.6")
    assert _next_factor(D("0.6"), D(1), None) == D("0.6")
    # 0.5 ran over and 1 fit: the ratio's 1.3 (or 0.4) lies outside, so take between.
    assert _next_factor(D("1.3"), D(1), D("0.5")) == D("0.5").sqrt()
    assert _next_factor(D("0.4"), D(1), D("0.5")) == D("0.5").sqrt()
    assert _next_factor(D("0.8"), D(1), D("0.5")) == D("0.8")  # already between
    # Fit and overrun within 3%: stop.
    assert _next_factor(D("0.9"), D(1), D("0.98")) is None
