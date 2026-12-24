"""Market signals for an item: can a steady seller keep selling into it?

Built from what a price refresh and a history fetch already store: the item's
daily sales and trend (``HistoryStats``), the hub's cheapest sell price levels,
and today's best sell price. The Weekly page screens candidates with them, and
they say why a standing item may need rotating out.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from industrytool.engine.depth import Level
from industrytool.market.history import HistoryStats

NEAR_BEST = Decimal("1.02")  # sell levels within 2% of the cheapest are direct competition


@dataclass(frozen=True)
class MarketSignals:
    units_per_day: Decimal  # sold in the region, 30-day average
    trend: Decimal | None  # last 7 days' sales / the 30-day average
    days_traded: int  # of the last 30
    premium: Decimal | None  # today's cheapest sell / the 30-day average traded price
    days_listed: Decimal | None  # units on the cheapest stored sell levels / units sold a day
    near_best: int  # sell price levels within 2% of the cheapest


def market_signals(
    type_ids: Iterable[int],
    history: Mapping[int, HistoryStats],
    levels: Mapping[int, Sequence[Level]],
    sell_prices: Mapping[int, Decimal],
) -> dict[int, MarketSignals]:
    """Signals for each of ``type_ids`` that has market history with sales."""
    out: dict[int, MarketSignals] = {}
    for type_id in type_ids:
        h = history.get(type_id)
        if h is None or not h.units_per_day:
            continue
        book = levels.get(type_id, ())
        sell = sell_prices.get(type_id)
        best = book[0][0] if book else None
        out[type_id] = MarketSignals(
            units_per_day=h.units_per_day,
            trend=h.trend,
            days_traded=h.days_traded,
            premium=sell / h.average_price if sell and h.average_price else None,
            days_listed=(
                Decimal(sum(volume for _, volume in book)) / h.units_per_day if book else None
            ),
            near_best=(
                sum(1 for price, _ in book if price <= best * NEAR_BEST) if best is not None else 0
            ),
        )
    return out
