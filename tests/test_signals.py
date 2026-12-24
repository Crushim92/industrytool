"""Market signals from history, sell levels and today's price (market.signals)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal as D

from industrytool.market.history import HistoryStats
from industrytool.market.signals import MarketSignals, Status, health, market_signals


def test_signals_from_history_levels_and_price() -> None:
    history = {
        1: HistoryStats(1, units_per_day=D(100), recent_units_per_day=D(80),
                        average_price=D(50), days_traded=28),
        2: HistoryStats(2, D(0), D(0), None, 0),  # never sold: no signals
    }  # fmt: skip
    levels = {1: ((D(55), 300), (D("56.1"), 200), (D("56.2"), 500))}
    signals = market_signals([1, 2, 3], history, levels, {1: D(55)})
    assert set(signals) == {1}
    s = signals[1]
    assert (s.units_per_day, s.trend, s.days_traded) == (D(100), D("0.8"), 28)
    assert s.premium == D("1.1")  # 55 against a 50 average
    assert s.days_listed == D(10)  # 1,000 units listed, 100 sold a day
    assert s.near_best == 2  # 55 and 56.1 are within 2% of 55; 56.2 is not


def test_signals_without_a_book_or_price() -> None:
    history = {1: HistoryStats(1, D(10), D(10), D(5), 30)}
    s = market_signals([1], history, {}, {})[1]
    assert (s.premium, s.days_listed, s.near_best) == (None, None, 0)


def fine(**extra: object) -> MarketSignals:
    base = MarketSignals(
        units_per_day=D(100), trend=D(1), days_traded=30, premium=D(1),
        days_listed=D(5), near_best=3,
    )  # fmt: skip
    return replace(base, **extra)  # type: ignore[arg-type]


def test_a_healthy_market() -> None:
    assert health(fine()).status == Status.OK
    assert health(fine(), D(10)).reasons == ()


def test_watch_then_rotate_as_a_market_turns() -> None:
    cases: list[tuple[dict[str, object], Status, str]] = [
        ({"premium": D("0.85")}, Status.WATCH, "price 15% below its 30-day average"),
        ({"premium": D("0.75")}, Status.ROTATE, "price 25% below its 30-day average"),
        ({"trend": D("0.6")}, Status.WATCH, "sales at 60% of their 30-day average"),
        ({"trend": D("0.4")}, Status.ROTATE, "sales at 40% of their 30-day average"),
        ({"days_listed": D(15)}, Status.WATCH, "15 days of sales already listed"),
        ({"days_listed": D(25)}, Status.ROTATE, "25 days of sales already listed"),
        ({"days_traded": 15}, Status.WATCH, "traded on 15 of the last 30 days"),
        ({"days_traded": 5}, Status.ROTATE, "traded on 5 of the last 30 days"),
        ({"near_best": 20}, Status.WATCH, "20 sell prices within 2% of the cheapest"),
    ]
    for change, status, reason in cases:
        result = health(fine(**change))
        assert (result.status, result.reasons) == (status, (reason,)), change


def test_rotate_reasons_come_before_watch_reasons() -> None:
    result = health(fine(trend=D("0.6"), premium=D("0.7")))
    assert result.status == Status.ROTATE
    assert result.reasons == (
        "price 30% below its 30-day average",
        "sales at 60% of their 30-day average",
    )


def test_losing_money_or_no_history() -> None:
    assert health(fine(), D(-5)).reasons == ("loses money at its weekly size",)
    assert health(fine(), D(-5)).status == Status.ROTATE
    assert health(None).status == Status.WATCH
    assert health(None).reasons == ("no market history",)


def test_weeks_of_your_own_output_unsold() -> None:
    assert health(fine(), weeks_unsold=D(2)).status == Status.OK
    assert health(fine(), weeks_unsold=D("2.5")).reasons == ("2.5 weeks of your output unsold",)
    assert health(fine(), weeks_unsold=D("2.5")).status == Status.WATCH
    assert health(fine(), weeks_unsold=D(5)).status == Status.ROTATE
