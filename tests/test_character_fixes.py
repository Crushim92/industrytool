"""Characters leaving, stock just delivered, and settings kept from item panels."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from industrytool.catalog.blueprint_needs import blueprint_needs
from industrytool.catalog.character_blueprints import original_counts, originals
from industrytool.catalog.planning import ProjectItem
from industrytool.catalog.settings import BlueprintOverride
from industrytool.esi import characters as esi_characters
from industrytool.esi.characters import NotLoggedIn
from industrytool.realcheck import _clock
from industrytool.web.state import AppState
from tests import sde_fixture as fx
from tests.test_web import make_client

HANGAR = fx.JITA_STATION
CORP = 500


def app(tmp_path: Path) -> tuple[TestClient, AppState]:
    client = make_client(tmp_path)
    return client, client.app.state.app_state  # type: ignore[attr-defined]


def asset(type_id: int, units: int) -> dict[str, Any]:
    return {
        "item_id": type_id,
        "location_id": HANGAR,
        "location_flag": "Hangar",
        "type_id": type_id,
        "quantity": units,
        "is_singleton": False,
    }


def character(state: AppState, character_id: int, corporation: int = CORP) -> None:
    state.character_store().save(character_id, f"Pilot {character_id}", "o", [], "r")
    state.character_store().set_checked(character_id, corporation, "Corp", ["Director"])


def test_a_corporations_data_counts_only_while_a_member_is_logged_in(tmp_path: Path) -> None:
    _, state = app(tmp_path)
    character(state, 1)
    snapshots = state.snapshot_store()
    snapshots.save("corporation", CORP, "assets", [asset(34, 100)], 1, 1)
    snapshots.save("corporation", CORP, "blueprints", [{"type_id": 9, "quantity": -1}], 1, 1)
    assert state.hangars() == {HANGAR: {34: 100}} and state.owned_originals()[9] == 1
    state.character_store().set_checked(1, 501, "Other", [])  # changed corporation
    assert state.hangars() == {} and 9 not in state.owned_originals()
    assert state.loaded("corporation", "assets") == []


def test_removing_a_character_removes_its_data_everywhere(tmp_path: Path) -> None:
    client, state = app(tmp_path)
    character(state, 1)
    snapshots = state.snapshot_store()
    snapshots.save("character", 1, "assets", [asset(34, 100)], 1, 1)
    snapshots.save("corporation", CORP, "assets", [asset(35, 5)], 1, 1)
    site = state.stock_sites()[0]
    state.set_stock_locations({HANGAR: site})
    settings = state.settings.model_copy(deep=True)
    settings.blueprints_from_characters = True
    settings.character_blueprints = {9: BlueprintOverride(me=8, te=14)}
    state.save_settings(settings)
    assert state.stock()[site] == {34: 100, 35: 5}
    client.post("/characters/1/delete")
    assert not state.stock().get(site)
    assert state.settings.character_blueprints == {}
    assert state.snapshot_store().list() == []


def reading(state: AppState, monkeypatch: pytest.MonkeyPatch, read: Any) -> None:
    """Run a whole character read with ESI's answers replaced by ``read``."""
    monkeypatch.setattr(
        esi_characters,
        "check",
        lambda esi, login: esi_characters.Affiliation(CORP, "Corp", ("Director",)),
    )
    monkeypatch.setattr("industrytool.web.state.character_data.read", read)
    state._update_characters()


def test_a_read_doesnt_bring_back_a_removed_character(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, state = app(tmp_path)
    state.character_store().save(1, "Pilot", "o", ["esi-assets.read_assets.v1"], "r")

    def read(esi: Any, login: Any, dataset: Any, owner_id: int) -> Any:
        client.post("/characters/1/delete")  # pressed while this runs; the answer was cached
        return [asset(34, 100)]

    reading(state, monkeypatch, read)
    assert state.snapshot_store().list() == [] and state.hangars() == {}


def test_a_character_removed_during_corporation_reads_doesnt_stop_the_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, state = app(tmp_path)
    scopes = ["esi-assets.read_corporation_assets.v1", "esi-universe.read_structures.v1"]
    state.character_store().save(1, "Pilot", "o", scopes, "r")
    done = []
    monkeypatch.setattr(state, "sync_stock", lambda: done.append("stock"))

    def read(esi: Any, login: Any, dataset: Any, owner_id: int) -> Any:
        raise NotLoggedIn("removed")

    def name(esi: Any, location_id: int, login: Any) -> str | None:
        if login is not None:
            raise NotLoggedIn("removed")
        return None

    monkeypatch.setattr("industrytool.web.state.character_data.location_name", name)
    monkeypatch.setattr(state, "hangars", lambda: {1_000_000_000_001: {}})
    reading(state, monkeypatch, read)
    assert done == ["stock"]


def test_output_delivered_after_the_asset_list_still_counts(tmp_path: Path) -> None:
    _, state = app(tmp_path)
    character(state, 1)
    now = datetime(2026, 12, 20, 12, tzinfo=UTC)
    job = {
        "job_id": 1, "activity_id": 1, "status": "delivered", "runs": 4,
        "blueprint_type_id": fx.SHIP_BP, "product_type_id": fx.SHIP,
        "start_date": "2026-12-19T00:00:00Z", "end_date": "2026-12-20T11:00:00Z",
        "completed_date": "2026-12-20T11:50:00Z", "installer_id": 1, "facility_id": HANGAR,
    }  # fmt: skip
    site = state.stock_sites()[0]
    state.location_store().set_sites({HANGAR: site})
    snapshots = state.snapshot_store()
    snapshots.save("character", 1, "jobs", [job], 1, 1)

    def stock(assets_from: datetime | None) -> dict[int, int]:
        at = {} if assets_from is None else {"modified_at": assets_from.timestamp()}
        snapshots.save("character", 1, "assets", [asset(34, 1)], 1, 1, **at)
        state.sync_stock()
        return dict(state.stock()[site])

    assert stock(now - timedelta(minutes=30)) == {34: 1, fx.SHIP: 4}  # EVE's list is older
    assert stock(now) == {34: 1}  # newer than the delivery: it's in the list by now
    assert stock(None) == {34: 1}  # age unknown: as before


def test_unused_originals_in_a_stack_count() -> None:
    fresh = {"type_id": 9, "quantity": 2, "material_efficiency": 0, "time_efficiency": 0}
    used = {"type_id": 9, "quantity": -1, "material_efficiency": 8, "time_efficiency": 14}
    copy = {"type_id": 7, "quantity": -2, "material_efficiency": 0, "time_efficiency": 0}
    assert original_counts([[fresh, used, copy]]) == {9: 3}
    assert originals([[fresh, copy]]) == {9: (0, 0)}
    assert originals([[fresh, used]]) == {9: (8, 14)}


def test_an_item_wholly_from_stock_needs_no_blueprint(tmp_path: Path) -> None:
    _, state = app(tmp_path)
    catalog = state.catalog(assume_owned=True)
    assert catalog is not None
    project = state.projects().create("P")
    project.items, project.build_all = [ProjectItem(fx.MOD_T2, 10, "none")], True
    site = state.stock_sites()[0]

    def needed() -> set[str]:
        planned = state.plan(project)
        assert planned is not None
        assert catalog is not None
        return {n.name for n in blueprint_needs(planned.plan, catalog, {}, None, {})
                if "build" in n.uses}  # fmt: skip

    before = needed()
    assert before
    state._stock_store().save(site, {fx.MOD_T1: 1000})
    project.sites = [site]
    assert needed() == set()


def test_an_item_panel_keeps_only_changed_research(tmp_path: Path) -> None:
    client, state = app(tmp_path)
    settings = state.settings.model_copy(deep=True)
    settings.blueprints.pop(fx.SHIP_BP, None)
    settings.character_blueprints = {fx.SHIP_BP: BlueprintOverride(me=8, te=14)}
    state.save_settings(settings)
    client.post(f"/item/{fx.SHIP}/settings", data={"runs": "3", "me": "8", "te": "14"})
    assert state.settings.runs[fx.SHIP] == 3
    assert fx.SHIP_BP not in state.settings.blueprints  # later research still comes through
    client.post(f"/item/{fx.SHIP}/settings", data={"runs": "3", "me": "9", "te": "14"})
    assert state.settings.blueprints[fx.SHIP_BP].me == 9
    # Set by hand: stays, also when set back to what the character has.
    client.post(f"/item/{fx.SHIP}/settings", data={"runs": "4", "me": "8", "te": "14"})
    assert state.settings.blueprints[fx.SHIP_BP].me == 8


@pytest.mark.parametrize(
    ("hour", "complete_before"), [(8, "2026-12-24"), (11, "2026-12-24"), (12, "2026-12-25")]
)
def test_history_counts_the_days_eve_has_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hour: int, complete_before: str
) -> None:
    _, state = app(tmp_path)
    calls: list[tuple[str, Any]] = []

    def fetch(esi: Any, store: Any, region: Any, queue: Any, limiter: Any, **kw: Any) -> None:
        calls.append((kw["today"]().isoformat(), limiter))

    monkeypatch.setattr("industrytool.web.state.fetch_history", fetch)
    monkeypatch.setattr(
        "industrytool.web.state.datetime", _clock(datetime(2026, 12, 25, hour, tzinfo=UTC))
    )
    monkeypatch.setattr(state, "start_evaluate", lambda: False)
    state._fetch_history()
    state._fetch_history()
    assert [c[0] for c in calls] == [complete_before] * 2
    assert calls[0][1] is calls[1][1]  # one limiter: both runs share CCP's limit a minute


def test_a_cycle_that_doesnt_line_up_with_logins_is_shown_until_it_repeats() -> None:
    from industrytool.engine.routine import routine
    from tests.test_routine import CHAIN, DAY, LOGINS, SLOTS, M, R, S

    week = routine(CHAIN, SLOTS, D("3.5") * DAY, LOGINS)
    assert week.cycle_days == 7 and week.repeats  # two cycles of 3.5 days
    assert [week.jobs(k) for k in (R, S, M)] == [4, 4, 4]  # two batches' jobs
    assert max(d.day for d in week.days) <= 7
    longer = routine(CHAIN, SLOTS, D("10.5") * DAY, LOGINS)
    assert longer.cycle_days == 21 and longer.jobs(R) == 4
    # Lines up only after seven cycles: one is shown, and it says so.
    odd = routine(CHAIN, SLOTS, D(5 * DAY), LOGINS)
    assert odd.cycle_days == 5 and not odd.repeats
    # A cycle of whole login intervals is one cycle, as before.
    assert routine(CHAIN, SLOTS, D(7 * DAY), LOGINS).repeats


def test_the_daily_jobs_page_says_how_many_cycles_it_shows(tmp_path: Path) -> None:
    from tests.test_web import text, weekly_client

    client = weekly_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    client.post("/weekly/send")
    settings = state.settings.model_copy(deep=True)
    settings.slots.cycle_days, settings.slots.reaction_login_days = D("3.5"), D(7)
    settings.slots.science_login_days = D(7)
    state.save_settings(settings)
    assert "2 cycles of 3.5 days" in text(client.get("/routine").text)
    settings = settings.model_copy(deep=True)
    settings.slots.cycle_days = D(5)
    state.save_settings(settings)
    page = text(client.get("/routine").text)
    assert "a 5-day cycle" in page and "each cycle differs a little" in page
