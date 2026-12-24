"""The weekly plan: item table rows as allocator candidates, and a checked suggestion.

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
from dataclasses import dataclass, replace
from decimal import Decimal

from industrytool.catalog.planning import BEST, PlannedProject, ProjectItem
from industrytool.catalog.scheduling import PlanSchedule, TooManyJobs, schedule_plan, sell_days
from industrytool.catalog.settings import Settings
from industrytool.engine.allocate import (
    Allocation,
    Candidate,
    Change,
    Limits,
    allocate,
    capital_per_step,
    limited_changes,
    shrink,
)
from industrytool.engine.plan import PlanError
from industrytool.engine.schedule import SlotKind
from industrytool.store.project_store import Project
from industrytool.web.state import AppState, Row

DAY = Decimal(86400)


@dataclass(frozen=True)
class Candidates:
    chosen: tuple[Candidate, ...]
    rows: dict[int, Row]  # by type id, for the chosen candidates
    no_history: int  # profitable rows left out: market history not fetched
    flagged: int  # profitable rows left out: flags, or blueprint not owned
    filtered: int = 0  # profitable rows left out: not in the "Build only" filter


def candidates(rows: Iterable[Row], settings: Settings) -> Candidates:
    cycle_days = settings.slots.cycle_days
    share = settings.market.market_share
    chosen: list[Candidate] = []
    by_id: dict[int, Row] = {}
    wanted = settings.weekly.wants
    no_history = flagged = filtered = 0
    for row in rows:
        if not row.profit or row.profit <= 0 or not row.quantity or row.cost is None:
            continue
        if not wanted(row.category, row.tech):
            filtered += 1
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
    return Candidates(tuple(chosen), by_id, no_history, flagged, filtered)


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
        logins=slots.logins(),
    )


# -- checking a suggestion against the real planner and scheduler ---------------------

# Rounds of check-and-cut before giving up; each cut aims straight at the limit.
MAX_ROUNDS = 4
# Cut a little more than the overrun, so rounding doesn't land just over again.
MARGIN = Decimal("0.97")


@dataclass(frozen=True)
class Suggestion:
    allocation: Allocation
    candidates: Candidates
    planned: PlannedProject | None
    schedule: PlanSchedule | None
    rounds: int  # check-and-cut rounds it took
    fits: bool  # the slots keep up and the peak ISK is within the limit
    problem: str = ""  # why it doesn't fit, or why nothing was planned

    def items(self) -> list[ProjectItem]:
        return project_items(self.allocation, self.candidates)


def project_items(allocation: Allocation, found: Candidates) -> list[ProjectItem]:
    by_id = {c.type_id: c for c in found.chosen}
    return [
        ProjectItem(t, n * by_id[t].units_per_step, BEST)
        for t, n in sorted(allocation.steps.items(), key=lambda kv: -by_id[kv[0]].profit * kv[1])
    ]


def suggest(state: AppState, settings: Settings, rows: Iterable[Row]) -> Suggestion:
    """Allocate, then check with the planner and scheduler, cutting until it fits."""
    found = candidates(rows, settings)
    lim = limits(settings)
    allocation = allocate(found.chosen, lim)
    planned: PlannedProject | None = None
    schedule: PlanSchedule | None = None
    problem = ""
    for n in range(1, MAX_ROUNDS + 1):
        if not allocation.steps:
            return Suggestion(allocation, found, None, None, n, False, "nothing to build")
        try:
            planned = _plan(state, project_items(allocation, found))
            if planned is None:
                return Suggestion(allocation, found, None, None, n, False, "no prices loaded")
            days = sell_days(planned, state.prices, settings.market.market_share)
            schedule = schedule_plan(planned, settings.slots, days)
        except TooManyJobs as exc:
            planned, schedule = None, None
            problem, cut = str(exc), Decimal(exc.limit) / exc.jobs
        except PlanError as exc:
            return Suggestion(allocation, found, None, None, n, False, str(exc))
        else:
            problem, cut = _overrun(schedule, settings)
            if not problem:
                return Suggestion(allocation, found, planned, schedule, n, True)
        allocation = shrink(allocation, found.chosen, cut * MARGIN, lim)
    return Suggestion(allocation, found, planned, schedule, MAX_ROUNDS, False, problem)


def _plan(state: AppState, items: list[ProjectItem]) -> PlannedProject | None:
    """Plan ``items`` as a steady week: no stock, expected invention attempts."""
    project = Project(0, "Weekly suggestion", items, sites=[], confidence=Decimal(0))
    return state.plan(project)


def _overrun(schedule: PlanSchedule, settings: Settings) -> tuple[str, Decimal]:
    """What doesn't fit ("" if all does), and the share of the plan that would."""
    cuts: list[tuple[Decimal, str]] = []
    steady = schedule.steady
    for kind, load in steady.load.items():
        if load.is_infinite():
            cuts.append((Decimal(0), f"the plan needs {kind.value} slots and there are none"))
        elif load > 1:
            cuts.append((1 / load, f"{kind.value} slots are {load:.0%} loaded"))
    if not cuts and not steady.keeps_up:
        cuts.append((Decimal("0.9"), "batches keep finishing later"))
    capital = settings.weekly.capital
    if schedule.peak_capital > capital:
        cuts.append((capital / schedule.peak_capital, "too much ISK tied up"))
    if not cuts:
        return "", Decimal(1)
    share, reason = min(cuts)
    return reason, share


# -- changing the standing plan slowly ----------------------------------------------


@dataclass(frozen=True)
class Changes:
    """Suggested changes to the standing weekly plan, checked like a suggestion."""

    standing: Project
    target: Suggestion  # the best plan from scratch, which the changes move towards
    allocation: Allocation  # the standing plan with the changes made
    changes: tuple[Change, ...]
    units: dict[int, int]  # item -> units per cycle after the changes
    unknown: tuple[int, ...]  # standing items that aren't candidates now (kept as they are)
    planned: PlannedProject | None
    schedule: PlanSchedule | None
    fits: bool
    problem: str = ""

    def items(self) -> list[ProjectItem]:
        """The standing plan's items after the changes; decryptors chosen there are kept."""
        decryptors = {i.type_id: i.decryptor for i in self.standing.items}
        return [
            ProjectItem(t, n, decryptors.get(t, BEST))
            for t, n in sorted(self.units.items(), key=lambda kv: -kv[1])
            if n > 0
        ]


def standing_changes(
    state: AppState, settings: Settings, rows: Iterable[Row], standing: Project
) -> Changes:
    """At most ``max_changes`` changes to ``standing``, towards the best plan from scratch."""
    rows = list(rows)
    target = suggest(state, settings, rows)
    found = target.candidates
    by_id = {c.type_id: c for c in found.chosen}
    current = {
        i.type_id: max(1, round(i.units / by_id[i.type_id].units_per_step))
        for i in standing.items
        if i.type_id in by_id
    }
    unknown = tuple(i.type_id for i in standing.items if i.type_id not in by_id)
    allocation, changes = limited_changes(
        current,
        target.allocation.steps,
        found.chosen,
        limits(settings),
        settings.weekly.max_changes,
    )
    units = {t: n * by_id[t].units_per_step for t, n in allocation.steps.items()}
    units |= {i.type_id: i.units for i in standing.items if i.type_id in unknown}
    planned: PlannedProject | None = None
    schedule: PlanSchedule | None = None
    problem = ""
    result = Changes(standing, target, allocation, changes, units, unknown, None, None, False)
    items = result.items()
    if items:
        try:
            planned = _plan(state, items)
            if planned is not None:
                days = sell_days(planned, state.prices, settings.market.market_share)
                schedule = schedule_plan(planned, settings.slots, days)
                problem, _ = _overrun(schedule, settings)
        except (TooManyJobs, PlanError) as exc:
            problem = str(exc)
    fits = schedule is not None and not problem
    return replace(result, planned=planned, schedule=schedule, fits=fits, problem=problem)
