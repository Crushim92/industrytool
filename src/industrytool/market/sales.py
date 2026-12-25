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
from decimal import ROUND_CEILING, Decimal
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

    def surplus(self, units_per_week: Decimal, normal_weeks: Decimal) -> int:
        """Listed and hangar units beyond ``normal_weeks`` of output: what the next
        cycle can build less by."""
        normal = (units_per_week * normal_weeks).to_integral_value(ROUND_CEILING)
        return max(0, self.listed + self.in_hangars - int(normal))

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
    listed: Counter[int] = Counter()
    count: Counter[int] = Counter()
    undercut: Counter[int] = Counter()
    beaten = {o.order_id for o in undercut_orders(
        sell_orders(character_orders, corporation_orders, character_ids), hub, cheapest
    )}  # fmt: skip
    for o in sell_orders(character_orders, corporation_orders, character_ids):
        listed[o.type_id] += o.volume_remain
        count[o.type_id] += 1
        if o.order_id in beaten:
            undercut[o.type_id] += 1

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


@dataclass(frozen=True)
class SellOrder:
    order_id: int
    type_id: int
    price: Decimal
    volume_remain: int
    location_id: int
    issued: datetime


def sell_orders(
    character_orders: Iterable[Iterable[dict[str, Any]]],
    corporation_orders: Iterable[Iterable[dict[str, Any]]],
    character_ids: Collection[int],
) -> list[SellOrder]:
    """Your open sell orders, each once: corporation ones only if you issued them."""
    raw: dict[int, dict[str, Any]] = {}
    for listing in character_orders:
        for o in listing:
            raw[int(o["order_id"])] = o
    for listing in corporation_orders:
        for o in listing:
            if o.get("issued_by") in character_ids:
                raw[int(o["order_id"])] = o
    return [
        SellOrder(
            order_id,
            int(o["type_id"]),
            Decimal(str(o["price"])),
            int(o["volume_remain"]),
            int(o.get("location_id", 0)),
            _when(o["issued"]) if "issued" in o else datetime.min,
        )
        for order_id, o in raw.items()
        if not o.get("is_buy_order")
    ]


def undercut_orders(
    orders: Iterable[SellOrder], hub: int | None, cheapest: Mapping[int, Decimal]
) -> list[SellOrder]:
    """Your orders at the hub priced above its cheapest sell, the most ISK listed first."""
    beaten = [
        o
        for o in orders
        if hub is not None
        and o.location_id == hub
        and o.type_id in cheapest
        and cheapest[o.type_id] < o.price
    ]
    return sorted(beaten, key=lambda o: -(o.price * o.volume_remain))


def _when(raw: str) -> datetime:
    """ESI's timestamps, e.g. 2026-12-24T12:00:00Z."""
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))
