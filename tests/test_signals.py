"""Market signals from history, sell levels and today's price (market.signals)."""

from __future__ import annotations

from decimal import Decimal as D

from industrytool.market.history import HistoryStats
from industrytool.market.signals import market_signals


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
