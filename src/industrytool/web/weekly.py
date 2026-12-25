"""The weekly plan: item table rows as allocator candidates, and a checked suggestion.

Each row is one step: its runs, profit, slot time and cash, from the item
table (so the step is whatever the row is costed at). An invented item's step
is one whole invented copy instead (all its runs), so a plan uses every copy
it invents; its market cap is rounded to the nearest copy, and the decryptor
the copy was sized for is kept (``Candidates.decryptor``). An item can be chosen
only if its market history is known, since that sets how much the market
takes: market share x units sold per day x days per cycle.

ISK tied up per step: the row's cash from purchase until sold. The market cap
keeps each cycle's units within what sells in a cycle, so a batch is out for
at most its lead time plus one cycle.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal

from industrytool.catalog.lines import Intermediates
from industrytool.catalog.planning import BEST, PlannedProject, ProjectItem
from industrytool.catalog.scheduling import PlanSchedule, TooManyJobs, schedule_plan, sell_days
from industrytool.catalog.settings import Settings, WeeklySettings
from industrytool.engine.allocate import (
    Allocation,
    Candidate,
    Change,
    Limits,
    allocate,
    best_variants,
    capital_per_step,
    limited_changes,
    shrink,
)
from industrytool.engine.invention import NO_DECRYPTOR
from industrytool.engine.plan import PlanError
from industrytool.engine.schedule import SlotKind
from industrytool.market.sales import OwnSales
from industrytool.market.signals import Health, MarketSignals, Status, health
from industrytool.store.project_store import Project
from industrytool.web.state import AppState, Row, Sized

DAY = Decimal(86400)


@dataclass(frozen=True)
class Candidates:
    chosen: tuple[Candidate, ...]
    rows: dict[int, Row]  # by type id, for the chosen candidates
    no_history: int  # profitable rows left out: market history not fetched
    flagged: int  # profitable rows left out: flags, or blueprint not owned
    filtered: int = 0  # profitable rows left out: not in the "Build only" filter
    # Profitable rows the market screen or the profit-per-job minimum left out, by reason.
    screened: dict[str, int] = field(default_factory=dict)
    # An invented item: the candidate with each other decryptor, and its row.
    variants: dict[int, tuple[tuple[Candidate, Row], ...]] = field(default_factory=dict)

    def decryptor(self, type_id: int) -> str:
        """The decryptor to plan ``type_id`` with: for an invented item, the one its
        whole-copy step was sized for, so the copies come out whole."""
        return pinned_decryptor(self.rows.get(type_id))


def pinned_decryptor(row: Row | None) -> str:
    """``row``'s decryptor as a project item's choice; BEST when it isn't invented."""
    if row is None or row.units_per_job is None or row.decryptor is None:
        return BEST
    return "none" if row.decryptor == NO_DECRYPTOR.name else row.decryptor


def screen(row: Row, signals: MarketSignals | None, weekly: WeeklySettings) -> str | None:
    """Why the weekly plan should leave ``row`` out, or None to keep it."""
    per_job = row.profit_per_job
    if weekly.min_profit_per_job and per_job is not None and per_job < weekly.min_profit_per_job:
        return "little profit per job"
    if signals is None:
        return None
    if weekly.max_price_premium and (signals.premium or 0) > weekly.max_price_premium:
        return "price above its 30-day average"
    if weekly.max_days_listed and (signals.days_listed or 0) > weekly.max_days_listed:
        return "too much already listed"
    if signals.days_traded < weekly.min_days_traded:
        return "not traded most days"
    if signals.trend is not None and signals.trend < weekly.min_trend:
        return "sales falling"
    return None


def candidates(
    rows: Iterable[Row],
    settings: Settings,
    market: Mapping[int, MarketSignals] | None = None,
    today: date | None = None,
    surplus: Mapping[int, int] | None = None,
) -> Candidates:
    """Allocator candidates from ``rows``. With ``market``, the market screen applies.

    Items rotated out (benched) until after ``today`` are left out. ``surplus``
    (item -> your unsold units beyond the normal) comes off what the market takes.
    """
    surplus = surplus or {}
    today = today or datetime.now(UTC).date()
    chosen: list[Candidate] = []
    by_id: dict[int, Row] = {}
    variants: dict[int, tuple[tuple[Candidate, Row], ...]] = {}
    wanted = settings.weekly.wants
    no_history = flagged = filtered = 0
    screened: Counter[str] = Counter()
    for row in rows:
        if not row.profit or row.profit <= 0 or not row.quantity or row.cost is None:
            continue
        if not wanted(row.category, row.tech, row.group):
            filtered += 1
            continue
        if row.flags or not row.obtainable or row.type_id in settings.blacklist:
            flagged += 1
            continue
        if settings.weekly.is_benched(row.type_id, today):
            screened["rotated out"] += 1
            continue
        if not row.units_per_day:
            no_history += 1
            continue
        why = screen(row, market.get(row.type_id) if market is not None else None, settings.weekly)
        if why:
            screened[why] += 1
            continue
        c = _candidate(row, settings, surplus)
        if c is None:
            continue
        chosen.append(c)
        by_id[row.type_id] = row
        others = tuple(
            (vc, v)
            for v in row.variants
            if screen(v, None, settings.weekly) is None
            and (vc := _candidate(v, settings, surplus)) is not None
        )
        if others:
            variants[row.type_id] = others
    return Candidates(tuple(chosen), by_id, no_history, flagged, filtered, dict(screened), variants)


def _candidate(row: Row, settings: Settings, surplus: Mapping[int, int]) -> Candidate | None:
    """``row`` as an allocator candidate, or None if it lacks the numbers."""
    if None in (row.manufacturing_days, row.reaction_days, row.science_days, row.lead_days):
        return None
    if not row.profit or row.profit <= 0 or not row.quantity or row.cost is None:
        return None
    cycle_days = settings.slots.cycle_days
    max_units = max(
        Decimal(0),
        settings.market.market_share * (row.units_per_day or 0) * cycle_days
        - surplus.get(row.type_id, 0),
    )
    hold_days = (row.lead_days or Decimal(0)) + cycle_days
    # An invented item steps by whole copies, rounded to the nearest; others by the row.
    step = row.units_per_job or row.quantity
    scale = Decimal(step) / row.quantity
    steps = max_units / step
    return Candidate(
        type_id=row.type_id,
        units_per_step=step,
        profit=row.profit * scale,
        work={
            SlotKind.MANUFACTURING: (row.manufacturing_days or Decimal(0)) * DAY * scale,
            SlotKind.REACTION: (row.reaction_days or Decimal(0)) * DAY * scale,
            SlotKind.SCIENCE: (row.science_days or Decimal(0)) * DAY * scale,
        },
        capital=capital_per_step(row.cost * scale, hold_days, cycle_days),
        max_steps=int(steps.to_integral_value(ROUND_HALF_UP) if row.units_per_job else steps),
        # An invented item's step is one copy: one build job of its own.
        job=(
            {SlotKind.MANUFACTURING: row.seconds * scale}
            if row.units_per_job and row.seconds
            else {}
        ),
    )


# -- costing the candidates at their weekly size -------------------------------------

# The item table costs one unit. At a week's worth an item can cost far more: its
# inputs' sell orders run thin (the planner then builds them, from bought materials
# that must be hauled), so candidates are planned again at their market-capped size.


def sizes_current(state: AppState) -> bool:
    """Whether the stored weekly sizes were costed for the current table and settings."""
    with state.lock:
        return state.weekly_sizes_for == (state.results.computed_at, state.settings_version)


def start_sizing(state: AppState) -> bool:
    """Cost the weekly candidates at their weekly size in the background, if due."""
    if sizes_current(state) or not state.results.rows:
        return False
    return state.start_job(
        "sizing",
        "Costing items for the build plan, at the size it would build",
        lambda: _size_all(state),
    )


def _size_all(state: AppState) -> None:
    with state.lock:
        rows = list(state.results.rows)
        settings = state.settings
        key = (state.results.computed_at, state.settings_version)
    job = state.jobs["sizing"]

    def progress(done: int, total: int) -> None:
        job.done, job.total = done, total

    sizes = size_candidates(state, settings, rows, progress)
    with state.lock:
        if key == (state.results.computed_at, state.settings_version):
            state.weekly_sizes, state.weekly_sizes_for = sizes, key


def size_candidates(
    state: AppState,
    settings: Settings,
    rows: Iterable[Row],
    progress: Callable[[int, int], None] = lambda done, total: None,
) -> dict[int, Sized]:
    """Plan each candidate alone at its weekly size: what the market takes in a cycle."""
    rows = list(rows)
    found = candidates(rows, settings, state.market_signals(settings, rows))
    sizes: dict[int, Sized] = {}
    total = len(found.chosen)
    for i, c in enumerate(found.chosen):
        units = c.max_steps * c.units_per_step
        if units < 1:  # the market takes less than one step a cycle
            progress(i + 1, total)
            continue
        try:
            item = ProjectItem(c.type_id, units, found.decryptor(c.type_id))
            planned = _plan(state, settings, [item])
        except PlanError:
            planned = None
        if planned is not None and planned.profit_cash is not None and units:
            cash = planned.cash_cost + planned.shipping_in
            sizes[c.type_id] = Sized(units, planned.profit_cash / units, cash / units)
        progress(i + 1, total)
    return sizes


def with_sizes(found: Candidates, sizes: Mapping[int, Sized], settings: Settings) -> Candidates:
    """``found`` with each sized candidate's profit and ISK taken from its weekly size.

    Items that lose money at that size, or make too little per job, are left out.
    Only the chosen decryptor is sized; the others move by the same ISK per unit.
    """
    if not sizes:
        return found
    screened: Counter[str] = Counter(found.screened)
    kept: list[Candidate] = []
    variants: dict[int, tuple[tuple[Candidate, Row], ...]] = {}
    for c in found.chosen:
        size = sizes.get(c.type_id)
        if size is None:
            kept.append(c)
            if c.type_id in found.variants:
                variants[c.type_id] = found.variants[c.type_id]
            continue
        row = found.rows[c.type_id]
        sized = _sized(c, row, size, settings)
        if isinstance(sized, str):
            screened[sized] += 1
            continue
        kept.append(sized)
        others: list[tuple[Candidate, Row]] = []
        for vc, v in found.variants.get(c.type_id, ()):
            # The variant's table numbers, moved by what sizing did to the chosen row's.
            moved = Sized(
                size.units,
                size.profit + _per_unit(v.profit, v) - _per_unit(row.profit, row),
                size.cash + _per_unit(v.cost, v) - _per_unit(row.cost, row),
            )
            out = _sized(vc, v, moved, settings)
            if not isinstance(out, str):
                others.append((out, v))
        if others:
            variants[c.type_id] = tuple(others)
    return replace(found, chosen=tuple(kept), screened=dict(screened), variants=variants)


def _per_unit(isk: Decimal | None, row: Row) -> Decimal:
    """``isk`` for ``row``'s quantity, per unit (0 when unknown)."""
    if isk is None or not row.quantity:
        return Decimal(0)
    return isk / row.quantity


def _sized(c: Candidate, row: Row, size: Sized, settings: Settings) -> Candidate | str:
    """``c`` with the profit and ISK per unit of ``size``, or why it's left out."""
    if size.profit <= 0:
        return "loses money at its weekly size"
    minimum = settings.weekly.min_profit_per_job
    if minimum and row.units_per_job and size.profit * row.units_per_job < minimum:
        return "little profit per job"
    cycle_days = settings.slots.cycle_days
    hold_days = (row.lead_days or Decimal(0)) + cycle_days
    return replace(
        c,
        profit=size.profit * c.units_per_step,
        capital=capital_per_step(size.cash * c.units_per_step, hold_days, cycle_days),
    )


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
        min_profit=settings.weekly.min_profit_per_week * slots.cycle_days / 7,
    )


SMALL = "too little profit a week, even at your full market share"


def pick_variants(found: Candidates, lim: Limits) -> Candidates:
    """``found`` with each invented item's decryptor the one that ranks best for the
    plan's limits: with slots waiting for logins, a copy with more runs (a longer
    build job) can beat the most profit per unit. The ones not picked become the
    item's variants.
    """
    groups: list[list[tuple[Candidate, Row]]] = []
    for c in found.chosen:
        options = [(c, found.rows[c.type_id]), *found.variants.get(c.type_id, ())]
        groups.append(options)
    picks = best_variants([[o[0] for o in g] for g in groups], lim)
    chosen = [g[i] for g, i in zip(groups, picks, strict=True)]
    return replace(
        found,
        chosen=tuple(c for c, _ in chosen),
        rows={**found.rows, **{c.type_id: row for c, row in chosen}},
        variants={
            g[i][0].type_id: (*g[:i], *g[i + 1 :])
            for g, i in zip(groups, picks, strict=True)
            if len(g) > 1
        },
    )


def with_decryptors(found: Candidates, keep: Mapping[int, str]) -> Candidates:
    """``found`` with the items a running plan builds on that plan's decryptor
    (``keep``: item -> decryptor, as a project item's), so their steps are whole
    copies of it and its items don't switch decryptor under it."""
    rows = dict(found.rows)
    chosen = []
    for c in found.chosen:
        wanted = keep.get(c.type_id, BEST)
        for vc, row in found.variants.get(c.type_id, ()) if wanted != BEST else ():
            if pinned_decryptor(row) == wanted:
                c, rows[c.type_id] = vc, row
        chosen.append(c)
    return replace(found, chosen=tuple(chosen), rows=rows)


def too_small(found: Candidates, lim: Limits) -> Candidates:
    """``found`` with the candidates whose whole market makes less than the minimum
    counted as screened out. They stay candidates, so a standing plan's can be dropped."""
    n = sum(1 for c in found.chosen if not lim.big_enough(c, c.max_steps))
    if not n:
        return found
    return replace(found, screened={**found.screened, SMALL: found.screened.get(SMALL, 0) + n})


# -- checking a suggestion against the real planner and scheduler ---------------------

# Rounds of check-and-cut before giving up; each cut aims straight at the limit.
MAX_ROUNDS = 8
# Re-pick with rescaled ISK when the real peak is this far over the estimate; closer
# than that, cutting every item a little is enough.
RESCALE = Decimal("1.1")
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
        ProjectItem(t, n * by_id[t].units_per_step, found.decryptor(t))
        for t, n in sorted(allocation.steps.items(), key=lambda kv: -by_id[kv[0]].profit * kv[1])
    ]


def suggest(
    state: AppState,
    settings: Settings,
    rows: Iterable[Row],
    standing: Project | None = None,
    surplus: Mapping[int, int] | None = None,
) -> Suggestion:
    """Allocate, then check with the planner and scheduler, cutting until it fits.

    With a ``standing`` plan, items whose components and composites it already
    builds rank higher, so changes keep the same reactions and components running.
    ``surplus`` (your unsold units beyond the normal) comes off each item's market.
    """
    rows = list(rows)
    found = candidates(rows, settings, state.market_signals(settings, rows), surplus=surplus)
    if sizes_current(state):
        found = with_sizes(found, state.weekly_sizes, settings)
    prefer = fit_preference(state, settings, found, standing) if standing else None
    lim = limits(settings)
    plain = _checked(state, settings, too_small(found, lim), lim, prefer)
    if not found.variants:
        return plain
    # Decryptors picked for the limits can beat the most profit per unit, or not:
    # the estimate is rough, so both are checked and the better plan kept.
    picked = _checked(state, settings, too_small(pick_variants(found, lim), lim), lim, prefer)
    if (picked.fits, _profit(picked)) > (plain.fits, _profit(plain)):
        return picked
    return plain


def _checked(
    state: AppState,
    settings: Settings,
    found: Candidates,
    lim: Limits,
    prefer: Mapping[int, Decimal] | None,
) -> Suggestion:
    """Allocate ``found``, then check with the planner and scheduler until it fits
    (see ``suggest``), keeping the most profitable plan that does.

    The allocator's ISK per item is an estimate; the check measures the real peak.
    Where they differ, every item's ISK is scaled by one factor and the plan picked
    again. The batches out at once jump in whole numbers, so a plain ratio can flip
    between a plan over the limit and a much smaller one: once a factor that fits
    and one that ran over are known, the next is taken between them.
    """
    factor = Decimal(1)
    fits_at: Decimal | None = None  # the smallest factor whose plan fit
    over_at: Decimal | None = None  # the largest whose plan ran over on ISK
    current = found
    allocation = allocate(current.chosen, lim, prefer)
    planned: PlannedProject | None = None
    schedule: PlanSchedule | None = None
    problem = ""
    best: Suggestion | None = None
    for n in range(1, MAX_ROUNDS + 1):
        if not allocation.steps:
            if best is not None:
                return best
            return Suggestion(allocation, current, None, None, n, False, "nothing to build")
        try:
            planned = _plan(state, settings, project_items(allocation, current))
            if planned is None:
                return Suggestion(allocation, current, None, None, n, False, "no prices loaded")
            days = sell_days(planned, state.prices, settings.market.market_share)
            schedule = schedule_plan(planned, settings.slots, days)
        except TooManyJobs as exc:
            # Every item gives up its share of the jobs.
            problem = str(exc)
            share = Decimal(exc.limit) / exc.jobs * MARGIN
            allocation = shrink(allocation, current.chosen, share, lim)
            continue
        except PlanError as exc:
            return Suggestion(allocation, current, None, None, n, False, str(exc))
        problem, _ = overrun(schedule, settings)
        scale = schedule.peak_capital / allocation.capital if allocation.capital else Decimal(1)
        isk_over = schedule.peak_capital > settings.weekly.capital
        if not problem:
            fitted = Suggestion(allocation, current, planned, schedule, n, True)
            if best is None or _profit(fitted) > _profit(best):
                best = fitted
            # The estimate ran well above the real peak, and the ISK limit stopped an
            # item: ISK it thought tied up is free. Try a smaller factor.
            if n == MAX_ROUNDS or scale * RESCALE >= 1 or not _stopped_by_isk(allocation):
                return best
            fits_at = factor if fits_at is None else min(fits_at, factor)
        elif isk_over and scale > RESCALE:
            # The estimate ran low: a larger factor, so the weakest items drop out.
            over_at = factor if over_at is None else max(over_at, factor)
        else:
            lim = tightened(lim, allocation, schedule, settings)
            allocation = allocate(current.chosen, lim, prefer)
            continue
        step = _next_factor(factor * scale, fits_at, over_at)
        if step is None:
            break
        factor = step
        current = rescaled(found, factor)
        allocation = allocate(current.chosen, lim, prefer)
    if best is not None:
        return best
    return Suggestion(allocation, current, planned, schedule, MAX_ROUNDS, False, problem)


def _next_factor(
    wanted: Decimal, fits_at: Decimal | None, over_at: Decimal | None
) -> Decimal | None:
    """The next ISK factor: ``wanted`` (the ratio says so), but between a factor that
    fit and one that ran over once both are known; None when they're about equal."""
    if fits_at is None or over_at is None:
        return wanted
    if fits_at <= over_at * Decimal("1.03"):
        return None
    if over_at < wanted < fits_at:
        return wanted
    return (fits_at * over_at).sqrt()


def tightened(
    lim: Limits, allocation: Allocation, schedule: PlanSchedule, settings: Settings
) -> Limits:
    """``lim`` with what the checked plan ran over cut to the share of it that fits.

    Each limit is set from what the allocation used of it, so picking again drops
    the weakest items. Cutting every item instead rounds each down: an item of one
    whole copy goes, however profitable, and what it used is never filled again.
    """
    steady = schedule.steady
    out = lim
    capital = settings.weekly.capital
    if schedule.peak_capital > capital and allocation.capital:
        cap = allocation.capital * capital / schedule.peak_capital * MARGIN
        item_cap = lim.capital * lim.max_item_share
        out = replace(out, capital=cap, max_item_share=min(Decimal(1), item_cap / cap))
    shares = {k: 1 / load for k, load in steady.load.items() if load > 1}
    if not shares and not steady.keeps_up:  # falling behind: every kind it uses
        shares = {k: Decimal("0.9") for k in allocation.work}
    if shares:
        slots = dict(out.slots)
        for kind, share in shares.items():
            used = allocation.work.get(kind, Decimal(0)) / lim.cycle
            slots[kind] = min(Decimal(slots.get(kind, 0)), used * share * MARGIN)
        out = replace(out, slots=slots)
    return out


def _profit(suggestion: Suggestion) -> Decimal:
    planned = suggestion.planned
    if planned is None or planned.profit_cash is None:
        return Decimal(0)
    return planned.profit_cash


def _stopped_by_isk(allocation: Allocation) -> bool:
    """Whether the ISK limit stopped any item growing (overall or its share)."""
    return any(why in ("capital", "item share") for why in allocation.limited_by.values())


# Each component or composite an item needs that the standing plan doesn't build
# lowers its rank by this much (1 / (1 + share x new inputs)).
NEW_INPUT_COST = Decimal("0.1")


def fit_preference(
    state: AppState, settings: Settings, found: Candidates, standing: Project
) -> dict[int, Decimal]:
    """Ranking weight per candidate: lower the more new intermediates it needs."""
    static = state.static
    if static is None or not standing.items:
        return {}
    chain = Intermediates(static, composites_only=settings.weekly.buy_intermediates)
    known: set[int] = set()
    for item in standing.items:
        known |= chain.made_for(item.type_id)
    return {
        c.type_id: 1 / (1 + NEW_INPUT_COST * len(chain.made_for(c.type_id) - known))
        for c in found.chosen
    }


def rescaled(found: Candidates, scale: Decimal) -> Candidates:
    """``found`` with every candidate's ISK per step multiplied by ``scale``."""
    chosen = tuple(replace(c, capital=c.capital * scale) for c in found.chosen)
    variants = {
        t: tuple((replace(c, capital=c.capital * scale), row) for c, row in others)
        for t, others in found.variants.items()
    }
    return replace(found, chosen=chosen, variants=variants)


def chain_choices(
    state: AppState, settings: Settings, type_ids: Iterable[int]
) -> tuple[list[int], list[int]]:
    """Inputs a weekly plan of ``type_ids`` always builds and always buys.

    With "buy intermediate materials" on: build the T2 components and the
    composites, buy the reaction products below them and fuel blocks. Otherwise
    nothing is forced and the planner chooses.
    """
    static = state.static
    if not settings.weekly.buy_intermediates or static is None:
        return [], []
    chain = Intermediates(static, composites_only=True)
    ids = list(type_ids)
    build = {x for t in ids for x in chain.made_for(t)}
    buy = {x for t in ids for x in chain.bought_for(t)} - build
    return sorted(build), sorted(buy)


def plan_inputs(
    state: AppState, settings: Settings, standing: Project, type_ids: Iterable[int]
) -> tuple[list[int], list[int]]:
    """``standing``'s always-build and always-buy lists once it builds ``type_ids``.

    With "buy intermediate materials" on, ``chain_choices``'s. With it off, the lists
    it left there when it was on are taken out, and the project's own entries stay.
    """
    if settings.weekly.buy_intermediates:
        return chain_choices(state, settings, type_ids)
    on = settings.model_copy(deep=True)
    on.weekly.buy_intermediates = True
    build, buy = chain_choices(state, on, (i.type_id for i in standing.items))
    left_there = (
        bool(build or buy)
        and set(build) <= set(standing.always_build)
        and set(buy) <= set(standing.always_buy)
    )
    if not left_there:
        return standing.always_build, standing.always_buy
    return (
        [t for t in standing.always_build if t not in build],
        [t for t in standing.always_buy if t not in buy],
    )


def _inputs_pending(
    state: AppState, settings: Settings, standing: Project, items: Iterable[ProjectItem]
) -> bool:
    """Whether applying would change what ``standing`` always builds or buys."""
    build, buy = plan_inputs(state, settings, standing, (i.type_id for i in items))
    if settings.weekly.buy_intermediates:  # entries of your own don't count as a change
        return not (
            set(build) <= set(standing.always_build) and set(buy) <= set(standing.always_buy)
        )
    return (build, buy) != (standing.always_build, standing.always_buy)


def _plan(state: AppState, settings: Settings, items: list[ProjectItem]) -> PlannedProject | None:
    """Plan ``items`` as a steady week: no stock, expected invention attempts."""
    build, buy = chain_choices(state, settings, (i.type_id for i in items))
    project = Project(
        0,
        "Weekly suggestion",
        items,
        sites=[],
        confidence=Decimal(0),
        always_build=build,
        always_buy=buy,
    )
    return state.plan(project)


def overrun(schedule: PlanSchedule, settings: Settings) -> tuple[str, Decimal]:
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
    # The target's candidates, on the standing plan's own decryptors for its items: the
    # steps of ``allocation`` and ``changes`` are copies of those.
    candidates: Candidates
    allocation: Allocation  # the standing plan with the changes made
    changes: tuple[Change, ...]
    units: dict[int, int]  # item -> units per cycle after the changes
    unknown: tuple[int, ...]  # standing items that aren't candidates now (kept as they are)
    planned: PlannedProject | None
    schedule: PlanSchedule | None
    fits: bool
    problem: str = ""
    # Items that aren't changed but whose units are rounded to whole invented copies.
    rounded: tuple[int, ...] = ()
    # Item -> units per cycle at its usual size (this cycle's may be cut for unsold stock).
    usual: dict[int, int] = field(default_factory=dict)
    # Items built less this cycle for unsold stock: item -> unsold units beyond the normal.
    cuts: dict[int, int] = field(default_factory=dict)
    restored: tuple[int, ...] = ()  # items back to their usual size: their stock sold
    usual_record: dict[int, int] = field(default_factory=dict)  # settings.weekly.usual_units
    pending: bool = False  # applying would change the standing plan

    @property
    def current(self) -> dict[int, int]:
        """Item -> units per cycle at its usual size now."""
        return self.usual

    def items(self) -> list[ProjectItem]:
        """The standing plan's items after the changes. A decryptor chosen there is kept;
        otherwise an invented item gets the one its whole copies were sized for."""
        decryptors = {i.type_id: i.decryptor for i in self.standing.items}
        found = self.candidates

        def decryptor(t: int) -> str:
            chosen = decryptors.get(t, BEST)
            return found.decryptor(t) if chosen == BEST else chosen

        return [
            ProjectItem(t, n, decryptor(t))
            for t, n in sorted(self.units.items(), key=lambda kv: -kv[1])
            if n > 0
        ]


def usual_items(settings: Settings, standing: Project) -> list[ProjectItem]:
    """The standing plan's items at their usual size: this cycle's may be cut for
    unsold stock, or left out of the project until it sells (settings.weekly.usual_units)."""
    usual = settings.weekly.usual_units
    items = [replace(i, units=usual.get(i.type_id, i.units)) for i in standing.items]
    have = {i.type_id for i in items}
    return items + [ProjectItem(t, n) for t, n in sorted(usual.items()) if t not in have and n > 0]


def surpluses(state: AppState, settings: Settings, items: Iterable[ProjectItem]) -> dict[int, int]:
    """Item -> your unsold units (listed and in hangars) beyond the normal weeks of its
    output; empty when no character is logged in."""
    items = list(items)
    sales = state.own_sales(settings, {i.type_id for i in items})
    if sales is None:
        return {}
    per_week = 7 / settings.slots.cycle_days
    normal = settings.weekly.normal_unsold_weeks
    out: dict[int, int] = {}
    for i in items:
        mine = sales.get(i.type_id)
        n = mine.surplus(Decimal(i.units) * per_week, normal) if mine else 0
        if n:
            out[i.type_id] = n
    return out


def _steps(units: int, step: int) -> int:
    """Whole steps nearest ``units`` (halves up)."""
    return int((Decimal(units) / step).to_integral_value(ROUND_HALF_UP))


def _units_per_copy(row: Row, standing: Project) -> int:
    """Units one invented copy makes with the plan's decryptor; 1 when not invented."""
    wanted = next((i.decryptor for i in standing.items if i.type_id == row.type_id), BEST)
    match = next((v for v in row.variants if pinned_decryptor(v) == wanted), row)
    return match.units_per_job or 1


def standing_changes(
    state: AppState, settings: Settings, rows: Iterable[Row], standing: Project
) -> Changes:
    """At most ``max_changes`` changes to ``standing``, towards the best plan from scratch.

    Besides those: items with unsold stock beyond the normal are built less this
    cycle (by the surplus, in whole copies) and go back to their usual size once it
    sells; and items with part of an invented copy are rounded to whole copies.
    """
    rows = list(rows)
    usual_list = usual_items(settings, standing)
    usual = {i.type_id: i.units for i in usual_list}
    surplus = surpluses(state, settings, usual_list)
    target = suggest(state, settings, rows, standing, surplus)
    found = with_decryptors(target.candidates, {i.type_id: i.decryptor for i in standing.items})
    by_id = {c.type_id: c for c in found.chosen}
    step = {t: c.units_per_step for t, c in by_id.items()}
    cut_to = {t: max(0, usual[t] - n) for t, n in surplus.items() if t in by_id}
    current = {
        t: _steps(cut_to[t], step[t]) if t in cut_to else max(1, _steps(u, step[t]))
        for t, u in usual.items()
        if t in by_id
    }
    current = {t: n for t, n in current.items() if n > 0}
    unknown = [t for t in usual if t not in by_id]
    # Unsold stock counts for an item the market screen leaves out too: too much of it
    # listed may be why. Without a candidate, its row says how many a copy makes.
    unknown_cuts = {t: surplus[t] for t in unknown if t in surplus}
    copy = {r.type_id: _units_per_copy(r, standing) for r in rows if r.type_id in unknown_cuts}
    # An item built less for unsold stock isn't grown back by a change while the
    # stock is unsold: the ideal plan's market for it only has the surplus taken off.
    aims = {}
    for c in target.candidates.chosen:
        if n := target.allocation.steps.get(c.type_id, 0):
            t = c.type_id
            # The ideal may use another decryptor: as near its units in this plan's copies.
            n = max(1, _steps(n * c.units_per_step, step[t]))
            aims[t] = min(n, current.get(t, 0)) if t in cut_to else n
    allocation, changes = limited_changes(
        current,
        aims,
        found.chosen,
        limits(settings),
        settings.weekly.max_changes,
        protected=cut_to,
    )
    units = {t: n * step[t] for t, n in allocation.steps.items()}
    for t in unknown:
        units[t] = usual[t]
        if t in unknown_cuts:
            units[t] = _steps(max(0, usual[t] - surplus[t]), copy.get(t, 1)) * copy.get(t, 1)
    changed = {c.type_id for c in changes}
    # Under half a copy isn't rounded up to a whole one: it stays as it is, and dropping
    # it is left to the changes.
    for t in usual:
        if t in by_id and t not in changed and t not in cut_to and usual[t] * 2 < step[t]:
            units[t] = usual[t]
    cuts = {t: surplus[t] for t in cut_to if t not in changed}
    usual_record = {t: max(1, _steps(usual[t], step[t])) * step[t] for t in cuts}
    cuts |= unknown_cuts
    usual_record |= {t: usual[t] for t in unknown_cuts}
    restored = tuple(
        t for t in settings.weekly.usual_units if t in usual and t not in cuts and t not in changed
    )
    rounded = tuple(
        t
        for t in usual
        if t in by_id
        and t not in changed
        and t not in cuts
        and t not in restored
        and units.get(t) != usual[t]
    )
    planned: PlannedProject | None = None
    schedule: PlanSchedule | None = None
    problem = ""
    result = Changes(
        standing,
        target,
        found,
        allocation,
        changes,
        units,
        tuple(t for t in unknown if t not in unknown_cuts),
        None,
        None,
        False,
        "",
        rounded,
        usual,
        cuts,
        restored,
        usual_record,
    )
    now = sorted((i.type_id, i.units, i.decryptor) for i in standing.items)
    after = sorted((i.type_id, i.units, i.decryptor) for i in result.items())
    pending = (
        now != after
        or usual_record != settings.weekly.usual_units
        or _inputs_pending(state, settings, standing, result.items())
    )
    result = replace(result, pending=pending)
    items = result.items()
    if items:
        try:
            planned = _plan(state, settings, items)
            if planned is not None:
                days = sell_days(planned, state.prices, settings.market.market_share)
                schedule = schedule_plan(planned, settings.slots, days)
                problem, _ = overrun(schedule, settings)
        except (TooManyJobs, PlanError) as exc:
            problem = str(exc)
    fits = schedule is not None and not problem
    return replace(result, planned=planned, schedule=schedule, fits=fits, problem=problem)


# -- health of the standing plan ----------------------------------------------------


@dataclass(frozen=True)
class ItemHealth:
    type_id: int
    units: int  # per cycle in the standing plan
    health: Health
    signals: MarketSignals | None
    share: Decimal | None  # of the item's sales over a cycle
    # Your own orders, sales and hangars: None when no character is logged in.
    sales: OwnSales | None = None
    weeks_unsold: Decimal | None = None
    surplus: int | None = None  # unsold units beyond the normal weeks of output


def standing_health(
    state: AppState, settings: Settings, rows: Iterable[Row], standing: Project
) -> list[ItemHealth]:
    """Each standing item's market health, worst first, at its usual size."""
    items = usual_items(settings, standing)
    wanted = {i.type_id for i in items}
    rows = [r for r in rows if r.type_id in wanted]
    signals = state.market_signals(settings, rows)
    sizes = state.weekly_sizes if sizes_current(state) else {}
    cycle = settings.slots.cycle_days
    sales = state.own_sales(settings, wanted)
    order = {Status.ROTATE: 0, Status.WATCH: 1, Status.OK: 2}
    out = []
    normal = settings.weekly.normal_unsold_weeks
    for item in items:
        sig = signals.get(item.type_id)
        size = sizes.get(item.type_id)
        mine = None if sales is None else sales.get(item.type_id, OwnSales())
        per_week = Decimal(item.units) * 7 / cycle
        unsold = mine.weeks_unsold(per_week) if mine else None
        out.append(
            ItemHealth(
                item.type_id,
                item.units,
                health(sig, size.profit if size else None, unsold),
                sig,
                Decimal(item.units) / (sig.units_per_day * cycle) if sig else None,
                mine,
                unsold,
                mine.surplus(per_week, normal) if mine else None,
            )
        )
    return sorted(out, key=lambda h: (order[h.health.status], -h.units))
