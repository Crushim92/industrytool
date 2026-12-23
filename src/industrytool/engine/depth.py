"""What buying a large quantity really costs: walking up the sell orders.

Costing uses one unit price per item (the cheapest sell order), which is right
for small amounts. A weekly plan buys far more than the cheapest order holds,
so each purchase is priced again here by taking the cheapest orders first.
Units beyond what the known price levels hold are priced at the last level and
reported as short.

Build-or-buy decisions are still made at the unit price; this only corrects
the cost of what the plan buys.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

# One price level of the order book: price, and units on sale at that price.
Level = tuple[Decimal, int]


@dataclass(frozen=True)
class Walk:
    """One item bought by walking the book."""

    type_id: int
    quantity: int
    planned_cost: Decimal  # quantity x the unit price the plan used
    cost: Decimal  # walking the book, any shortfall at the last level's price
    short: int  # units more than the known levels hold

    @property
    def extra(self) -> Decimal:
        """What the depth adds to the planned cost."""
        return self.cost - self.planned_cost

    @property
    def average_price(self) -> Decimal:
        return self.cost / self.quantity


def walk_book(levels: Sequence[Level], quantity: int) -> tuple[Decimal, int]:
    """Cost of ``quantity`` units from the cheapest ``levels`` up, and units short.

    ``levels`` must be cheapest first and not empty.
    """
    cost = Decimal(0)
    left = quantity
    for price, volume in levels:
        take = min(left, volume)
        cost += price * take
        left -= take
        if not left:
            return cost, 0
    return cost + levels[-1][0] * left, left


def walk_purchases(
    quantities: Mapping[int, int],
    unit_prices: Mapping[int, Decimal],
    levels: Mapping[int, Sequence[Level]],
) -> tuple[Walk, ...]:
    """Each purchase that has both a unit price and price levels, walked.

    The caller leaves out items whose price doesn't come from sell orders
    (custom prices, or inputs bought through buy orders).
    """
    walks = []
    for type_id, quantity in sorted(quantities.items()):
        price = unit_prices.get(type_id)
        book = levels.get(type_id)
        if price is None or not book or quantity <= 0:
            continue
        cost, short = walk_book(book, quantity)
        walks.append(Walk(type_id, quantity, price * quantity, cost, short))
    return tuple(walks)
