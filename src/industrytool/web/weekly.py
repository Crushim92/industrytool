"""The weekly plan: item table rows as allocator candidates.

Each row is one step: its runs, profit, slot time and cash, from the item
table (so the step is whatever the row is costed at). An item can be chosen
only if its market history is known, since that sets how much the market
takes: market share x units sold per day x days per cycle.

ISK tied up per step: the row's cash from purchase until sold. The market cap
keeps each cycle's units within what sells in a cycle, so a batch is out for
at most its lead time plus one cycle.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from industrytool.catalog.settings import Settings
from industrytool.engine.allocate import Candidate, Limits, capital_per_step
from industrytool.engine.schedule import SlotKind
from industrytool.web.state import Row

DAY = Decimal(86400)


@dataclass(frozen=True)
class Candidates:
    chosen: tuple[Candidate, ...]
    rows: dict[int, Row]  # by type id, for the chosen candidates
    no_history: int  # profitable rows left out: market history not fetched
    flagged: int  # profitable rows left out: flags, or blueprint not owned


def candidates(rows: Iterable[Row], settings: Settings) -> Candidates:
    cycle_days = settings.slots.cycle_days
    share = settings.market.market_share
    chosen: list[Candidate] = []
    by_id: dict[int, Row] = {}
    no_history = flagged = 0
    for row in rows:
        if not row.profit or row.profit <= 0 or not row.quantity or row.cost is None:
            continue
        if row.flags or not row.obtainable or row.type_id in settings.blacklist:
            flagged += 1
            continue
        if not row.units_per_day:
            no_history += 1
            continue
        if None in (row.manufacturing_days, row.reaction_days, row.science_days, row.lead_days):
            continue
        max_units = share * row.units_per_day * cycle_days
        hold_days = (row.lead_days or Decimal(0)) + cycle_days
        chosen.append(
            Candidate(
                type_id=row.type_id,
                units_per_step=row.quantity,
                profit=row.profit,
                work={
                    SlotKind.MANUFACTURING: (row.manufacturing_days or Decimal(0)) * DAY,
                    SlotKind.REACTION: (row.reaction_days or Decimal(0)) * DAY,
                    SlotKind.SCIENCE: (row.science_days or Decimal(0)) * DAY,
                },
                capital=capital_per_step(row.cost, hold_days, cycle_days),
                max_steps=int(max_units / row.quantity),
            )
        )
        by_id[row.type_id] = row
    return Candidates(tuple(chosen), by_id, no_history, flagged)


def limits(settings: Settings) -> Limits:
    slots = settings.slots
    return Limits(
        slots={
            SlotKind.MANUFACTURING: slots.manufacturing,
            SlotKind.REACTION: slots.reaction,
            SlotKind.SCIENCE: slots.science,
        },
        cycle=slots.cycle_days * DAY,
        capital=settings.weekly.capital,
        max_item_share=settings.weekly.max_item_share,
    )
