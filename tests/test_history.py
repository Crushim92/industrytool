"""Market history: daily-sales summary, rate limit, fetch loop and storage."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from typing import Any

import httpx
import pytest

from industrytool.catalog.settings import MarketSettingsModel
from industrytool.config import EsiConfig
from industrytool.esi import EsiClient, HttpCache
from industrytool.esi.client import EsiError
from industrytool.market.data import MarketStore
from industrytool.market.history import (
    HistoryStats,
    RateLimiter,
    days_to_sell,
    fetch_history,
    summarize,
)
from industrytool.store import connect
from industrytool.web.state import Row, history_queue

TODAY = date(2026, 12, 22)


def day(iso: str, volume: int, average: float = 10.0) -> dict[str, Any]:
    return {
        "date": iso,
        "volume": volume,
        "average": average,
        "highest": average,
        "lowest": average,
        "order_count": 1,
    }


# -- summary ----------------------------------------------------------------------


def test_days_without_trades_count_as_zero() -> None:
    # 300 units on one day of the 30: 10 a day, not 300.
    stats = summarize(1, [day("2026-12-01", 300)], TODAY)
    assert stats.units_per_day == 10
    assert stats.days_traded == 1
    assert stats.recent_units_per_day == 0  # Dec 1 is outside the last 7 days


def test_window_is_complete_days_before_today() -> None:
    entries = [
        day("2026-11-21", 999),  # 31 days ago: outside the window
        day("2026-11-22", 30),  # 30 days ago: first day in
        day("2026-12-15", 70),  # 7 days ago: in the recent window too
        day("2026-12-22", 999),  # today: not complete yet
    ]
    stats = summarize(1, entries, TODAY)
    assert stats.units_per_day == D(100) / 30
    assert stats.recent_units_per_day == D(70) / 7
    assert stats.days_traded == 2


def test_average_price_is_volume_weighted() -> None:
    stats = summarize(1, [day("2026-12-20", 1, 100.0), day("2026-12-21", 3, 200.0)], TODAY)
    assert stats.average_price == D(175)  # (100 + 600) / 4


def test_no_trades() -> None:
    stats = summarize(1, [], TODAY)
    assert stats.units_per_day == 0 and stats.average_price is None and stats.trend is None


def test_trend_compares_recent_to_long() -> None:
    assert HistoryStats(1, D(10), D(15), None, 30).trend == D("1.5")


# -- rate limit -------------------------------------------------------------------


class FakeTime:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def test_rate_limiter_allows_n_per_minute_then_waits() -> None:
    t = FakeTime()
    limiter = RateLimiter(3, clock=lambda: t.now, sleep=t.sleep)
    for _ in range(3):
        limiter.wait()
        t.now += 1  # three calls at 0, 1 and 2 s
    assert t.slept == []
    limiter.wait()  # the 4th call, at 3 s, waits until the 1st is 60 s old
    assert t.slept == [57.0]
    t.now = 200.0
    limiter.wait()  # long after: no wait
    assert t.slept == [57.0]


def test_rate_limiter_needs_a_positive_limit() -> None:
    with pytest.raises(ValueError):
        RateLimiter(0)


# -- fetch loop and storage ---------------------------------------------------------


def fake_esi(request: httpx.Request) -> httpx.Response:
    expires = {"Expires": "Wed, 01 Jan 2099 00:00:00 GMT"}
    assert request.url.path == "/markets/10000002/history/"
    type_id = int(request.url.params["type_id"])
    if type_id == 404:
        return httpx.Response(404, json={"error": "Type not found!"})
    if type_id == 500:
        return httpx.Response(500, json={"error": "boom"})
    return httpx.Response(200, json=[day("2026-12-21", 30 * type_id)], headers=expires)


def client(**cfg: Any) -> tuple[EsiClient, HttpCache]:
    cache = HttpCache(":memory:")
    config = EsiConfig(contact="test@example.com", max_retries=0, **cfg)
    return EsiClient(config, cache, transport=httpx.MockTransport(fake_esi)), cache


def test_fetch_saves_each_type_and_skips_refused_ones() -> None:
    esi, cache = client()
    store = MarketStore(connect(":memory:"))
    t = FakeTime()
    progress: list[tuple[int, int]] = []
    report = fetch_history(
        esi,
        store,
        10000002,
        [1, 404, 2],
        RateLimiter(80, clock=lambda: t.now, sleep=t.sleep),
        today=lambda: TODAY,
        clock=lambda: 5000.0,
        progress=lambda done, total: progress.append((done, total)),
    )
    assert report.fetched == 2 and report.failed == (404,)
    assert progress == [(1, 3), (2, 3), (3, 3)]
    history = store.history(10000002)
    assert history[1].units_per_day == 1  # 30 units in 30 days
    assert history[2].units_per_day == 2
    assert history[404].units_per_day == 0  # saved, so not asked again today
    assert store.history_fetched_at(10000002) == {1: 5000.0, 2: 5000.0, 404: 5000.0}
    assert store.history(10000043) == {}  # other regions are separate

    prices = store.prices(MarketSettingsModel())
    assert prices.units_per_day == {1: 1, 2: 2, 404: 0}
    assert prices.as_of is None  # history doesn't count as a price refresh
    esi.close()
    cache.close()


def test_fetch_stops_on_server_errors() -> None:
    esi, cache = client()
    store = MarketStore(connect(":memory:"))
    with pytest.raises(EsiError):
        fetch_history(esi, store, 10000002, [1, 500, 2], RateLimiter(80), today=lambda: TODAY)
    assert set(store.history(10000002)) == {1}  # what was fetched before stays
    esi.close()
    cache.close()


# -- which items to fetch -----------------------------------------------------------


def row(type_id: int, profit: int | None, on_market: int | None = 10, per_day: int = 1) -> Row:
    """A row whose ISK/slot-day is ``per_day`` (profit spread over profit/per_day days)."""
    days = None if profit is None else D(profit) / per_day
    return Row(
        type_id, f"Item {type_id}", "g", "c", "I", "standard", "manufacturing", True, 1, 1,
        None, None, None, None, None, None if profit is None else D(profit), None, None,
        None, None, None, on_market, None, (), manufacturing_days=days, reaction_days=D(0),
        science_days=D(0),
    )  # fmt: skip


def test_history_queue_order_and_filters() -> None:
    rows = [
        row(1, 100, per_day=5),
        row(2, 100, per_day=50),  # best ISK/slot-day
        row(3, -5),  # losing money
        row(4, 100, on_market=0),  # nothing on sale at the hub
        row(5, None),  # favorite without a price still comes first
        row(6, 100, per_day=20),  # fetched under 20 hours ago
        row(7, 100, per_day=1),  # fetched over 20 hours ago
    ]
    queue = history_queue(
        rows, {5}, {6: 9000.0, 7: 0.0}, now=80000.0, max_age_seconds=20 * 3600, limit=10
    )
    assert queue == [5, 2, 1, 7]
    assert history_queue(rows, {5}, {}, now=0, max_age_seconds=1, limit=2) == [5, 2]


def test_history_queue_puts_usable_items_first() -> None:
    """Items the weekly plan can't use (blueprint not obtainable, flagged) come last."""
    rows = [
        replace(row(1, 100, per_day=50), obtainable=False),
        replace(row(2, 100, per_day=40), flags=("sell price far above average",)),
        row(3, 100, per_day=5),
    ]
    assert history_queue(rows, set(), {}, now=0, max_age_seconds=1, limit=10) == [3, 1, 2]


def test_history_queue_puts_wanted_items_first() -> None:
    """Items outside the weekly "Build only" filter come after those inside it."""
    rows = [row(1, 100, per_day=50), replace(row(2, 100, per_day=5), tech="II")]
    queue = history_queue(
        rows, set(), {}, now=0, max_age_seconds=1, limit=10,
        wanted=lambda category, tech, group: tech == "II",
    )  # fmt: skip
    assert queue == [2, 1]


# -- days to sell -------------------------------------------------------------------


def test_days_to_sell_at_a_market_share() -> None:
    assert days_to_sell(30, D(100), D("0.15")) == 2  # 15 a day
    assert days_to_sell(30, None, D("0.15")) is None  # no history yet
    assert days_to_sell(30, D(0), D("0.15")) is None  # nothing sells


def test_roi_per_day_counts_days_to_sell_when_known() -> None:
    from dataclasses import replace

    base = replace(row(1, 100), roi=D("0.2"), lead_days=D(2))
    assert base.days_held == 2 and base.roi_per_day == D("0.1")
    selling = replace(base, days_to_sell=D(3))
    assert selling.days_held == 5 and selling.roi_per_day == D("0.04")
