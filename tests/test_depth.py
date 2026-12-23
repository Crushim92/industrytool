"""Walking the sell orders for large purchases (engine.depth)."""

from __future__ import annotations

from decimal import Decimal as D

from industrytool.engine.depth import walk_book, walk_purchases

BOOK = ((D(10), 100), (D(11), 50), (D(15), 10))


def test_within_the_cheapest_level() -> None:
    assert walk_book(BOOK, 40) == (D(400), 0)


def test_across_levels() -> None:
    assert walk_book(BOOK, 120) == (D(100 * 10 + 20 * 11), 0)


def test_short_units_priced_at_the_last_level() -> None:
    cost, short = walk_book(BOOK, 200)
    assert short == 40
    assert cost == 100 * 10 + 50 * 11 + 10 * 15 + 40 * 15


def test_walk_purchases_skips_items_without_price_or_book() -> None:
    walks = walk_purchases(
        {1: 120, 2: 5, 3: 5},
        {1: D(10), 3: D(7)},  # 2 has no unit price
        {1: BOOK, 2: BOOK},  # 3 has no sell orders
    )
    assert len(walks) == 1
    w = walks[0]
    assert (w.type_id, w.quantity, w.short) == (1, 120, 0)
    assert w.planned_cost == 1200
    assert w.extra == 20  # 20 units at 11 instead of 10
    assert w.average_price == D(1220) / 120
