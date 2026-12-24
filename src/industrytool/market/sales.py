"""How your own sales are going, per item, from your characters' and corporations' data.

- Listed: units on your open sell orders. A character's order list includes the
  corporation orders it placed; a corporation's list (needs Accountant or Trader)
  is kept to orders your characters issued.
- Sold: units sold in the last 7 days, from wallet transactions. Corporation
  wallets don't say who sold, so their sales count only for ``corporation_items``
  (the standing plan's items).
- Undercut: your orders at the market hub priced above the hub's cheapest sell.
- In hangars: units sitting in any of your hangars, not yet listed.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

SOLD_DAYS = 7


@dataclass(frozen=True)
class OwnSales:
    listed: int = 0
    orders: int = 0
    undercut: int = 0  # orders at the market hub priced above its cheapest sell
    sold: int = 0  # in the last SOLD_DAYS days
    sold_value: Decimal = Decimal(0)
    in_hangars: int = 0

    @property
    def average_price(self) -> Decimal | None:
        return self.sold_value / self.sold if self.sold else None

    def weeks_unsold(self, units_per_week: Decimal) -> Decimal | None:
        """Listed and hangar units, in weeks of the plan's output."""
        if units_per_week <= 0:
            return None
        return (self.listed + self.in_hangars) / units_per_week


def own_sales(
    *,
    character_orders: Iterable[Iterable[dict[str, Any]]],
    corporation_orders: Iterable[Iterable[dict[str, Any]]],
    character_ids: Collection[int],
    character_transactions: Iterable[Iterable[dict[str, Any]]],
    corporation_transactions: Iterable[Iterable[dict[str, Any]]],
    corporation_items: Collection[int],
    hangars: Mapping[int, Counter[int]],
    hub: int | None,
    cheapest: Mapping[int, Decimal],
    now: datetime,
) -> dict[int, OwnSales]:
    """Type ID -> your sales of it. ``cheapest`` is the hub's cheapest sell per type."""
    orders: dict[int, dict[str, Any]] = {}
    for listing in character_orders:
        for o in listing:
            orders[int(o["order_id"])] = o
    for listing in corporation_orders:
        for o in listing:
            if o.get("issued_by") in character_ids:
                orders[int(o["order_id"])] = o

    listed: Counter[int] = Counter()
    count: Counter[int] = Counter()
    undercut: Counter[int] = Counter()
    for o in orders.values():
        if o.get("is_buy_order"):
            continue
        type_id = int(o["type_id"])
        listed[type_id] += int(o["volume_remain"])
        count[type_id] += 1
        best = cheapest.get(type_id)
        price = Decimal(str(o["price"]))
        if hub is not None and o.get("location_id") == hub and best is not None and best < price:
            undercut[type_id] += 1

    since = now - timedelta(days=SOLD_DAYS)
    sold: Counter[int] = Counter()
    value: dict[int, Decimal] = {}
    seen: set[int] = set()

    def add(transactions: Iterable[Iterable[dict[str, Any]]], only: Collection[int] | None) -> None:
        for listing in transactions:
            for t in listing:
                type_id = int(t["type_id"])
                if t.get("is_buy") or t["transaction_id"] in seen:
                    continue
                if only is not None and type_id not in only:
                    continue
                if _when(t["date"]) < since:
                    continue
                seen.add(t["transaction_id"])
                sold[type_id] += int(t["quantity"])
                price = Decimal(str(t["unit_price"])) * int(t["quantity"])
                value[type_id] = value.get(type_id, Decimal(0)) + price

    add(character_transactions, None)
    add(corporation_transactions, corporation_items)

    held: Counter[int] = Counter()
    for units in hangars.values():
        held.update(units)

    return {
        type_id: OwnSales(
            listed=listed[type_id],
            orders=count[type_id],
            undercut=undercut[type_id],
            sold=sold[type_id],
            sold_value=value.get(type_id, Decimal(0)),
            in_hangars=held[type_id],
        )
        for type_id in set(listed) | set(sold) | set(held)
    }


def _when(raw: str) -> datetime:
    """ESI's timestamps, e.g. 2026-12-24T12:00:00Z."""
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))
