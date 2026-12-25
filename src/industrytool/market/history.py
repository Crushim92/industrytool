"""Market history from ESI: how many units of an item really sell per day.

Endpoint (live OpenAPI spec, compatibility date 2025-09-30, checked 2026-12-22):
``/markets/{region_id}/history/?type_id=N`` returns one entry per day the item
traded: ``date``, ``volume``, ``order_count``, ``average``, ``highest``,
``lowest`` (all required). Days without trades are left out. The route has
no token-bucket group in the spec, so the legacy limit applies: 100 requests
per minute per IP (see ESI.md), enforced here by ``RateLimiter``.

This module holds the pure parts (summary, rate limit) and the fetch loop; the
database side is ``MarketStore``.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from industrytool.esi import EsiClient
from industrytool.esi.client import EsiError

# Averages over the last LONG_DAYS days, and a shorter RECENT_DAYS for the trend.
LONG_DAYS = 30
RECENT_DAYS = 7
# EVE adds a finished day to the history at about 11:05 UTC on the next one (the routes'
# Last-Modified times are 11:03 to 11:06, seen 2026-12-23); a little later to be safe.
PUBLISHED = timedelta(hours=11, minutes=10)


@dataclass(frozen=True)
class HistoryStats:
    """Daily sales of one item in one region, over complete days up to yesterday."""

    type_id: int
    units_per_day: Decimal  # average over LONG_DAYS, counting days with no trades as 0
    recent_units_per_day: Decimal  # the same over RECENT_DAYS
    average_price: Decimal | None  # volume-weighted over LONG_DAYS; None if nothing traded
    days_traded: int  # of the last LONG_DAYS

    @property
    def trend(self) -> Decimal | None:
        """Recent sales relative to the long average: 1.2 = 20% busier lately."""
        if not self.units_per_day:
            return None
        return self.recent_units_per_day / self.units_per_day


def published_before(now: datetime) -> date:
    """The day (UTC) before which every day is in EVE's history at ``now``: today, or
    yesterday until today's update."""
    return (now - PUBLISHED).date()


def summarize(type_id: int, entries: Iterable[Mapping[str, Any]], today: date) -> HistoryStats:
    """Average daily sales from ESI history entries, as of ``today`` (UTC).

    Only complete days count: the window is the LONG_DAYS days before today. Before
    EVE's daily update yesterday is missing too: pass ``published_before``.
    Days missing from the history had no trades and count as zero, so an item
    that sold 300 units on one day of the month sells 10 a day, not 300.
    """
    long_start = today - timedelta(days=LONG_DAYS)
    recent_start = today - timedelta(days=RECENT_DAYS)
    units = recent_units = days = 0
    turnover = Decimal(0)
    for entry in entries:
        day = date.fromisoformat(str(entry["date"]))
        if not long_start <= day < today:
            continue
        volume = int(entry["volume"])
        units += volume
        days += 1 if volume else 0
        turnover += Decimal(repr(entry["average"])) * volume
        if day >= recent_start:
            recent_units += volume
    return HistoryStats(
        type_id=type_id,
        units_per_day=Decimal(units) / LONG_DAYS,
        recent_units_per_day=Decimal(recent_units) / RECENT_DAYS,
        average_price=turnover / units if units else None,
        days_traded=days,
    )


def days_to_sell(units: int, units_per_day: Decimal | None, share: Decimal) -> Decimal | None:
    """Days to sell ``units`` on sell orders if we take ``share`` of the daily sales.

    None when there is no history yet; also None when nothing sells (never).
    """
    if not units_per_day or share <= 0:
        return None
    return Decimal(units) / (units_per_day * share)


class RateLimiter:
    """At most ``per_minute`` calls in any 60 seconds; ``wait`` sleeps until one is allowed."""

    def __init__(
        self,
        per_minute: int,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if per_minute < 1:
            raise ValueError("per_minute must be at least 1")
        self._limit = per_minute
        self._clock = clock
        self._sleep = sleep
        self._calls: deque[float] = deque()

    def wait(self) -> None:
        now = self._clock()
        while self._calls and now - self._calls[0] >= 60:
            self._calls.popleft()
        if len(self._calls) >= self._limit:
            self._sleep(60 - (now - self._calls[0]))
            self._calls.popleft()
            now = self._clock()
        self._calls.append(now)


class HistorySink(Protocol):
    """Where fetched history goes (``MarketStore`` in the app)."""

    def save_history(self, region_id: int, stats: HistoryStats, fetched_at: float) -> None: ...


@dataclass(frozen=True)
class HistoryReport:
    fetched: int  # asked ESI (or its cache) and saved
    failed: tuple[int, ...]  # ESI refused these types (e.g. not on the market)


def fetch_history(
    esi: EsiClient,
    sink: HistorySink,
    region_id: int,
    type_ids: Sequence[int],
    limiter: RateLimiter,
    *,
    today: Callable[[], date],
    clock: Callable[[], float] = time.time,
    progress: Callable[[int, int], None] = lambda done, total: None,
) -> HistoryReport:
    """Fetch and save history for ``type_ids``, in order, within the rate limit.

    A type ESI refuses (4xx) is saved as no sales, so it isn't asked for again
    until its entry is stale; other errors (circuit breaker, 5xx after
    retries) stop the run and propagate.
    """
    failed: list[int] = []
    for n, type_id in enumerate(type_ids, 1):
        limiter.wait()
        try:
            entries = esi.get(f"/markets/{region_id}/history/", {"type_id": type_id}).data
        except EsiError as exc:
            if not 400 <= exc.status_code < 500:
                raise
            failed.append(type_id)
            entries = []
        sink.save_history(region_id, summarize(type_id, entries, today()), clock())
        progress(n, len(type_ids))
    return HistoryReport(len(type_ids) - len(failed), tuple(failed))
