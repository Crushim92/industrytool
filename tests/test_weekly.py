"""Weekly plan: item table rows as allocator candidates (web.weekly)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal as D

from industrytool.catalog.settings import Settings
from industrytool.engine.schedule import SlotKind
from industrytool.web.state import Row
from industrytool.web.weekly import candidates, limits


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


def test_limits_from_settings() -> None:
    settings = Settings()
    settings.slots.reaction = 30
    settings.weekly.capital = D(5_000_000_000)
    lim = limits(settings)
    assert lim.slots[SlotKind.REACTION] == 30
    assert lim.cycle == 7 * 86400
    assert lim.capital == 5_000_000_000 and lim.max_item_share == D("0.25")
