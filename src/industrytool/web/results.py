"""The Results page: what your characters' wallets say you made, week by week, and
how the weekly plan's items sold against its forecast."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from industrytool.catalog.settings import Settings
from industrytool.market import ledger
from industrytool.market.ledger import Forecast, ItemResult, WeekTotals
from industrytool.store.project_store import Project
from industrytool.web import weekly
from industrytool.web.state import AppState, Row, Sized


@dataclass(frozen=True)
class Page:
    weeks: list[WeekTotals]  # newest first
    chosen: int  # index into weeks: the week the items are shown for
    items: list[ItemResult]
    transactions: int  # stored in all, to tell "nothing read yet" from "a quiet week"

    @property
    def week(self) -> WeekTotals | None:
        return self.weeks[self.chosen] if self.weeks else None


def forecasts(
    settings: Settings,
    standing: Project | None,
    rows: Iterable[Row],
    sizes: Mapping[int, Sized],
) -> dict[int, Forecast]:
    """The standing plan's forecast for each of its items, at their usual size.

    Price and fees come from the item table's row; the profit per unit from the
    item's weekly size when it has been costed (as the Weekly plan page shows it),
    else from the row.
    """
    if standing is None:
        return {}
    by_id = {r.type_id: r for r in rows}
    cycle = settings.slots.cycle_days
    out = {}
    for item in weekly.usual_items(settings, standing):
        row = by_id.get(item.type_id)
        if row is None or not row.quantity or row.revenue is None or row.profit is None:
            continue
        size = sizes.get(item.type_id)
        out[item.type_id] = Forecast(
            units_per_week=Decimal(item.units) * 7 / cycle,
            price=row.revenue / row.quantity,
            profit=size.profit if size else row.profit / row.quantity,
            fee_rate=row.fees / row.revenue if row.fees is not None and row.revenue else Decimal(0),
        )
    return out


def results(
    state: AppState, settings: Settings, standing: Project | None, now: datetime, week: int
) -> Page:
    """The weekly totals, and the items for week ``week`` (0 is the newest)."""
    wallet = state.wallet_store()
    weeks = ledger.periods(settings.weekly.week_marks, now, wallet.earliest())
    since = weeks[-1].since
    transactions = wallet.transactions(since)
    journal = wallet.journal(since)
    totals = [ledger.week_totals(p, transactions, journal) for p in weeks]
    chosen = min(max(week, 0), len(weeks) - 1)
    with state.lock:
        rows = list(state.results.rows)
    sizes = state.weekly_sizes if weekly.sizes_current(state) else {}
    items = ledger.item_results(
        weeks[chosen], transactions, forecasts(settings, standing, rows, sizes)
    )
    return Page(totals, chosen, items, wallet.count())
