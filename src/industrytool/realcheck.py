"""Did a code change make the weekly plan worse? A check against your real data.

    python -m industrytool.realcheck --save   freeze the data, save today's results
    python -m industrytool.realcheck          run the current code on the frozen data

Saving copies the app database (without the login tokens) and the static data to
``data/check/saved``, so later differences come from the code, not from new prices.
Each run works on its own copy, with the clock at the time of saving; settings can't be
saved and no network call can be made.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import time
import warnings
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, closing, contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, tzinfo
from decimal import Decimal
from enum import Enum
from pathlib import Path
from unittest.mock import patch

from industrytool.catalog.scheduling import plan_routine
from industrytool.config import Config, load_config
from industrytool.engine.schedule import SlotKind
from industrytool.store import owner_only
from industrytool.web import weekly
from industrytool.web.app import create_app
from industrytool.web.state import AppState

DATABASE = "app.sqlite3"
SDE = "sde.sqlite3"
BASELINE = "baseline.json"


class CheckError(RuntimeError):
    """The check can't run (nothing saved, no prices, ...)."""


# -- what is compared ----------------------------------------------------------------


class Worse(Enum):
    """Which way a number may not move."""

    LOWER = "down"
    HIGHER = "up"
    EITHER = "either way"


@dataclass(frozen=True)
class Metric:
    label: str
    worse: Worse
    limit: Decimal  # share of the saved number; for ``points``, the plain difference
    show: Callable[[Decimal], str]
    points: bool = False


def _isk(value: Decimal) -> str:
    return f"{value:,.2f}"


def _days(value: Decimal) -> str:
    return f"{value:.1f} days"


def _share(value: Decimal) -> str:
    return f"{value:.1%}"


METRICS: dict[str, Metric] = {
    "suggested_profit": Metric("Suggested plan, profit", Worse.LOWER, Decimal("0.01"), _isk),
    "suggested_peak": Metric("Suggested plan, peak ISK", Worse.HIGHER, Decimal("0.05"), _isk),
    "ideal_profit": Metric("Ideal plan next to yours, profit", Worse.LOWER, Decimal("0.01"), _isk),
    "changes_profit": Metric("Your plan with changes, profit", Worse.LOWER, Decimal("0.01"), _isk),
    "standing_profit": Metric("Your plan, profit", Worse.LOWER, Decimal("0.01"), _isk),
    "standing_batch": Metric("Your plan, batch time", Worse.HIGHER, Decimal("0.05"), _days),
    **{
        f"slots_{kind.value}": Metric(
            f"{kind.value.capitalize()} slot use", Worse.EITHER, Decimal("0.05"), _share, True
        )
        for kind in SlotKind
    },
}

# Most seconds a page may take. The weekly page works out the whole suggestion.
PAGES = {
    "/": 2.0,
    "/weekly": 8.0,
    "/week": 2.0,
    "/routine": 2.0,
    "/routine?view=characters": 2.0,
    "/plan": 2.0,
    "/results": 2.0,
    "/lines": 2.0,
    "/stock": 2.0,
    "/characters": 2.0,
    "/settings": 2.0,
    "/data": 2.0,
}


@dataclass
class Measured:
    saved_at: str  # the clock of the run (ISO), the time the data was frozen
    fits: bool  # the suggested plan fits the slots and the ISK
    numbers: dict[str, str] = field(default_factory=dict)  # METRICS key -> Decimal
    items: dict[str, int] = field(default_factory=dict)  # suggested item -> units
    pages: dict[str, float | None] = field(default_factory=dict)  # seconds; None: an error


@dataclass(frozen=True)
class Line:
    label: str
    before: str
    after: str
    limit: str
    ok: bool
    note: str = ""


def compare(before: Measured, after: Measured) -> list[Line]:
    lines = [
        Line(
            "Suggested plan fits",
            "yes" if before.fits else "no",
            "yes" if after.fits else "no",
            "must still fit",
            after.fits or not before.fits,
        )
    ]
    for key, metric in METRICS.items():
        old, new = before.numbers.get(key), after.numbers.get(key)
        if old is not None or new is not None:
            lines.append(_compare(metric, *(None if v is None else Decimal(v) for v in (old, new))))
    for path, seconds in after.pages.items():
        was, limit = before.pages.get(path), PAGES[path]
        lines.append(
            Line(
                f"Page {path}",
                "-" if was is None else f"{was:.2f} s",
                "error" if seconds is None else f"{seconds:.2f} s",
                f"{limit:g} s",
                seconds is not None and seconds <= limit,
            )
        )
    return lines


def _compare(metric: Metric, old: Decimal | None, new: Decimal | None) -> Line:
    size = f"{(metric.limit * 100).normalize():f}"
    limit = f"±{size} points" if metric.points else f"{metric.worse.value} {size}%"
    before = "-" if old is None else metric.show(old)
    after = "-" if new is None else metric.show(new)
    if old is None or new is None:  # not saved then (nothing to compare), or gone now
        return Line(metric.label, before, after, limit, new is not None)
    change = new - old
    if not metric.points and old:
        change /= abs(old)
    ok = not (
        (metric.worse is not Worse.HIGHER and change < -metric.limit)
        or (metric.worse is not Worse.LOWER and change > metric.limit)
    )
    unit = " points" if metric.points else "%"
    note = f"{change * 100:+.2f}{unit}" if change and (old or metric.points) else ""
    return Line(metric.label, before, after, limit, ok, note)


def item_changes(before: Measured, after: Measured) -> list[str]:
    """Suggested items added, dropped or resized: worth a look, not a failure."""
    out = []
    for name in sorted(before.items.keys() | after.items.keys()):
        old, new = before.items.get(name, 0), after.items.get(name, 0)
        if old != new:
            out.append(f"{name}: {old:,} -> {new:,}")
    return out


def report(lines: Sequence[Line]) -> str:
    rows = [("", "Before", "After", "Limit", "Result")]
    rows += [
        (x.label, x.before, x.after, x.limit, ("ok" if x.ok else "FAIL") + f"  {x.note}".rstrip())
        for x in lines
    ]
    width = [max(len(row[i]) for row in rows) for i in range(4)]
    return "\n".join(
        f"{a:<{width[0]}}  {b:>{width[1]}}  {c:>{width[2]}}  {d:<{width[3]}}  {e}".rstrip()
        for a, b, c, d, e in rows
    )


# -- freezing the data ----------------------------------------------------------------


def freeze(config: Config, folder: Path) -> None:
    """Copy the database, without login tokens, and the static data into ``folder``."""
    source = config.storage.database_path
    static = config.storage.sde_dir / SDE
    for path in (source, static):
        if not path.exists():
            raise CheckError(f"{path} not found: run the app and load data first")
    target = folder / DATABASE
    owner_only(target)
    # The tokens are blanked in memory, so they never reach the copy's file.
    with (
        closing(sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)) as live,
        closing(sqlite3.connect(":memory:", isolation_level=None)) as memory,
    ):
        live.backup(memory)
        memory.execute("UPDATE characters SET refresh_token = ''")
        memory.execute("VACUUM INTO ?", (str(target),))
    shutil.copyfile(static, folder / SDE)


# -- measuring ------------------------------------------------------------------------


def _clock(at: datetime) -> type[datetime]:
    class Frozen(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:  # type: ignore[override]
            return at.astimezone(tz)

    return Frozen


def _refuse(what: str) -> Callable[..., None]:
    def refuse(*args: object, **kwargs: object) -> None:
        raise CheckError(f"the check must not {what}")

    return refuse


@contextmanager
def _sealed(at: datetime) -> Iterator[None]:
    """The clock stopped at ``at``; no network calls, saved settings or background jobs."""
    with ExitStack() as stack:
        for module in ("state", "weekly", "app"):
            stack.enter_context(patch(f"industrytool.web.{module}.datetime", _clock(at)))
        for name in ("create_connection", "getaddrinfo"):
            stack.enter_context(patch.object(socket, name, _refuse("use the network")))
        stack.enter_context(patch.object(AppState, "save_settings", _refuse("save settings")))
        # Pages start background jobs (the Characters page reads a new character): they
        # would outlive the run and slow the pages being timed.
        stack.enter_context(patch.object(AppState, "_run", lambda *args: False))
        yield


def measure(config: Config, folder: Path, at: datetime) -> Measured:
    """Run the current code on a throwaway copy of the data frozen in ``folder``."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # Starlette's advice about its test client
        from fastapi.testclient import TestClient

    with tempfile.TemporaryDirectory(dir=folder.parent, prefix="run-") as work, _sealed(at):
        database = Path(work) / DATABASE
        owner_only(database)
        shutil.copyfile(folder / DATABASE, database)
        storage = config.storage.model_copy(update={"database_path": database, "sde_dir": folder})
        app = create_app(
            config.model_copy(update={"storage": storage}),
            start_background=False,
        )
        state: AppState = app.state.app_state
        if state.static is None or state.prices is None:
            raise CheckError("no usable static data or prices in the frozen copy: save it again")
        state._evaluate_all()
        weekly._size_all(state)
        found = _measure_plans(state, at)
        client = TestClient(app, base_url="http://localhost", raise_server_exceptions=False)
        for path, limit in PAGES.items():

            def load(path: str = path) -> float | None:
                start = time.perf_counter()
                ok = client.get(path).status_code == 200
                return time.perf_counter() - start if ok else None

            seconds = load()
            if seconds is not None and seconds > limit:  # once more: the computer may be busy
                again = load()
                seconds = None if again is None else min(seconds, again)
            found.pages[path] = seconds
        return found


def _measure_plans(state: AppState, at: datetime) -> Measured:
    settings = state.settings
    suggestion = weekly.suggest(state, settings, state.results.rows)
    found = Measured(at.isoformat(), suggestion.fits)
    numbers: dict[str, Decimal | None] = {}
    if suggestion.planned is not None and suggestion.schedule is not None:
        numbers["suggested_profit"] = suggestion.planned.profit_cash
        numbers["suggested_peak"] = suggestion.schedule.peak_capital
        for kind, load in suggestion.schedule.steady.load.items():
            numbers[f"slots_{kind.value}"] = load
    assert state.static is not None
    for item in suggestion.items():
        info = state.static.item(item.type_id)
        found.items[info.name if info else str(item.type_id)] = item.units
    project_id = settings.weekly.standing_project
    standing = state.projects().get(project_id) if project_id else None
    if standing is not None and standing.items:
        # As the Daily jobs page plans it: a running cycle, its stock used up.
        planned = state.plan(standing, use_stock=False)
        if planned is not None:
            numbers["standing_profit"] = planned.profit_cash
            numbers["standing_batch"] = plan_routine(planned, settings.slots).batch_days
        # As the Weekly plan page works it out once you have a plan.
        changes = weekly.standing_changes(state, settings, state.results.rows, standing)
        if changes.target.planned is not None:
            numbers["ideal_profit"] = changes.target.planned.profit_cash
        if changes.planned is not None:
            numbers["changes_profit"] = changes.planned.profit_cash
    found.numbers = {k: str(v) for k, v in numbers.items() if v is not None}
    return found


# -- saving and checking ----------------------------------------------------------------


def save(config: Config, folder: Path, at: datetime) -> Measured:
    """Freeze today's data and save its results, replacing the last ones once done."""
    owner_only(folder / "new" / DATABASE)  # makes both folders private
    folder.chmod(0o700)
    new, saved = folder / "new", folder / "saved"
    for name in (DATABASE, SDE, BASELINE):  # left by a save that was stopped
        (new / name).unlink(missing_ok=True)
    freeze(config, new)
    result = measure(config, new, at)
    broken = [path for path, seconds in result.pages.items() if seconds is None]
    if broken:
        raise CheckError(f"not saved: these pages fail: {', '.join(broken)}")
    (new / BASELINE).write_text(json.dumps(asdict(result), indent=1), encoding="utf-8")
    if saved.exists():
        shutil.rmtree(saved)
    os.replace(new, saved)
    return result


def check(config: Config, folder: Path) -> tuple[Measured, Measured]:
    """The saved results, and the current code's on the same data."""
    saved = folder / "saved"
    if not (saved / BASELINE).exists():
        raise CheckError("nothing saved to compare with: run `make check-real-save` first")
    before = Measured(**json.loads((saved / BASELINE).read_text(encoding="utf-8")))
    return before, measure(config, saved, datetime.fromisoformat(before.saved_at))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m industrytool.realcheck")
    parser.add_argument("--config", type=Path, default=Path("config/config.yaml"))
    parser.add_argument("--save", action="store_true", help="save today's data and results")
    args = parser.parse_args(argv)
    if not args.config.exists():
        print(f"{args.config} not found", file=sys.stderr)
        return 2
    config = load_config(args.config)
    folder = config.storage.database_path.parent / "check"
    print("Working out the weekly plan; this takes about a minute.", flush=True)
    try:
        if args.save:
            before = after = save(config, folder, datetime.now().astimezone())
        else:
            before, after = check(config, folder)
    except CheckError as exc:
        print(exc, file=sys.stderr)
        return 2
    lines = compare(before, after)
    print(f"Data from {before.saved_at[:16].replace('T', ' ')}\n\n{report(lines)}")
    changes = item_changes(before, after)
    if changes:
        print("\nSuggested items that changed (units per cycle):\n  " + "\n  ".join(changes))
    failed = sum(not x.ok for x in lines)
    if args.save:
        print("\nSaved. Compare a code change with it: make check-real")
    elif failed:
        print(f"\n{failed} worse than allowed. If that's intended: make check-real-save")
    else:
        print("\nNothing got worse.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
