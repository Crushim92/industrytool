"""The real-data check, on made-up data."""

from __future__ import annotations

import socket
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal as D
from pathlib import Path

import pytest

from industrytool import realcheck
from industrytool.config import Config
from industrytool.realcheck import CheckError, Measured, compare, item_changes, report
from industrytool.store import connect
from industrytool.store.character_store import CharacterStore
from industrytool.web.state import AppState
from tests import sde_fixture as fx
from tests.test_catalog import PRICES
from tests.test_web import make_client

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)


def measured(**numbers: str) -> Measured:
    return Measured(NOW.isoformat(), True, dict(numbers))


def failed(before: Measured, after: Measured) -> list[str]:
    return [line.label for line in compare(before, after) if not line.ok]


@pytest.mark.parametrize(
    ("key", "after", "ok"),
    [
        ("suggested_profit", "990", True),  # down exactly 1%
        ("suggested_profit", "989", False),
        ("suggested_profit", "5000", True),  # more profit is never worse
        ("standing_batch", "1050", True),
        ("standing_batch", "1051", False),
        ("standing_batch", "1", True),
        ("suggested_peak", "1051", False),
    ],
)
def test_a_number_fails_only_past_its_limit(key: str, after: str, ok: bool) -> None:
    assert (failed(measured(**{key: "1000"}), measured(**{key: after})) == []) is ok


def test_slot_use_is_compared_in_points_both_ways() -> None:
    before = measured(slots_science="0.513")
    assert failed(before, measured(slots_science="0.55")) == []
    assert failed(before, measured(slots_science="0.57")) == ["Science slot use"]
    assert failed(before, measured(slots_science="0.45")) == ["Science slot use"]


def test_a_loss_getting_bigger_is_worse() -> None:
    before = measured(standing_profit="-100")
    assert failed(before, measured(standing_profit="-110")) == ["Your plan, profit"]
    assert failed(before, measured(standing_profit="-90")) == []


def test_a_number_that_disappears_fails_and_a_new_one_does_not() -> None:
    assert failed(measured(standing_profit="1"), measured()) == ["Your plan, profit"]
    assert failed(measured(), measured(standing_profit="1")) == []


def test_a_plan_that_no_longer_fits_fails() -> None:
    fits, over = measured(), replace(measured(), fits=False)
    assert failed(fits, over) == ["Suggested plan fits"]
    assert failed(over, over) == []


def test_slow_and_broken_pages_fail() -> None:
    before = replace(measured(), pages={"/": 0.1, "/weekly": 5.0, "/data": 0.1})
    after = replace(measured(), pages={"/": 2.5, "/weekly": 7.9, "/data": None})
    assert failed(before, after) == ["Page /", "Page /data"]


def test_the_report_shows_full_isk_and_item_changes() -> None:
    before = replace(measured(suggested_profit="4487122141.34"), items={"A": 10, "B": 5})
    after = replace(measured(suggested_profit="4391000000"), items={"A": 12, "C": 1})
    shown = report(compare(before, after))
    assert "4,487,122,141.34" in shown and "4,391,000,000.00" in shown
    assert "FAIL  -2.14%" in shown
    assert item_changes(before, after) == ["A: 10 -> 12", "B: 5 -> 0", "C: 0 -> 1"]


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    """A made-up app with prices, a standing plan and a logged-in character."""
    client = make_client(tmp_path)
    state: AppState = client.app.state.app_state  # type: ignore[attr-defined]
    prices = replace(PRICES, units_per_day={fx.MOD_T2: D(50), fx.SHIP: D(20)})
    monkeypatch.setattr(AppState, "load_prices", lambda self: setattr(self, "prices", prices))
    project = state.projects().create("Weekly")
    state.projects().add(project, [(fx.SHIP, 5)])
    settings = state.settings.model_copy(deep=True)
    settings.weekly.min_profit_per_week = D(0)
    settings.weekly.standing_project = project.project_id
    state.save_settings(settings)
    CharacterStore(connect(state.db_path)).save(1, "Pilot", "owner", [], "secret-token")
    return state.config


def test_save_then_check_finds_nothing_worse(config: Config, tmp_path: Path) -> None:
    folder = tmp_path / "check"
    live = config.storage.database_path
    saved = realcheck.save(config, folder, NOW)
    assert saved.items and {"suggested_profit", "standing_profit"} <= saved.numbers.keys()
    assert set(saved.pages) == set(realcheck.PAGES)
    before, after = realcheck.check(config, folder)
    assert after.numbers == before.numbers == saved.numbers
    assert failed(before, after) == [] and item_changes(before, after) == []

    # Only the saved copy is left, private and without the token; the live one keeps it.
    assert [p.name for p in folder.iterdir()] == ["saved"]
    assert (folder.stat().st_mode & 0o777, (folder / "saved").stat().st_mode & 0o777) == (
        0o700,
        0o700,
    )
    copy = folder / "saved" / realcheck.DATABASE
    assert copy.stat().st_mode & 0o777 == 0o600
    assert not any(b"secret-token" in p.read_bytes() for p in copy.parent.iterdir())
    (character,) = CharacterStore(connect(live)).list()
    assert character.refresh_token == "secret-token"

    # Saving again replaces it.
    later = realcheck.save(config, folder, NOW.replace(hour=13))
    assert realcheck.check(config, folder)[0].saved_at == later.saved_at


def test_check_without_a_saved_run(config: Config, tmp_path: Path) -> None:
    with pytest.raises(CheckError, match="check-real-save"):
        realcheck.check(config, tmp_path / "check")


def test_a_run_has_a_stopped_clock_and_no_network_or_saving(config: Config) -> None:
    from industrytool.web import weekly

    state = AppState(config)
    with realcheck._sealed(NOW):
        assert vars(weekly)["datetime"].now(UTC) == NOW
        assert not state.start_character_check() and not state.jobs["characters"].running
        with pytest.raises(CheckError, match="network"):
            socket.create_connection(("example.com", 443))
        with pytest.raises(CheckError, match="settings"):
            state.save_settings(state.settings)
    assert vars(weekly)["datetime"] is datetime
