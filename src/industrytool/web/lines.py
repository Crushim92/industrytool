"""Production lines: suggested groups of items that share components and reactions.

Items come from the item table, as for the weekly plan (profitable, market
history known, within the "Build only" filter). Each line gets its own ISK
(``isk``, say a third of the weekly capital, so lines can run side by side).
Each item is sized to what its market takes in a cycle (the market share
setting), at most the per-item share of the line's ISK. Lines are grown from
those (engine.lines), then each is checked with the real planner, building
its components and reactions, and the scheduler; one that doesn't fit is cut
back once, and items cut to nothing are dropped.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from decimal import Decimal

from industrytool.catalog.lines import Intermediates
from industrytool.catalog.planning import BEST, PlannedProject, ProjectItem
from industrytool.catalog.scheduling import PlanSchedule, TooManyJobs, schedule_plan, sell_days
from industrytool.catalog.settings import Settings
from industrytool.engine.lines import Line, LineCandidate, LineRules, grow_lines
from industrytool.engine.plan import PlanError
from industrytool.store.project_store import Project
from industrytool.web.state import AppState, Row
from industrytool.web.weekly import MARGIN, Candidates, candidates, overrun


@dataclass(frozen=True)
class CheckedLine:
    line: Line
    units: dict[int, int]  # item -> units per cycle, after any cut
    reactions: tuple[int, ...]  # reaction products the line makes
    components: tuple[int, ...]  # components the line makes
    bought: tuple[int, ...] = ()  # buildable inputs it buys: fuel blocks, maybe intermediates
    planned: PlannedProject | None = None
    schedule: PlanSchedule | None = None
    cut: Decimal = Decimal(1)  # share of the first sizes kept to fit
    problem: str = ""  # why it doesn't fit, if it doesn't
    # Item -> decryptor to plan it with (invented items: the one its whole copies fit).
    decryptors: dict[int, str] = field(default_factory=dict)

    @property
    def fits(self) -> bool:
        return self.schedule is not None and not self.problem

    def project(self, name: str) -> Project:
        """The line as a project: its items, always building its intermediates."""
        items = [
            ProjectItem(t, n, self.decryptors.get(t, BEST)) for t, n in self.units.items() if n > 0
        ]
        return Project(
            0,
            name,
            items,
            sites=[],
            confidence=Decimal(0),
            always_build=sorted(self.line.intermediates),
            always_buy=list(self.bought),
        )


@dataclass(frozen=True)
class Suggestions:
    lines: tuple[CheckedLine, ...]
    found: Candidates
    isk: Decimal  # ISK per line
    composites_only: bool


def line_candidates(
    found: Candidates, settings: Settings, intermediates: Intermediates
) -> tuple[list[LineCandidate], dict[int, int]]:
    """Each weekly candidate at its full weekly size, with what a line builds for it.

    ``settings.weekly.capital`` is the line's ISK.
    """
    item_cap = settings.weekly.capital * settings.weekly.max_item_share
    result: list[LineCandidate] = []
    units: dict[int, int] = {}
    for c in found.chosen:
        steps = c.max_steps
        if c.capital > 0:
            steps = int(min(Decimal(steps), item_cap / c.capital))  # compare before int()
        if steps < 1:
            continue
        units[c.type_id] = steps * c.units_per_step
        result.append(
            LineCandidate(
                c.type_id,
                c.profit * steps,
                c.capital * steps,
                intermediates.made_for(c.type_id),
            )
        )
    return result, units


def suggest_lines(
    state: AppState,
    settings: Settings,
    rows: Iterable[Row],
    *,
    isk: Decimal,
    composites_only: bool = False,
) -> Suggestions | None:
    """Lines of at most ``isk`` tied up each, checked."""
    static = state.static
    if static is None:
        return None
    line_settings = settings.model_copy(deep=True)
    line_settings.weekly.capital = isk
    found = candidates(rows, line_settings)
    intermediates = Intermediates(static, composites_only=composites_only)
    pool, units = line_candidates(found, line_settings, intermediates)
    lines = grow_lines(pool, LineRules(capital=isk))
    checked = tuple(
        check_line(
            state, line_settings, line, {t: units[t] for t in line.items}, intermediates, found
        )
        for line in lines
    )
    return Suggestions(checked, found, isk, composites_only)


def check_line(
    state: AppState,
    settings: Settings,
    line: Line,
    units: dict[int, int],
    intermediates: Intermediates,
    found: Candidates | None = None,
) -> CheckedLine:
    """Plan and schedule ``line`` at ``units``; cut it back once if it doesn't fit."""
    types = state.static.types if state.static else {}

    def name(t: int) -> str:
        info = types.get(t)
        return info.item.name if info else str(t)

    made = sorted(line.intermediates, key=name)
    reactions = tuple(t for t in made if intermediates.is_reaction(t))
    components = tuple(t for t in made if not intermediates.is_reaction(t))
    bought = tuple(
        sorted({b for t in line.items for b in intermediates.bought_for(t)} - line.intermediates)
    )
    step = {c.type_id: c.units_per_step for c in found.chosen} if found else {}
    decryptors = {t: found.decryptor(t) for t in units} if found else {}
    kept = Decimal(1)
    current = dict(units)
    while True:
        line_now = CheckedLine(line, current, reactions, components, bought, decryptors=decryptors)
        checked, fitting = _check(state, settings, line_now)
        checked = replace(checked, cut=kept)
        if checked.fits or kept < 1 or fitting <= 0:
            return checked  # fits, or already cut once
        kept = fitting * MARGIN
        # Cut in whole steps, so invented items keep using whole copies.
        cut = {t: int(n // step.get(t, 1) * kept) * step.get(t, 1) for t, n in units.items()}
        current = {t: n for t, n in cut.items() if n > 0}
        if not current:
            return checked


def _check(state: AppState, settings: Settings, line: CheckedLine) -> tuple[CheckedLine, Decimal]:
    """``line`` with its plan and schedule, and the share of it that would fit."""
    try:
        planned = state.plan(line.project("Line"))
        if planned is None:
            return replace(line, problem="no prices loaded"), Decimal(0)
        days = sell_days(planned, state.prices, settings.market.market_share)
        schedule = schedule_plan(planned, settings.slots, days)
    except TooManyJobs as exc:
        return replace(line, problem=str(exc)), Decimal(exc.limit) / exc.jobs
    except PlanError as exc:
        return replace(line, problem=str(exc)), Decimal(0)
    problem, share = overrun(schedule, settings)
    return replace(line, planned=planned, schedule=schedule, problem=problem), share
