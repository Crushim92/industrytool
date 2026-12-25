"""What your characters really made: wallet transactions and journal, totalled by week.

ESI keeps a character's wallet for 30 days (transactions: the last 2,500), so each
read is stored (see store/wallet_store.py) and the history grows from there.

- Sales and purchases come from wallet transactions: they name the item.
- Fees, taxes and job costs come from the journal, by its ``ref_type``. The journal's
  own market entries are left out, as the transactions already count them, and so is
  buy-order escrow: a deposit, paid back or spent through a transaction.
- Contracts (hauling rewards and collateral, contract fees) count towards the net, by
  their sign. Anything else (bounties, transfers, PLEX...) is "other": shown, but kept
  out of the net, which is meant to be trading and industry only.

Corporation wallets aren't read here: their entries don't say which member they are
for, and reading them needs roles.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from itertools import pairwise
from typing import Any

WEEK = timedelta(days=7)
# At most this many weeks are totalled; older history stays stored.
MAX_WEEKS = 52

BROKER_FEES = frozenset({"brokers_fee"})
SALES_TAX = frozenset({"transaction_tax"})
# Installing jobs: the facility's cost (by activity) and the tax on it; reprocessing tax.
JOB_FEES = frozenset({
    "industry_job_tax", "manufacturing", "reaction", "copying", "reverse_engineering",
    "researching_technology", "researching_material_productivity",
    "researching_time_productivity", "reprocessing_tax",
})  # fmt: skip
# Counted from the transactions instead, or a deposit rather than a cost.
NOT_COUNTED = frozenset({"market_transaction", "market_escrow"})
CONTRACT_PREFIX = "contract_"


@dataclass(frozen=True)
class Transaction:
    character_id: int
    transaction_id: int
    date: datetime
    type_id: int
    quantity: int
    unit_price: Decimal
    is_buy: bool
    location_id: int

    @property
    def value(self) -> Decimal:
        return self.unit_price * self.quantity


@dataclass(frozen=True)
class JournalEntry:
    character_id: int
    entry_id: int
    date: datetime
    ref_type: str
    amount: Decimal  # signed: positive into the wallet
    description: str = ""


def parse_transactions(character_id: int, raw: Any) -> list[Transaction]:
    """ESI's wallet transactions. An entry missing a field is skipped, not fatal: one
    odd entry shouldn't stop the rest being recorded."""
    out = []
    for t in raw if isinstance(raw, list) else []:
        try:
            out.append(
                Transaction(
                    character_id,
                    int(t["transaction_id"]),
                    when(t["date"]),
                    int(t["type_id"]),
                    int(t["quantity"]),
                    Decimal(str(t["unit_price"])),
                    bool(t["is_buy"]),
                    int(t.get("location_id", 0)),
                )
            )
        except (KeyError, TypeError, ValueError, InvalidOperation):
            continue
    return out


def parse_journal(character_id: int, raw: Any) -> list[JournalEntry]:
    """ESI's wallet journal; entries without an amount (ESI may leave it out) are skipped."""
    out = []
    for e in raw if isinstance(raw, list) else []:
        try:
            out.append(
                JournalEntry(
                    character_id,
                    int(e["id"]),
                    when(e["date"]),
                    str(e["ref_type"]),
                    Decimal(str(e["amount"])),
                    str(e.get("description", "")),
                )
            )
        except (KeyError, TypeError, ValueError, InvalidOperation):
            continue
    return out


def when(raw: str) -> datetime:
    """ESI's timestamps, e.g. 2026-12-24T12:00:00Z."""
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


def category(ref_type: str) -> str | None:
    """Which total a journal entry goes in; None if the transactions count it."""
    if ref_type in NOT_COUNTED:
        return None
    if ref_type in BROKER_FEES:
        return "broker_fees"
    if ref_type in SALES_TAX:
        return "sales_tax"
    if ref_type in JOB_FEES:
        return "job_fees"
    if ref_type.startswith(CONTRACT_PREFIX):
        return "contracts"
    return "other"


# -- weeks -------------------------------------------------------------------------


@dataclass(frozen=True)
class Period:
    since: datetime
    until: datetime

    def holds(self, moment: datetime) -> bool:
        return self.since <= moment < self.until

    @property
    def days(self) -> Decimal:
        return Decimal((self.until - self.since).total_seconds()) / 86400


def periods(marks: Sequence[datetime], now: datetime, earliest: datetime | None) -> list[Period]:
    """The weeks to total, newest first.

    They follow the "Week done" marks, so a week here is the same week as on the Week
    page: the newest runs from the last mark until now. Before the first mark (or with
    none) weeks are 7 days long, counted back until ``earliest`` (the oldest entry).
    """
    kept = sorted(m for m in marks if m < now)
    edges = [*kept, now] if kept else [now - WEEK, now]
    out = [Period(a, b) for a, b in pairwise(edges)]
    start = edges[0]
    while earliest is not None and earliest < start and len(out) < MAX_WEEKS:
        out.insert(0, Period(start - WEEK, start))
        start -= WEEK
    return list(reversed(out[-MAX_WEEKS:]))


@dataclass
class WeekTotals:
    """ISK in and out over one period. Costs are positive numbers (ISK spent)."""

    period: Period
    sales: Decimal = Decimal(0)
    purchases: Decimal = Decimal(0)
    broker_fees: Decimal = Decimal(0)
    sales_tax: Decimal = Decimal(0)
    job_fees: Decimal = Decimal(0)
    contracts: Decimal = Decimal(0)  # signed: positive is ISK in
    other: Decimal = Decimal(0)  # signed; not in the net
    other_kinds: dict[str, Decimal] = field(default_factory=dict)

    @property
    def net(self) -> Decimal:
        """Trading and industry: sales less everything spent, with contracts."""
        spent = self.purchases + self.broker_fees + self.sales_tax + self.job_fees
        return self.sales - spent + self.contracts


def week_totals(
    period: Period, transactions: Iterable[Transaction], journal: Iterable[JournalEntry]
) -> WeekTotals:
    totals = WeekTotals(period)
    for t in transactions:
        if not period.holds(t.date):
            continue
        if t.is_buy:
            totals.purchases += t.value
        else:
            totals.sales += t.value
    for e in journal:
        if not period.holds(e.date):
            continue
        kind = category(e.ref_type)
        if kind in ("broker_fees", "sales_tax", "job_fees"):
            setattr(totals, kind, getattr(totals, kind) - e.amount)
        elif kind == "contracts":
            totals.contracts += e.amount
        elif kind == "other":
            totals.other += e.amount
            totals.other_kinds[e.ref_type] = (
                totals.other_kinds.get(e.ref_type, Decimal(0)) + e.amount
            )
    return totals


@dataclass(frozen=True)
class ItemSales:
    type_id: int
    units: int
    revenue: Decimal  # before tax and broker fees

    @property
    def average_price(self) -> Decimal | None:
        return self.revenue / self.units if self.units else None


def item_sales(period: Period, transactions: Iterable[Transaction]) -> dict[int, ItemSales]:
    """Type ID -> what you sold of it in ``period``."""
    units: dict[int, int] = {}
    revenue: dict[int, Decimal] = {}
    for t in transactions:
        if t.is_buy or not period.holds(t.date):
            continue
        units[t.type_id] = units.get(t.type_id, 0) + t.quantity
        revenue[t.type_id] = revenue.get(t.type_id, Decimal(0)) + t.value
    return {k: ItemSales(k, units[k], revenue[k]) for k in units}


# -- against the plan -----------------------------------------------------------------


@dataclass(frozen=True)
class Forecast:
    """What the weekly plan expects of one item, per unit and per week."""

    units_per_week: Decimal
    price: Decimal  # sell price per unit
    profit: Decimal  # per unit, after every cost and fee
    fee_rate: Decimal = Decimal(0)  # sales tax and broker fee, as a share of the price


@dataclass(frozen=True)
class ItemResult:
    type_id: int
    sold: ItemSales | None
    forecast: Forecast | None
    days: Decimal  # the period's length

    @property
    def forecast_units(self) -> Decimal | None:
        """Units the plan expects sold over the period."""
        return None if self.forecast is None else self.forecast.units_per_week * self.days / 7

    @property
    def forecast_profit(self) -> Decimal | None:
        """Profit the plan expects over the period."""
        units = self.forecast_units
        return None if units is None or self.forecast is None else units * self.forecast.profit

    @property
    def price_gap(self) -> Decimal | None:
        """Your average price less the plan's price."""
        if self.sold is None or self.forecast is None or self.sold.average_price is None:
            return None
        return self.sold.average_price - self.forecast.price

    @property
    def estimated_profit(self) -> Decimal | None:
        """Profit on the units you sold, at your price but the plan's costs.

        What each unit cost to make isn't known from the wallet (materials are bought
        in bulk for many items), so the plan's cost stands in; the price difference,
        less the fees that scale with it, is yours.
        """
        gap = self.price_gap
        if gap is None or self.sold is None or self.forecast is None:
            return None
        per_unit = self.forecast.profit + gap * (1 - self.forecast.fee_rate)
        return per_unit * self.sold.units


def item_results(
    period: Period,
    transactions: Iterable[Transaction],
    forecasts: Mapping[int, Forecast],
) -> list[ItemResult]:
    """Each item sold in ``period`` or in the plan: plan items first, most revenue first."""
    sold = item_sales(period, transactions)
    days = period.days
    rows = [ItemResult(t, sold.get(t), forecasts.get(t), days) for t in set(sold) | set(forecasts)]
    return sorted(
        rows,
        key=lambda r: (r.forecast is None, -(r.sold.revenue if r.sold else 0), r.type_id),
    )
