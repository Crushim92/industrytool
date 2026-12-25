"""Your own sales per item, from orders, wallet transactions and hangars."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal as D
from typing import Any

from industrytool.market.sales import OwnSales, own_sales

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
HUB, OTHER = 60003760, 60008494
ME, ALT, STRANGER = 1, 2, 99


def order(oid: int, type_id: int, remain: int, price: float, **extra: Any) -> dict[str, Any]:
    return {"order_id": oid, "type_id": type_id, "volume_remain": remain, "price": price,
            "location_id": HUB, **extra}  # fmt: skip


def sale(tid: int, type_id: int, qty: int, price: float, date: str, **extra: Any) -> dict[str, Any]:
    return {"transaction_id": tid, "type_id": type_id, "quantity": qty, "unit_price": price,
            "date": date, "is_buy": False, **extra}  # fmt: skip


def test_own_sales() -> None:
    sales = own_sales(
        character_orders=[
            [
                order(1, 10, 5, 100.0),
                order(2, 10, 3, 90.0),
                order(3, 10, 50, 1.0, is_buy_order=True),
            ],
            [order(4, 20, 7, 500.0, location_id=OTHER)],
        ],
        corporation_orders=[
            [
                order(1, 10, 5, 100.0, issued_by=ME),  # also on ME's own list: once
                order(5, 20, 2, 470.0, issued_by=ALT),
                order(6, 20, 9, 400.0, issued_by=STRANGER),  # another member's
            ]
        ],
        character_ids={ME, ALT},
        character_transactions=[
            [
                sale(1, 10, 4, 95.0, "2026-12-23T10:00:00Z"),
                sale(2, 10, 1, 85.0, "2026-12-20T10:00:00Z"),
                sale(3, 10, 100, 1.0, "2026-12-01T10:00:00Z"),  # too old
                sale(4, 10, 9, 1.0, "2026-12-23T10:00:00Z", is_buy=True),  # a purchase
            ]
        ],
        corporation_transactions=[
            [
                sale(10, 20, 2, 480.0, "2026-12-22T00:00:00Z"),
                sale(11, 30, 8, 9.0, "2026-12-22T00:00:00Z"),
            ]
        ],
        corporation_items={20},  # 30 isn't in the plan: corporation sales of it don't count
        hangars={HUB: Counter({10: 6}), OTHER: Counter({10: 4, 40: 1})},
        hub=HUB,
        cheapest={10: D(95), 20: D(460)},
        now=NOW,
    )
    ten, twenty = sales[10], sales[20]
    assert (ten.listed, ten.orders, ten.undercut) == (8, 2, 1)  # 100 is above 95; 90 isn't
    assert (ten.sold, ten.sold_value, ten.in_hangars) == (5, D(465), 10)
    assert ten.average_price == D(93)
    assert ten.weeks_unsold(D(9)) == D(2)  # 8 listed + 10 held, 9 a week
    # 500 at another station is never undercut at the hub; 470 at the hub is.
    assert (twenty.listed, twenty.orders, twenty.undercut, twenty.sold) == (9, 2, 1, 2)
    assert 30 not in sales and sales[40] == OwnSales(in_hangars=1)
    assert OwnSales().average_price is None and OwnSales().weeks_unsold(D(0)) is None


def test_surplus_is_unsold_stock_beyond_the_normal_weeks() -> None:

    mine = OwnSales(listed=30, in_hangars=15)
    # 20 a week, 1 week of it normal: 25 beyond.
    assert mine.surplus(D(20), D(1)) == 25
    assert mine.surplus(D(20), D(2)) == 5
    assert mine.surplus(D(20), D(3)) == 0
    assert mine.surplus(D("2.5"), D(1)) == 42  # a part unit of normal counts as a whole one
    assert OwnSales().surplus(D(20), D(0)) == 0
