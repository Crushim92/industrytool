"""The standing weekly plan: what's shown is what's saved, and unsold stock stays cut."""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from industrytool.web import weekly
from industrytool.web.state import AppState
from tests import sde_fixture as fx
from tests.test_web import text, weekly_client


def app(tmp_path: Path) -> tuple[TestClient, AppState]:
    client = weekly_client(tmp_path)
    client.post("/weekly/send")
    return client, client.app.state.app_state  # type: ignore[attr-defined]


def unsold(state: AppState, units: int) -> None:
    """``units`` Damage Control IIs in a logged-in character's hangar."""
    state.character_store().save(1, "Pilot", "o", [], "r")
    asset = {
        "item_id": 5,
        "location_id": fx.JITA_STATION,
        "location_flag": "Hangar",
        "type_id": fx.MOD_T2,
        "quantity": units,
        "is_singleton": False,
    }
    state.snapshot_store().save("character", 1, "assets", [asset], 1, read_by=1)


def standing(state: AppState) -> Any:
    return state.projects().get(state.settings.weekly.standing_project or 0)


def units(state: AppState) -> dict[int, int]:
    return {i.type_id: i.units for i in standing(state).items}


def change(state: AppState, **values: object) -> None:
    settings = state.settings.model_copy(deep=True)
    for name, value in values.items():
        setattr(settings.weekly, name, value)
    state.save_settings(settings)
    state._evaluate_all()


def test_replacing_the_plan_saves_the_ideal_plan_on_the_page(tmp_path: Path) -> None:
    client, state = app(tmp_path)
    unsold(state, 45)  # 25 beyond the normal week of 20: the market takes fewer
    rows = state.results.rows
    shown = weekly.standing_changes(state, state.settings, rows, standing(state)).target
    fresh = weekly.suggest(state, state.settings, rows)
    assert {i.type_id: i.units for i in shown.items()} != {
        i.type_id: i.units for i in fresh.items()
    }
    client.post("/weekly/send")
    assert units(state) == {i.type_id: i.units for i in shown.items()}


def test_a_cut_stays_while_unsold_when_the_market_screen_drops_the_item(tmp_path: Path) -> None:
    client, state = app(tmp_path)
    change(state, max_changes=0)
    unsold(state, 32)
    client.post("/weekly/apply")
    assert units(state)[fx.MOD_T2] == 10
    change(state, categories=["Ship"])  # Damage Control II isn't a candidate any more
    page = text(client.get("/weekly").text)
    assert "Back to the usual size" not in page
    assert "Damage Control II 20 → 10 (12 unsold)" in page
    assert "Kept as they are" not in page
    client.post("/weekly/apply")
    assert units(state)[fx.MOD_T2] == 10
    assert state.settings.weekly.usual_units == {fx.MOD_T2: 20}
    unsold(state, 0)  # sold: now it does go back
    client.post("/weekly/apply")
    assert units(state)[fx.MOD_T2] == 20 and state.settings.weekly.usual_units == {}


def test_a_plan_cut_to_nothing_is_still_the_plan(tmp_path: Path) -> None:
    client, state = app(tmp_path)
    project = standing(state)
    project.items = [i for i in project.items if i.type_id == fx.MOD_T2]
    state.projects().save(project)
    change(state, max_changes=0)
    unsold(state, 60)  # 40 beyond the normal: nothing to build this week
    client.post("/weekly/apply")
    assert units(state) == {} and state.settings.weekly.usual_units == {fx.MOD_T2: 20}
    for path in ("/week", "/routine", "/results"):
        assert client.get(path).status_code == 200
    assert "Suggested changes to" in text(client.get("/weekly").text)
    unsold(state, 0)
    client.post("/weekly/apply")
    assert units(state) == {fx.MOD_T2: 20}


def test_changes_use_the_plans_decryptor_and_the_ideal_plan_the_best(tmp_path: Path) -> None:
    client, state = app(tmp_path)
    best = {i.type_id: i for i in standing(state).items}[fx.MOD_T2]
    row = next(r for r in state.results.rows if r.type_id == fx.MOD_T2)
    (other,) = row.variants
    kept = weekly.pinned_decryptor(other)
    assert kept != best.decryptor and other.units_per_job != row.units_per_job
    project = standing(state)
    project.items = [
        replace(i, decryptor=kept, units=other.units_per_job or 1) if i.type_id == fx.MOD_T2 else i
        for i in project.items
    ]
    state.projects().save(project)
    changes = weekly.standing_changes(state, state.settings, state.results.rows, project)
    # Starting over is free to use the best decryptor, whatever the plan runs now.
    ideal = {i.type_id: i for i in changes.target.items()}[fx.MOD_T2]
    assert (ideal.units, ideal.decryptor) == (best.units, best.decryptor)
    # Your plan keeps its own, in whole copies of it.
    saved = {i.type_id: i for i in changes.items()}[fx.MOD_T2]
    assert saved.decryptor == kept and saved.units % (other.units_per_job or 1) == 0
    page = text(client.get("/weekly").text)
    assert f"copies × {row.units_per_job})" in page[page.index("Ideal plan") :]  # noqa: RUF001


def test_turning_off_buying_intermediates_reaches_the_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The fixture's items need no components or composites: say they build 35, buy 36.
    monkeypatch.setattr(
        weekly,
        "chain_choices",
        lambda state, settings, ids: (
            ([35], [36]) if settings.weekly.buy_intermediates and list(ids) else ([], [])
        ),
    )
    client, state = app(tmp_path)
    change(state, buy_intermediates=False)
    client.post("/weekly/apply")
    assert standing(state).always_buy == []
    change(state, buy_intermediates=True)
    page = text(client.get("/weekly").text)
    assert "Apply these changes" in page  # the plan doesn't have the lists yet
    client.post("/weekly/apply")
    project = standing(state)
    assert (project.always_build, project.always_buy) == ([35], [36])
    assert "Apply these changes" not in text(client.get("/weekly").text)

    project.always_buy = [*project.always_buy, 34]  # and one of your own
    state.projects().save(project)
    change(state, buy_intermediates=False)
    assert "Apply these changes" in text(client.get("/weekly").text)
    client.post("/weekly/apply")
    assert (standing(state).always_build, standing(state).always_buy) == ([], [34])
    assert "Apply these changes" not in text(client.get("/weekly").text)


def test_your_own_always_build_list_is_left_alone(tmp_path: Path) -> None:
    client, state = app(tmp_path)
    change(state, buy_intermediates=False)
    client.post("/weekly/apply")
    project = standing(state)
    project.always_buy = [34]
    state.projects().save(project)
    assert "Apply these changes" not in text(client.get("/weekly").text)
    client.post("/weekly/apply")
    assert standing(state).always_buy == [34]


def test_saving_hangars_keeps_an_empty_ones_facility(tmp_path: Path) -> None:
    client, state = app(tmp_path)
    site = state.stock_sites()[0]
    unsold(state, 5)
    state.set_stock_locations({fx.JITA_STATION: site, 777: site})  # 777 holds nothing now
    page = client.get("/stock").text
    assert 'name="site_777"' in page
    # A page opened before 777 was assigned doesn't send it.
    client.post("/stock/locations", data={f"site_{fx.JITA_STATION}": ""})
    assert state.location_store().sites() == {777: site}
    client.post("/stock/locations", data={"site_777": ""})
    assert state.location_store().sites() == {}


def test_a_character_read_keeps_settings_saved_meanwhile(tmp_path: Path) -> None:
    _, state = app(tmp_path)
    settings = state.settings.model_copy(deep=True)
    settings.skills.from_characters = True
    state.save_settings(settings)
    state.snapshot_store().save(
        "character", 1, "skills",
        {"skills": [{"skill_id": fx.INDUSTRY, "active_skill_level": 3, "trained_skill_level": 3}]},
        1, 1,
    )  # fmt: skip
    state.character_store().save(1, "Pilot", "o", [], "r")
    real = state.character_skills
    saver: list[threading.Thread] = []

    def slow() -> Any:
        """You press Week done while the skills are being loaded."""

        def save() -> None:
            mine = state.settings.model_copy(deep=True)
            mine.weekly.bench_weeks = 9
            state.save_settings(mine)

        if not saver:
            saver.append(threading.Thread(target=save))
            saver[0].start()
            saver[0].join(0.3)  # waits for the lock once fixed
        return real()

    state.character_skills = slow  # type: ignore[method-assign]
    state.apply_characters()
    saver[0].join()
    assert state.settings.weekly.bench_weeks == 9
    assert state._settings_store().load().weekly.bench_weeks == 9
