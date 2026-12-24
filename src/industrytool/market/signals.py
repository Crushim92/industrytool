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
from enum import StrEnum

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


# -- health of an item already being sold ---------------------------------------------


class Status(StrEnum):
    OK = "ok"
    WATCH = "watch"
    ROTATE = "rotate out"


@dataclass(frozen=True)
class Health:
    status: Status
    reasons: tuple[str, ...]  # why it isn't OK, worst first


# Limits for an item already in the plan: (watch past this, rotate out past this).
# Looser than the Weekly page's screen for new items, so an item doesn't flip in and
# out from one week to the next.
PRICE_BELOW = (Decimal("0.9"), Decimal("0.8"))  # today's price / 30-day average
SALES_BELOW = (Decimal("0.7"), Decimal("0.5"))  # last 7 days' sales / 30-day average
LISTED_OVER = (Decimal(12), Decimal(20))  # days of sales already on sell orders
TRADED_UNDER = (20, 10)  # days traded of the last 30
CROWDED_OVER = 15  # sell price levels within 2% of the cheapest: watch only
# Your own unsold units (listed and in hangars), in weeks of the plan's output.
UNSOLD_WEEKS_OVER = (Decimal(2), Decimal(4))


def health(
    signals: MarketSignals | None,
    profit_per_unit: Decimal | None = None,
    weeks_unsold: Decimal | None = None,
) -> Health:
    """Whether to keep selling an item: OK, watch it, or rotate it out, and why.

    ``profit_per_unit`` is its profit at its weekly size, when known.
    ``weeks_unsold`` is your own unsold stock in weeks of output, when characters
    are logged in (see market.sales).
    """
    rotate: list[str] = []
    watch: list[str] = []
    if profit_per_unit is not None and profit_per_unit <= 0:
        rotate.append("loses money at its weekly size")
    if weeks_unsold is not None and weeks_unsold > UNSOLD_WEEKS_OVER[0]:
        reason = f"{weeks_unsold:.1f} weeks of your output unsold"
        (rotate if weeks_unsold > UNSOLD_WEEKS_OVER[1] else watch).append(reason)
    if signals is None:
        watch.append("no market history")
    else:
        checks: list[tuple[bool, bool, str]] = []
        if signals.premium is not None:
            below = 1 - signals.premium
            checks.append(
                (
                    signals.premium < PRICE_BELOW[0],
                    signals.premium < PRICE_BELOW[1],
                    f"price {below:.0%} below its 30-day average",
                )
            )
        if signals.trend is not None:
            checks.append(
                (
                    signals.trend < SALES_BELOW[0],
                    signals.trend < SALES_BELOW[1],
                    f"sales at {signals.trend:.0%} of their 30-day average",
                )
            )
        if signals.days_listed is not None:
            checks.append(
                (
                    signals.days_listed > LISTED_OVER[0],
                    signals.days_listed > LISTED_OVER[1],
                    f"{signals.days_listed:.0f} days of sales already listed",
                )
            )
        checks.append(
            (
                signals.days_traded < TRADED_UNDER[0],
                signals.days_traded < TRADED_UNDER[1],
                f"traded on {signals.days_traded} of the last 30 days",
            )
        )
        checks.append(
            (
                signals.near_best > CROWDED_OVER,
                False,
                f"{signals.near_best} sell prices within 2% of the cheapest",
            )
        )
        for warn, bad, reason in checks:
            if bad:
                rotate.append(reason)
            elif warn:
                watch.append(reason)
    if rotate:
        return Health(Status.ROTATE, (*rotate, *watch))
    if watch:
        return Health(Status.WATCH, tuple(watch))
    return Health(Status.OK, ())
