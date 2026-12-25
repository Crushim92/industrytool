"""Real profit and loss: wallet parsing, stored history and weekly totals."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from typing import Any

from industrytool.market.ledger import (
    MAX_WEEKS,
    Forecast,
    JournalEntry,
    Period,
    Transaction,
    category,
    item_results,
    parse_journal,
    parse_transactions,
    periods,
    week_totals,
)
from industrytool.store.db import connect
from industrytool.store.wallet_store import WalletStore

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
ME, ALT = 1, 2


def trade(tid: int, type_id: int, qty: int, price: float, date: str, buy: bool = False) -> Any:
    return {"transaction_id": tid, "date": date, "type_id": type_id, "quantity": qty,
            "unit_price": price, "is_buy": buy, "location_id": 60003760}  # fmt: skip


def entry(eid: int, ref_type: str, amount: float, date: str) -> Any:
    return {"id": eid, "date": date, "ref_type": ref_type, "amount": amount}


def test_parsing_skips_broken_entries() -> None:
    raw = [
        trade(1, 10, 2, 100.5, "2026-12-20T10:00:00Z"),
        {"transaction_id": 2},  # missing fields
        trade(3, 10, 1, 7.0, "not a date"),
    ]
    [t] = parse_transactions(ME, raw)
    assert (t.character_id, t.transaction_id, t.quantity, t.value) == (ME, 1, 2, D("201.0"))
    assert t.date == datetime(2026, 12, 20, 10, tzinfo=UTC) and not t.is_buy
    assert parse_transactions(ME, None) == []

    journal = parse_journal(ME, [
        entry(5, "brokers_fee", -12.25, "2026-12-20T10:00:00Z"),
        {"id": 6, "date": "2026-12-20T10:00:00Z", "ref_type": "player_donation"},  # no amount
    ])  # fmt: skip
    assert [(e.entry_id, e.ref_type, e.amount) for e in journal] == [
        (5, "brokers_fee", D("-12.25"))
    ]


def test_categories() -> None:
    assert category("brokers_fee") == "broker_fees"
    assert category("transaction_tax") == "sales_tax"
    assert category("industry_job_tax") == category("manufacturing") == "job_fees"
    assert category("reprocessing_tax") == "job_fees"
    assert category("contract_reward") == category("contract_collateral") == "contracts"
    assert category("market_transaction") is None  # counted from the transactions
    assert category("market_escrow") is None  # a deposit
    assert category("bounty_prizes") == "other"


def test_weeks_follow_the_week_done_marks() -> None:
    marks = [NOW - timedelta(days=9), NOW - timedelta(days=2)]
    weeks = periods(marks, NOW, earliest=NOW - timedelta(days=20))
    assert weeks[0] == Period(marks[1], NOW)
    assert weeks[1] == Period(marks[0], marks[1])
    # Before the first mark: 7-day weeks back to the oldest entry.
    assert weeks[2] == Period(marks[0] - timedelta(days=7), marks[0])
    assert weeks[3] == Period(marks[0] - timedelta(days=14), marks[0] - timedelta(days=7))
    assert len(weeks) == 4


def test_weeks_without_marks() -> None:
    assert periods([], NOW, None) == [Period(NOW - timedelta(days=7), NOW)]
    weeks = periods([], NOW, NOW - timedelta(days=8))
    assert [w.until for w in weeks] == [NOW, NOW - timedelta(days=7)]
    assert len(periods([], NOW, NOW - timedelta(days=10_000))) == MAX_WEEKS
    # A mark in the future (a clock change) is ignored.
    assert periods([NOW + timedelta(days=1)], NOW, None)[0].until == NOW


def test_week_totals() -> None:
    week = Period(NOW - timedelta(days=7), NOW)
    transactions = parse_transactions(ME, [
        trade(1, 10, 2, 1000.0, "2026-12-20T10:00:00Z"),
        trade(2, 20, 1, 300.0, "2026-12-20T11:00:00Z", buy=True),
        trade(3, 10, 5, 1000.0, "2026-12-01T10:00:00Z"),  # an earlier week
    ])  # fmt: skip
    journal = parse_journal(ME, [
        entry(1, "market_transaction", 2000.0, "2026-12-20T10:00:00Z"),
        entry(2, "market_escrow", -300.0, "2026-12-19T10:00:00Z"),
        entry(3, "brokers_fee", -30.0, "2026-12-19T10:00:00Z"),
        entry(4, "transaction_tax", -72.0, "2026-12-20T10:00:00Z"),
        entry(5, "industry_job_tax", -10.0, "2026-12-21T10:00:00Z"),
        entry(6, "manufacturing", -40.0, "2026-12-21T10:00:00Z"),
        entry(7, "contract_reward", -100.0, "2026-12-21T10:00:00Z"),
        entry(8, "bounty_prizes", 5000.0, "2026-12-22T10:00:00Z"),
        entry(9, "brokers_fee", -999.0, "2026-12-01T10:00:00Z"),  # an earlier week
    ])  # fmt: skip
    totals = week_totals(week, transactions, journal)
    assert (totals.sales, totals.purchases) == (D(2000), D(300))
    assert (totals.broker_fees, totals.sales_tax, totals.job_fees) == (D(30), D(72), D(50))
    assert totals.contracts == D(-100)
    assert totals.other == D(5000) and totals.other_kinds == {"bounty_prizes": D(5000)}
    assert totals.net == D(2000 - 300 - 30 - 72 - 50 - 100)


def test_items_against_the_forecast() -> None:
    week = Period(NOW - timedelta(days=7), NOW)
    transactions = parse_transactions(ME, [
        trade(1, 10, 4, 110.0, "2026-12-20T10:00:00Z"),
        trade(2, 10, 6, 105.0, "2026-12-21T10:00:00Z"),
        trade(3, 30, 1, 50.0, "2026-12-21T10:00:00Z"),  # not in the plan
        trade(4, 10, 100, 1.0, "2026-12-21T10:00:00Z", buy=True),  # a purchase
    ])  # fmt: skip
    forecasts = {
        10: Forecast(units_per_week=D(14), price=D(100), profit=D(20), fee_rate=D("0.1")),
        20: Forecast(units_per_week=D(7), price=D(50), profit=D(5)),  # nothing sold
    }
    first, second, third = item_results(week, transactions, forecasts)
    assert (first.type_id, second.type_id, third.type_id) == (10, 20, 30)
    assert first.sold is not None and first.sold.units == 10
    assert first.sold.average_price == D(107)
    assert (first.forecast_units, first.forecast_profit) == (D(14), D(280))
    assert first.price_gap == D(7)
    # 20 forecast profit a unit, plus 7 more price less 10% fees on it, on 10 units.
    assert first.estimated_profit == D("263.0")
    assert second.sold is None and second.estimated_profit is None
    assert second.forecast_profit == D(35)
    assert third.forecast is None and third.forecast_profit is None

    half = Period(NOW - timedelta(days=3, hours=12), NOW)
    assert item_results(half, [], forecasts)[0].forecast_units == D(7)


def test_wallet_store_keeps_each_entry_once() -> None:
    store = WalletStore(connect(":memory:"))
    first = parse_transactions(ME, [trade(1, 10, 2, 1.5, "2026-12-20T10:00:00Z")])
    assert store.add_transactions(first) == 1
    later = parse_transactions(ME, [
        trade(1, 10, 2, 1.5, "2026-12-20T10:00:00Z"),  # read again
        trade(2, 10, 1, 2.0, "2026-12-21T10:00:00Z"),
    ])  # fmt: skip
    assert store.add_transactions(later) == 1
    # Another character's transaction with the same ID is its own.
    alt = parse_transactions(ALT, [trade(1, 10, 2, 3.0, "2026-12-19T10:00:00Z", buy=True)])
    assert store.add_transactions(alt) == 1
    stored = store.transactions()
    assert [(t.character_id, t.transaction_id) for t in stored] == [(ALT, 1), (ME, 1), (ME, 2)]
    assert stored[1] == first[0]  # a round trip keeps every field
    assert [t.transaction_id for t in store.transactions(NOW - timedelta(days=4))] == [2]

    entries = [JournalEntry(ME, 9, NOW - timedelta(days=40), "brokers_fee", D("-1.25"), "x")]
    assert store.add_journal(entries) == 1
    assert store.add_journal(entries) == 0
    assert store.journal() == entries
    assert store.earliest() == NOW - timedelta(days=40)
    assert store.count() == 3
    assert WalletStore(connect(":memory:")).earliest() is None


def test_transaction_value() -> None:
    t = Transaction(ME, 1, NOW, 10, 3, D("1.10"), False, 0)
    assert t.value == D("3.30")
