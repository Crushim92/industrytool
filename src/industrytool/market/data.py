"""Fetch market and industry data from ESI and keep a summary in SQLite.

Endpoints (live OpenAPI spec, compatibility date 2025-09-30, checked 2026-12-16):
- ``/markets/prices/``: adjusted and average price per type; cached 1 h.
- ``/industry/systems/``: cost index per system and activity; cached 1 h;
  rate-limit group "industry", 150 tokens / 15 min.
- ``/markets/{region_id}/orders/``: all orders, ``X-Pages`` paginated; cached
  5 min; rate-limit group "market-order", 12000 tokens / 15 min.

The ESI client enforces caching (never asks before ``Expires``), so calling
``refresh`` often is safe: anything not yet expired is served from cache.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from industrytool.catalog.catalog import Prices
from industrytool.catalog.settings import MarketSettingsModel, PriceSide
from industrytool.engine.depth import Level
from industrytool.engine.types import Activity
from industrytool.esi import EsiClient
from industrytool.market.history import HistoryStats
from industrytool.store import migrate
from industrytool.store.schema import APP_MIGRATIONS

log = logging.getLogger(__name__)

# ESI activity names -> ours. Unknown names are logged and skipped.
_ESI_ACTIVITIES = {
    "manufacturing": Activity.MANUFACTURING,
    "reaction": Activity.REACTION,
    "invention": Activity.INVENTION,
    "copying": Activity.COPYING,
    "researching_material_efficiency": Activity.RESEARCH_MATERIAL,
    "researching_time_efficiency": Activity.RESEARCH_TIME,
}

REGION_WIDE = 0  # location_id used for a whole-region summary
# Cheapest sell price levels kept per item and location, for walking the book
# when buying (engine/depth.py). Past these, a purchase is priced at the last one.
SELL_LEVELS_KEPT = 100


def _dec(value: Any) -> Decimal:
    return Decimal(repr(value)) if isinstance(value, float) else Decimal(value)


@dataclass(frozen=True)
class RefreshReport:
    adjusted_prices: int
    cost_index_systems: int
    order_types: int
    unknown_activities: tuple[str, ...]


class MarketStore:
    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], float] = time.time) -> None:
        self._db = conn
        self._clock = clock
        migrate(conn, APP_MIGRATIONS)

    # -- refresh from ESI -----------------------------------------------------

    def refresh(self, esi: EsiClient, market: MarketSettingsModel) -> RefreshReport:
        prices = esi.get("/markets/prices/").data
        self._replace(
            "adjusted_prices",
            "DELETE FROM adjusted_prices",
            "INSERT INTO adjusted_prices VALUES (?, ?, ?)",
            [
                (
                    p["type_id"],
                    str(_dec(p["adjusted_price"])) if "adjusted_price" in p else None,
                    str(_dec(p["average_price"])) if "average_price" in p else None,
                )
                for p in prices
            ],
        )

        systems = esi.get("/industry/systems/").data
        unknown: set[str] = set()
        rows = []
        for system in systems:
            for entry in system.get("cost_indices", []):
                activity = _ESI_ACTIVITIES.get(entry["activity"])
                if activity is None:
                    unknown.add(entry["activity"])
                    continue
                rows.append(
                    (system["solar_system_id"], activity.value, str(_dec(entry["cost_index"])))
                )
        if unknown:
            log.warning("ESI reported unknown industry activities: %s", sorted(unknown))
        self._replace(
            "cost_indices",
            "DELETE FROM cost_indices",
            "INSERT INTO cost_indices VALUES (?, ?, ?)",
            rows,
        )

        orders = esi.get_all_pages(f"/markets/{market.region_id}/orders/", {"order_type": "all"})
        books = summarize_orders(orders, market.station_id)
        region = market.region_id
        self._replace(
            f"orders:{region}",
            f"DELETE FROM order_books WHERE region_id = {int(region)}",
            "INSERT INTO order_books VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    region,
                    location,
                    type_id,
                    str(b.best_sell) if b.best_sell is not None else None,
                    str(b.best_buy) if b.best_buy is not None else None,
                    b.sell_volume,
                    b.buy_volume,
                )
                for (location, type_id), b in books.items()
            ],
        )
        levels = sell_levels(orders, market.station_id)
        self._replace(
            f"sell_levels:{region}",
            f"DELETE FROM sell_levels WHERE region_id = {int(region)}",
            "INSERT INTO sell_levels VALUES (?, ?, ?, ?, ?, ?)",
            [
                (region, location, type_id, str(price), volume, rank)
                for (location, type_id), book in levels.items()
                for rank, (price, volume) in enumerate(book)
            ],
        )
        return RefreshReport(len(prices), len(systems), len(books), tuple(sorted(unknown)))

    def _replace(self, dataset: str, delete: str, insert: str, rows: list[tuple[Any, ...]]) -> None:
        self._db.execute("BEGIN")
        try:
            self._db.execute(delete)
            self._db.executemany(insert, rows)
            self._db.execute(
                "INSERT OR REPLACE INTO fetch_log VALUES (?, ?, ?)",
                (dataset, self._clock(), len(rows)),
            )
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    # -- read -------------------------------------------------------------------

    def fetched_at(self) -> dict[str, float]:
        return dict(self._db.execute("SELECT dataset, fetched_at FROM fetch_log").fetchall())

    def cheapest_sells(self, market: MarketSettingsModel) -> dict[int, Decimal]:
        """The market's cheapest sell price per type, from the last price refresh."""
        location = market.station_id if market.station_id is not None else REGION_WIDE
        rows = self._db.execute(
            "SELECT type_id, best_sell FROM order_books "
            "WHERE region_id = ? AND location_id = ? AND best_sell IS NOT NULL",
            (market.region_id, location),
        )
        return {type_id: Decimal(price) for type_id, price in rows}

    def prices(self, market: MarketSettingsModel) -> Prices:
        adjusted: dict[int, Decimal] = {}
        average: dict[int, Decimal] = {}
        for t, a, avg in self._db.execute("SELECT * FROM adjusted_prices"):
            if a is not None:
                adjusted[t] = Decimal(a)
            if avg is not None:
                average[t] = Decimal(avg)
        indices: dict[int, dict[Activity, Decimal]] = defaultdict(dict)
        for system, activity, index in self._db.execute("SELECT * FROM cost_indices"):
            indices[system][Activity(activity)] = Decimal(index)
        location = market.station_id if market.station_id is not None else REGION_WIDE
        sell: dict[int, Decimal] = {}
        buy: dict[int, Decimal] = {}
        sell_volume: dict[int, int] = {}
        for type_id, best_sell, best_buy, volume in self._db.execute(
            "SELECT type_id, best_sell, best_buy, sell_volume FROM order_books "
            "WHERE region_id = ? AND location_id = ?",
            (market.region_id, location),
        ):
            sell_volume[type_id] = volume
            sides = {PriceSide.SELL: best_sell, PriceSide.BUY: best_buy}
            if sides[market.input_price] is not None:
                buy[type_id] = Decimal(sides[market.input_price])
            if sides[market.output_price] is not None:
                sell[type_id] = Decimal(sides[market.output_price])
        fetched = self.fetched_at()
        as_of = min(fetched.values()) if fetched else None
        units_per_day = {
            s.type_id: s.units_per_day for s in self.history(market.region_id).values()
        }
        return Prices(
            buy=buy,
            sell=sell,
            adjusted=adjusted,
            average=average,
            cost_indices=indices,
            as_of=as_of,
            sell_volume=sell_volume,
            units_per_day=units_per_day,
        )

    def sell_levels(
        self, market: MarketSettingsModel, type_ids: Iterable[int]
    ) -> dict[int, tuple[Level, ...]]:
        """Sell price levels, cheapest first, at the market's location, for these items."""
        location = market.station_id if market.station_id is not None else REGION_WIDE
        result: dict[int, list[Level]] = defaultdict(list)
        for type_id in set(type_ids):
            for price, volume in self._db.execute(
                "SELECT price, volume FROM sell_levels "
                "WHERE region_id = ? AND location_id = ? AND type_id = ? ORDER BY rank",
                (market.region_id, location, type_id),
            ):
                result[type_id].append((Decimal(price), volume))
        return {t: tuple(levels) for t, levels in result.items()}

    # -- market history (fetch times kept per item, not in fetch_log: see history.py) --

    def save_history(self, region_id: int, stats: HistoryStats, fetched_at: float) -> None:
        self._db.execute(  # one statement: autocommitted (connections use autocommit)
            "INSERT OR REPLACE INTO market_history VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                region_id,
                stats.type_id,
                str(stats.units_per_day),
                str(stats.recent_units_per_day),
                None if stats.average_price is None else str(stats.average_price),
                stats.days_traded,
                fetched_at,
            ),
        )

    def history(self, region_id: int) -> dict[int, HistoryStats]:
        rows = self._db.execute(
            "SELECT type_id, units_per_day, recent_units_per_day, average_price, days_traded "
            "FROM market_history WHERE region_id = ?",
            (region_id,),
        )
        return {
            t: HistoryStats(t, Decimal(u), Decimal(r), None if a is None else Decimal(a), d)
            for t, u, r, a, d in rows
        }

    def history_fetched_at(self, region_id: int) -> dict[int, float]:
        rows = self._db.execute(
            "SELECT type_id, fetched_at FROM market_history WHERE region_id = ?", (region_id,)
        )
        return dict(rows.fetchall())


@dataclass
class Book:
    best_sell: Decimal | None = None
    best_buy: Decimal | None = None
    sell_volume: int = 0
    buy_volume: int = 0

    def add(self, order: Mapping[str, Any]) -> None:
        price = _dec(order["price"])
        volume = int(order["volume_remain"])
        if order["is_buy_order"]:
            self.buy_volume += volume
            if self.best_buy is None or price > self.best_buy:
                self.best_buy = price
        else:
            self.sell_volume += volume
            if self.best_sell is None or price < self.best_sell:
                self.best_sell = price


def summarize_orders(
    orders: Sequence[Mapping[str, Any]], station_id: int | None
) -> dict[tuple[int, int], Book]:
    """Best price and depth per type, region-wide and at the chosen station.

    Buy orders with a range can be filled from other stations; we count a buy
    order at the station only if it is placed there, which is conservative.
    """
    books: dict[tuple[int, int], Book] = defaultdict(Book)
    for order in orders:
        type_id = int(order["type_id"])
        books[(REGION_WIDE, type_id)].add(order)
        if station_id is not None and int(order["location_id"]) == station_id:
            books[(station_id, type_id)].add(order)
    return dict(books)


def sell_levels(
    orders: Sequence[Mapping[str, Any]], station_id: int | None
) -> dict[tuple[int, int], list[Level]]:
    """Sell orders summed by price, cheapest first, region-wide and at the station.

    At most SELL_LEVELS_KEPT levels per item and location are kept.
    """
    volume: dict[tuple[int, int], dict[Decimal, int]] = defaultdict(lambda: defaultdict(int))
    for order in orders:
        if order["is_buy_order"]:
            continue
        type_id = int(order["type_id"])
        price = _dec(order["price"])
        units = int(order["volume_remain"])
        volume[(REGION_WIDE, type_id)][price] += units
        if station_id is not None and int(order["location_id"]) == station_id:
            volume[(station_id, type_id)][price] += units
    return {key: sorted(by_price.items())[:SELL_LEVELS_KEPT] for key, by_price in volume.items()}
