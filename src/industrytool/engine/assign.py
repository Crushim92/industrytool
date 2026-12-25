"""Give each job of the routine to one of your characters.

The planner pools every character's slots and plans on the best skill level
any of them has. In the game each job is installed by one character, on that
character's own slots and skills. This module splits the routine's jobs
(engine.routine) between the characters without changing the plan: it is a
display layer, and the plan's numbers stay as they are.

The rules, in order, so a result can be explained:

1. Invention jobs are given out first, then everything else; within each,
   jobs go in the order they start in the cycle. Invention goes first so the
   best inventors' science slots aren't taken by copy jobs.
2. A character can take a job only with the skills its blueprint requires
   (when known) and a slot of its kind free for the whole job.
3. Among those who can: for invention, the best chance first (encryption and
   datacore skills); then a character already working at the job's facility,
   then one with no jobs yet, then anyone; then the characters' order (fill
   the first character before the next, so fewer characters need logins).

Slots are tracked over one repeating cycle: the routine repeats every cycle,
so a job that runs past the cycle's end takes its slot at the start of the
cycle too (last cycle's copy of it is still running). A job longer than the
cycle keeps a whole slot for each full cycle it runs, plus part of another.
Each character's slots of a kind are "lanes"; a job takes the first lane it
fits in. A job no character can take is reported with the reason.

Pure: characters and jobs in, assignment out.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from industrytool.engine.schedule import SlotKind
from industrytool.engine.types import SkillRequirement

_ORDER = {SlotKind.REACTION: 0, SlotKind.SCIENCE: 1, SlotKind.MANUFACTURING: 2}


@dataclass(frozen=True)
class CharacterSkills:
    """A character as the assignment sees it: its slots and its skills."""

    character_id: int
    name: str
    slots: Mapping[SlotKind, int]
    levels: Mapping[int, int]  # skill type id -> the level the character can use


@dataclass(frozen=True)
class ChanceSkills:
    """What an invention job's chance depends on, to rank characters by it.

    chance = base x (1 + encryption / encryption_divisor + (datacore 1 + 2) /
    datacore_divisor) x decryptor (engine.formulas.invention_chance). Only the
    skill factor differs between characters, so a character's chance is the
    plan's scaled by the ratio of factors.
    """

    encryption: int | None  # skill type id
    datacores: tuple[int, ...]  # the two science skills
    planned_chance: Decimal  # the plan's chance, on the skills the planner used
    planned_factor: Decimal  # the skill factor of the planner's levels
    encryption_divisor: Decimal
    datacore_divisor: Decimal

    def factor(self, levels: Mapping[int, int]) -> Decimal:
        encryption = levels.get(self.encryption, 0) if self.encryption is not None else 0
        datacores = sum(levels.get(s, 0) for s in self.datacores[:2])
        return (
            1
            + Decimal(encryption) / self.encryption_divisor
            + Decimal(datacores) / self.datacore_divisor
        )

    def chance(self, levels: Mapping[int, int]) -> Decimal:
        """The chance with these levels instead of the planner's."""
        factor = self.factor(levels)
        if not self.planned_factor or factor == self.planned_factor:
            return self.planned_chance  # exactly, without rounding through the ratio
        return min(Decimal(1), self.planned_chance * factor / self.planned_factor)


@dataclass(frozen=True)
class JobToAssign:
    day: int  # of the cycle, 1 = the first
    key: str  # unique within the cycle
    kind: SlotKind
    label: str
    runs: int | None
    start: Decimal  # seconds from the start of the cycle
    seconds: Decimal
    site: str  # the facility
    detail: str = ""  # the blueprint, copy or decryptor to use
    required: tuple[SkillRequirement, ...] | None = None  # None: not known, anyone can
    chance: ChanceSkills | None = None  # invention jobs
    age: int = 0  # cycles since its batch was released (engine.routine.RoutineLine)


class Reason(StrEnum):
    NO_SKILLS = "no character has the skills"
    NO_SLOT = "no free slot"


@dataclass(frozen=True)
class Given:
    job: JobToAssign
    character_id: int
    chance: Decimal | None = None  # the character's invention chance


@dataclass(frozen=True)
class NotGiven:
    job: JobToAssign
    reason: Reason


@dataclass(frozen=True)
class Line:
    """Jobs of one day alike enough to install together."""

    kind: SlotKind
    label: str
    site: str
    detail: str
    jobs: int
    runs_per_job: tuple[int, ...]
    chance: Decimal | None = None  # invention: the lowest chance among these jobs
    planned_chance: Decimal | None = None
    age: int = 0  # cycles since its batch was released


@dataclass(frozen=True)
class Day:
    day: int
    lines: tuple[Line, ...]


@dataclass(frozen=True)
class CharacterJobs:
    character: CharacterSkills
    days: tuple[Day, ...]
    sites: tuple[str, ...]

    def jobs(self, kind: SlotKind) -> int:
        return sum(line.jobs for day in self.days for line in day.lines if line.kind == kind)


@dataclass(frozen=True)
class Assignment:
    characters: tuple[CharacterSkills, ...]
    given: tuple[Given, ...]
    not_given: tuple[NotGiven, ...]

    def jobs(self, kind: SlotKind) -> int:
        """Jobs of this kind given to a character."""
        return sum(1 for g in self.given if g.job.kind == kind)

    def slots(self, kind: SlotKind) -> int:
        """Every character's slots of this kind."""
        return sum(c.slots.get(kind, 0) for c in self.characters)

    def by_character(self) -> tuple[CharacterJobs, ...]:
        """Each character's jobs per day, in the characters' order (idle ones too)."""
        mine: dict[int, list[Given]] = defaultdict(list)
        for g in self.given:
            mine[g.character_id].append(g)
        return tuple(
            CharacterJobs(
                c,
                _days(mine[c.character_id]),
                tuple(sorted({g.job.site for g in mine[c.character_id]})),
            )
            for c in self.characters
        )

    def unfit_days(self) -> tuple[tuple[Day, Reason], ...]:
        """The jobs nobody could take, per reason and day."""
        by_reason: dict[Reason, list[Given]] = defaultdict(list)
        for n in self.not_given:
            by_reason[n.reason].append(Given(n.job, 0))
        return tuple((day, reason) for reason in Reason for day in _days(by_reason.get(reason, [])))


def assign(
    jobs: Iterable[JobToAssign], characters: Sequence[CharacterSkills], cycle: Decimal
) -> Assignment:
    """Give each job to a character, following the module's rules."""
    if cycle <= 0:
        raise ValueError("the cycle must be longer than zero")
    lanes = {
        (c.character_id, kind): [_Lane() for _ in range(count)]
        for c in characters
        for kind, count in c.slots.items()
    }
    sites: dict[int, set[str]] = {c.character_id: set() for c in characters}
    given: list[Given] = []
    not_given: list[NotGiven] = []
    for job in sorted(jobs, key=_job_order):
        able = [(i, c) for i, c in enumerate(characters) if _has_skills(c, job.required)]
        if not able:
            not_given.append(NotGiven(job, Reason.NO_SKILLS))
            continue
        for _, c in sorted(able, key=lambda ic: _rank(job, ic[1], ic[0], sites)):
            if _take(lanes.get((c.character_id, job.kind), []), job, cycle):
                sites[c.character_id].add(job.site)
                chance = job.chance.chance(c.levels) if job.chance else None
                given.append(Given(job, c.character_id, chance))
                break
        else:
            not_given.append(NotGiven(job, Reason.NO_SLOT))
    return Assignment(tuple(characters), tuple(given), tuple(not_given))


def _job_order(job: JobToAssign) -> tuple[int, Decimal, int, str]:
    return (0 if job.chance else 1, job.start, _ORDER[job.kind], job.key)


def _has_skills(c: CharacterSkills, required: tuple[SkillRequirement, ...] | None) -> bool:
    return all(c.levels.get(r.skill_id, 0) >= r.level for r in required or ())


def _rank(
    job: JobToAssign, c: CharacterSkills, index: int, sites: Mapping[int, set[str]]
) -> tuple[Decimal, int, int]:
    """Lower is better: invention skill, then staying at one facility, then order."""
    skill = -job.chance.factor(c.levels) if job.chance else Decimal(0)
    mine = sites[c.character_id]
    site = 0 if job.site in mine else 1 if not mine else 2
    return (skill, site, index)


class _Lane:
    """One slot over one cycle: the stretches of it in use, as [start, end) seconds."""

    def __init__(self) -> None:
        self.used: list[tuple[Decimal, Decimal]] = []

    def fits(self, stretches: Sequence[tuple[Decimal, Decimal]]) -> bool:
        return not any(a < d and c < b for a, b in stretches for c, d in self.used)


def _take(lanes: Sequence[_Lane], job: JobToAssign, cycle: Decimal) -> bool:
    """Put ``job`` on free lanes (first fit); False, and nothing taken, if it can't go."""
    whole, rest = divmod(job.seconds, cycle)
    stretches = _stretches(job.start % cycle, rest, cycle)
    part = next((lane for lane in lanes if stretches and lane.fits(stretches)), None)
    empty = [lane for lane in lanes if not lane.used and lane is not part]
    if (stretches and part is None) or len(empty) < whole:
        return False
    for lane in empty[: int(whole)]:
        lane.used.append((Decimal(0), cycle))
    if part is not None:
        part.used.extend(stretches)
    return True


def _stretches(start: Decimal, seconds: Decimal, cycle: Decimal) -> list[tuple[Decimal, Decimal]]:
    """[start, start + seconds) on a cycle: one stretch, or two where it wraps round."""
    if seconds <= 0:
        return []
    end = start + seconds
    if end <= cycle:
        return [(start, end)]
    return [(start, cycle), (Decimal(0), end - cycle)]


def _days(given: Iterable[Given]) -> tuple[Day, ...]:
    """Jobs grouped by day, then by what, where and how they are installed."""
    groups: dict[int, dict[tuple[SlotKind, int, str, str, str], list[Given]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for g in given:
        j = g.job
        groups[j.day][(j.kind, -j.age, j.label, j.site, j.detail)].append(g)
    return tuple(
        Day(
            day,
            tuple(
                _line(key, alike)
                for key, alike in sorted(
                    lines.items(), key=lambda kv: (_ORDER[kv[0][0]], kv[0][1], kv[0][2])
                )
            ),
        )
        for day, lines in sorted(groups.items())
    )


def _line(key: tuple[SlotKind, int, str, str, str], alike: Sequence[Given]) -> Line:
    kind, minus_age, label, site, detail = key
    chances = [g.chance for g in alike if g.chance is not None]
    planned = alike[0].job.chance
    return Line(
        kind=kind,
        label=label,
        site=site,
        detail=detail,
        jobs=len(alike),
        runs_per_job=tuple(sorted((g.job.runs for g in alike if g.job.runs), reverse=True)),
        chance=min(chances) if chances else None,
        planned_chance=planned.planned_chance if planned else None,
        age=-minus_age,
    )
