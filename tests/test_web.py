"""Web app smoke test: stockpile paste, add to project, plan page."""

from __future__ import annotations

import re
import time
from decimal import Decimal as D
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import QueryParams

from industrytool.catalog.planning import MAX_UNITS, PlannedProject
from industrytool.catalog.settings import MAX_RUNS, PriceSide, Settings
from industrytool.config import Config, EsiConfig, StorageConfig
from industrytool.sde.importer import ReleaseInfo, build_database
from industrytool.web import results
from industrytool.web.app import create_app, filter_rows, request_refusal
from industrytool.web.state import Row
from tests import sde_fixture as fx
from tests.test_catalog import PRICES, ec_settings


def make_client(tmp_path: Path) -> TestClient:
    sde_dir = tmp_path / "sde"
    files = fx.write_tables(tmp_path / "tables")
    sde_dir.mkdir()
    build_database(files, sde_dir / "sde.sqlite3", ReleaseInfo("r1", 1, "2026-12-16"), min_rows={})
    config = Config(
        esi=EsiConfig(contact="test@example.com"),
        storage=StorageConfig(database_path=tmp_path / "app.sqlite3", sde_dir=sde_dir),
    )
    app = create_app(config, start_background=False)
    state = app.state.app_state
    state.save_settings(ec_settings())
    state.prices = PRICES  # stands in for a price refresh
    return TestClient(app, base_url="http://127.0.0.1:8000")


def text(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def test_stock_project_and_plan(tmp_path: Path) -> None:
    client = make_client(tmp_path)

    r = client.post(
        "/stock",
        data={"site": "null EC", "text": "Damage Control I\t1\tModule\nNope 3", "mode": "replace"},
    )
    assert r.status_code == 200
    assert "Saved 1 items to null EC" in text(r.text)
    assert "Nope 3" in r.text

    r = client.post(
        "/project/add",
        data={"type_id": str(fx.MOD_T2), "units": "20", "back": "q=damage"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"].startswith("/?q=damage&added=1")

    page = text(client.get("/plan").text)
    assert "Project 1" in page
    assert "Damage Control II" in page
    assert "Invention" in page and "Build order" in page and "To buy" in page
    assert "Damage Control I Blueprint" in page  # what to copy for the invention
    assert "Blueprints" in page and "copy for Damage Control II" in page
    # Copied for the invention, and built from for the Damage Control I: research counts.
    assert "copy for Damage Control II, build" in page and "research it" in page
    assert "Stock used" in page  # the pasted Damage Control I
    assert "Maximize profit" in page
    assert "Everything, one list" in page
    assert "Accelerant · est. profit" in page

    project_id = client.app.state.app_state.projects().current().project_id  # type: ignore[attr-defined]
    r = client.post(
        f"/project/{project_id}",
        data={
            "name": "Modules",
            "item_type": str(fx.MOD_T2),
            "item_units": "5",
            "item_decryptor": "Accelerant Decryptor",
            "site": "null EC",
            "confidence": "90",
        },
    )
    page = text(r.text)
    assert "Modules" in page
    assert "Damage Control II blueprint copy" in page
    assert "6 runs" in page  # 11-run Accelerant copy, 5 used

    r = client.post(
        f"/project/{project_id}",
        data={
            "item_type": str(fx.MOD_T2),
            "item_units": "5",
            "item_decryptor": "best",
            "confidence": "100",
        },
    )
    assert "confidence must be" in text(r.text)

    assert client.get("/").status_code == 200
    assert client.get("/stock").status_code == 200
    assert client.post(f"/project/{project_id}/delete", follow_redirects=False).status_code == 303
    assert "No projects yet" in text(client.get("/plan").text)


def test_decryptor_dropdown_on_item_table(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    page = client.get("/").text
    assert "Maximize profit" in page and ">Accelerant</option>" in page

    r = client.post(
        "/decryptor",
        data={"decryptor": "Accelerant Decryptor", "back": "q=damage"},
        follow_redirects=False,
    )
    assert r.headers["location"] == "/?q=damage"
    assert state.settings.invention.decryptor == "Accelerant Decryptor"
    client.post("/decryptor", data={"decryptor": "Nonsense"})
    assert state.settings.invention.decryptor == "Accelerant Decryptor"  # unknown: ignored
    client.post("/decryptor", data={"decryptor": "optimal"})
    assert state.settings.invention.decryptor == "optimal"


def form_fields(html: str, action: str) -> list[tuple[str, str]]:
    """The values a browser would submit for the form posting to ``action``."""
    from html.parser import HTMLParser

    fields: list[tuple[str, str]] = []

    class Parser(HTMLParser):
        inside = False
        textarea: str | None = None
        select: str | None = None
        selected = False

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            a = {k: v or "" for k, v in attrs}
            if tag == "form":
                self.inside = a.get("action") == action
            if not self.inside or ("name" not in a and tag != "option"):
                return
            if tag == "input":
                kind = a.get("type", "text")
                if kind in ("checkbox", "radio") and "checked" not in a:
                    return
                fields.append((a["name"], a.get("value", "on" if kind == "checkbox" else "")))
            elif tag == "textarea":
                self.textarea = a["name"]
                fields.append((a["name"], ""))
            elif tag == "select":
                self.select, self.selected = a["name"], False
            elif tag == "option" and self.select and "selected" in a:
                fields.append((self.select, a.get("value", "")))
                self.selected = True

        def handle_data(self, data: str) -> None:
            if self.textarea is not None:
                name, value = fields[-1]
                fields[-1] = (name, value + data)

        def handle_endtag(self, tag: str) -> None:
            if tag == "textarea":
                self.textarea = None
            if tag == "select":
                self.select = None
            if tag == "form":
                self.inside = False

    Parser().feed(html)
    return fields


def test_always_buy_and_build_lists(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]

    def save(buy: str, build: str) -> str:
        fields = [
            (k, v)
            for k, v in form_fields(client.get("/settings").text, "/settings")
            if k not in ("force_buy", "force_build")
        ]
        fields += [("force_buy", buy), ("force_build", build)]
        r = client.post(
            "/settings",
            content=urlencode(fields),
            headers={"content-type": "application/x-www-form-urlencoded"},
            follow_redirects=False,
        )
        return str(r.headers["location"])

    assert save("tritanium\n\nPyerite", "Damage Control I").endswith("saved=1")
    assert state.settings.force_buy == [fx.TRITANIUM, fx.PYERITE]
    assert state.settings.force_build == [fx.MOD_T1]
    page = client.get("/settings").text
    assert "Tritanium\nPyerite</textarea>" in page

    assert "both" in save("Damage Control I", "Damage Control I")
    assert "no+blueprint" in save("", "Tritanium")
    assert "unknown+item" in save("Unobtainium", "")
    assert state.settings.force_buy == [fx.TRITANIUM, fx.PYERITE]  # failed saves change nothing


def test_combined_shopping_list_sums_sites() -> None:
    from dataclasses import replace
    from decimal import Decimal as D

    from industrytool.engine.plan import Line
    from industrytool.web.app import _combined_purchases
    from tests import test_plan as tp

    base = tp.plan()
    goo, fuel = tp.ITEMS[tp.GOO], tp.ITEMS[tp.FUEL]
    lines = (
        Line("Sotiyo", goo, 100, D(2)),
        Line("Tatara", goo, 50, D(2)),
        Line("Tatara", fuel, 5, None),
    )
    planned = PlannedProject(replace(base, purchases=lines), (), ())
    assert _combined_purchases(planned) == [("Fuel", 5, None), ("Goo", 150, D(300))]


def _row(type_id: int, on_market: int | None, **extra: object) -> Row:
    values: dict[str, object] = dict(
        type_id=type_id,
        name=f"Item {type_id}",
        group="g",
        category="Module",
        tech="I",
        ship_class="standard",
        activity="manufacturing",
        obtainable=True,
        runs=1,
        quantity=1,
        seconds=None,
        cost=None,
        revenue=None,
        fees=None,
        shipping=None,
        profit=None,
        roi=None,
        isk_per_hour=None,
        isk_per_m3=None,
        me=None,
        te=None,
        on_market=on_market,
        decryptor=None,
        flags=(),
    )
    values.update(extra)
    return Row(**values)  # type: ignore[arg-type]


def test_min_on_market_filter() -> None:
    rows = [_row(1, None), _row(2, 1), _row(3, 2), _row(4, 50), _row(5, 0, average_price=True)]
    settings = Settings(favorites=[2])

    def ids(query: str) -> list[int]:
        return [r.type_id for r in filter_rows(rows, QueryParams(query), settings)]

    assert ids("") == [2, 3, 4, 5]  # default 2; favorites always shown
    assert ids("min_market=0") == [1, 2, 3, 4, 5]
    assert ids("min_market=") == [1, 2, 3, 4, 5]  # emptied field = no minimum
    assert ids("min_market=10") == [2, 4, 5]  # CCP average: not thin
    assert ids("min_market=abc") == [2, 3, 4, 5]  # nonsense = default


def test_items_page_counts_rows_hidden_as_thin(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    # Cost the rows first: the page otherwise starts it in the background, and the
    # page could render before any row exists (this test used to fail at random).
    client.app.state.app_state._evaluate_all()  # type: ignore[attr-defined]
    page = client.get("/?min_market=999999").text
    assert "hidden with fewer than 999999 on market" in page
    assert 'name="min_market" min="0" value="999999"' in page


def test_settings_save_keeps_the_items_page_decryptor(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    client.post("/decryptor", data={"decryptor": "Accelerant Decryptor"})
    fields = form_fields(client.get("/settings").text, "/settings")
    assert "decryptor" not in dict(fields)
    client.post(
        "/settings",
        content=urlencode(fields),
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert state.settings.invention.decryptor == "Accelerant Decryptor"


def test_refresh_from_any_page_returns_there(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    state.start_price_refresh = lambda: None  # no network in tests

    def go(next_page: str) -> str:
        r = client.post("/refresh-prices", data={"next": next_page}, follow_redirects=False)
        return str(r.headers["location"])

    assert go("/plan?project=3") == "/plan?project=3"
    assert go("//elsewhere.example") == "/"  # only paths on this site
    page = client.get("/settings").text
    assert 'action="/refresh-prices"' in page and 'name="next" value="/settings"' in page
    favicon = client.get("/favicon.ico", follow_redirects=False)
    assert favicon.headers["location"] == "/static/favicon.svg"
    assert client.get("/static/favicon.svg").status_code == 200


def test_capital_ships_always_show() -> None:
    rows = [
        _row(
            1,
            None,
            category="Ship",
            ship_class="supercapital",
            obtainable=False,
            flags=("no sell price",),
        ),
        _row(2, None, category="Ship", ship_class="capital", flags=("no sell price",)),
        _row(3, None, category="Ship", flags=("no sell price",)),
        _row(4, None, category="Module", ship_class="capital", obtainable=False),
    ]
    shown = [r.type_id for r in filter_rows(rows, QueryParams(""), Settings())]
    assert shown == [1, 2]
    hull = QueryParams("size=standard")
    assert [
        r.type_id for r in filter_rows(rows, hull, Settings())
    ] == []  # other filters still apply


def test_input_mode_controls(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    page = client.get("/").text
    assert 'action="/input-mode"' in page and ">Build everything</option>" in page

    r = client.post("/input-mode", data={"mode": "build", "back": "q=x"}, follow_redirects=False)
    assert r.headers["location"] == "/?q=x"
    assert state.settings.build_all and state.settings.build_components
    client.post("/input-mode", data={"mode": "buy"})
    assert not state.settings.build_all and not state.settings.build_components
    client.post("/input-mode", data={"mode": "nonsense"})
    assert not state.settings.build_components  # unknown: ignored

    fields = form_fields(client.get("/settings").text, "/settings")
    assert ("input_mode", "buy") in fields
    fields = [(k, "cheapest" if k == "input_mode" else v) for k, v in fields]
    client.post(
        "/settings",
        content=urlencode(fields),
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert state.settings.build_components and not state.settings.build_all


def test_item_panel_shows_pooled_jobs(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    page = client.get(f"/item/{fx.MOD_T2}").text
    assert "<h3>Jobs" in page and "Materials to buy" in page
    assert "Build tree" not in page


def test_runs_per_row_recosts_only_that_row(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    state._evaluate_all()
    before = {r.type_id: r for r in state.results.rows}
    order = [r.type_id for r in state.results.rows]
    assert before[fx.MOD_T2].runs == 1 and not before[fx.MOD_T2].custom_runs

    page = client.get("/?min_market=0").text  # the fixture's markets are thin
    assert f'action="/item/{fx.MOD_T2}/runs"' in page
    assert ">Excess</a>" in page and '<option value="other">Other…</option>' in page

    r = client.post(
        f"/item/{fx.MOD_T2}/runs", data={"runs": "10", "back": "q=x"}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == "/?q=x"
    assert state.settings.runs[fx.MOD_T2] == 10
    assert not state.needs_evaluation()  # no full re-run
    after = {r.type_id: r for r in state.results.rows}
    assert [r.type_id for r in state.results.rows] == order  # the row keeps its place
    assert after[fx.MOD_T2].runs == 10 and after[fx.MOD_T2].custom_runs
    assert after[fx.MOD_T2].quantity == 10 * before[fx.MOD_T2].quantity
    assert all(after[t] is before[t] for t in before if t != fx.MOD_T2)
    assert 'class="runs custom"' in client.get("/?min_market=0").text

    client.post(f"/item/{fx.MOD_T2}/runs", data={"runs": "abc"})  # ignored
    assert state.settings.runs[fx.MOD_T2] == 10
    client.post(f"/item/{fx.MOD_T2}/runs", data={"runs": "999999"})
    assert state.settings.runs[fx.MOD_T2] == 10_000  # capped
    client.post(f"/item/{fx.MOD_T2}/runs", data={"runs": "1"})
    assert fx.MOD_T2 not in state.settings.runs  # back to the default
    assert not {r.type_id: r for r in state.results.rows}[fx.MOD_T2].custom_runs


def test_runs_change_during_a_full_run_restarts_it(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    state._evaluate_all()
    state.jobs["evaluate"].running = True  # as if a full run were under way
    client.post(f"/item/{fx.MOD_T2}/runs", data={"runs": "5"})
    assert state.settings.runs[fx.MOD_T2] == 5
    assert state.needs_evaluation()  # the next full run picks the new runs up


# -- request checks and limits (security review, 2026-12-22) -----------------------

LOCAL = frozenset({"127.0.0.1", "localhost", "::1"})


def test_request_refusal() -> None:
    def refuse(method: str, **headers: str) -> str | None:
        return request_refusal(method, {k.replace("_", "-"): v for k, v in headers.items()}, LOCAL)

    assert refuse("GET", host="127.0.0.1:8000") is None
    assert refuse("GET", host="[::1]:8000") is None
    assert refuse("GET", host="evil.example:8000") == "unknown host"  # DNS rebinding
    assert refuse("POST", host="localhost:8000", origin="http://localhost:8000") is None
    assert refuse("POST", host="localhost:8000") is None  # no Origin, no Sec-Fetch-Site
    assert refuse("POST", host="localhost:8000", sec_fetch_site="same-origin") is None
    cross = "cross-site request"
    assert refuse("POST", host="localhost:8000", origin="https://evil.example") == cross
    assert refuse("POST", host="localhost:8000", origin="http://localhost:9999") == cross
    assert refuse("POST", host="localhost:8000", origin="null") == cross
    assert refuse("POST", host="localhost:8000", sec_fetch_site="cross-site") == cross
    assert refuse("GET", host="localhost:8000", origin="https://evil.example") is None


def test_cross_site_post_and_unknown_host_are_refused(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    store = client.app.state.app_state.projects()  # type: ignore[attr-defined]
    project = store.create("Keep me")
    r = client.post(
        f"/project/{project.project_id}/delete", headers={"Origin": "https://evil.example"}
    )
    assert r.status_code == 403
    assert store.get(project.project_id) is not None
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 403
    same = client.post(
        f"/project/{project.project_id}/delete",
        headers={"Origin": "http://127.0.0.1:8000"},
        follow_redirects=False,
    )
    assert same.status_code == 303
    assert store.get(project.project_id) is None


def test_names_never_go_into_inline_script(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    nasty = "x');alert(1);('"
    client.post("/project/new", data={"name": nasty})
    page = client.get("/plan").text
    assert "onsubmit" not in page
    assert 'data-confirm="Delete project x&#39;);alert(1);(&#39;?"' in page
    client.post("/stock", data={"site": "null EC", "text": "Damage Control I 1"})
    assert "onsubmit" not in client.get("/stock").text


def test_stock_only_for_known_sites(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    r = client.post("/stock", data={"site": "<b>nowhere</b>", "text": "Damage Control I 1"})
    assert r.status_code == 400
    assert "<b>nowhere</b>" not in client.app.state.app_state.stock()  # type: ignore[attr-defined]


def test_runs_and_units_are_capped(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    client.post(f"/item/{fx.MOD_T2}/settings", data={"runs": str(10**12)})
    assert state.settings.runs[fx.MOD_T2] == MAX_RUNS
    assert Settings(runs={1: 10**9, 2: 0}).runs == {1: MAX_RUNS, 2: 1}

    client.post("/project/add", data={"type_id": str(fx.MOD_T2), "units": str(10**12)})
    store = state.projects()
    project = store.current()
    assert project.items[0].units == MAX_UNITS
    store.add(project, [(fx.MOD_T2, 5)])  # adding to a full item stays at the cap
    assert store.get(project.project_id).items[0].units == MAX_UNITS


def test_rows_carry_slot_days_and_lead_time(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    state._evaluate_all()
    row = {r.type_id: r for r in state.results.rows}[fx.MOD_T2]
    inv = state.catalog().evaluate(fx.MOD_T2).invention
    assert inv is not None and 0 < inv.copy_seconds < inv.seconds_per_attempt
    attempts = row.runs / (inv.chance * inv.runs_per_success)
    assert row.science_days == attempts * inv.seconds_per_attempt / 86400
    assert row.manufacturing_days and row.manufacturing_days > 0
    assert row.slot_days == row.manufacturing_days + row.reaction_days + row.science_days
    assert row.isk_per_slot_day == row.profit / row.slot_days
    assert row.lead_days and row.lead_days * 86400 > inv.seconds_per_attempt

    page = client.get("/?min_market=0&sort=isk_per_slot_day").text
    assert ">ISK/slot-day" in page and ">Lead time" in page and ">ROI/day" in page


def test_history_fetch_asks_for_items_on_sale_and_stores_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from industrytool.market.history import HistoryReport, HistoryStats

    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    # Two profitable items have sell orders at the hub; history is only asked for those.
    state.prices = replace(PRICES, sell_volume={fx.MOD_T2: 50, fx.SHIP: 5})
    state._evaluate_all()
    assert "Fetch history" in client.get("/data").text

    asked: list[int] = []

    def fake_fetch(esi, sink, region_id, type_ids, limiter, **kw):  # type: ignore[no-untyped-def]
        asked.extend(type_ids)
        for t in type_ids:
            sink.save_history(region_id, HistoryStats(t, D(42), D(40), None, 30), 1.0)
        return HistoryReport(len(type_ids), ())

    monkeypatch.setattr("industrytool.web.state.fetch_history", fake_fetch)
    monkeypatch.setattr(state, "load_prices", lambda: None)  # keep the test's prices
    monkeypatch.setattr(state, "start_evaluate", lambda: None)
    state._fetch_history()

    assert asked == [fx.MOD_T2, fx.SHIP]  # best ISK/slot-day first
    stored = state._market_store().history(state.settings.market.region_id)
    assert {t: h.units_per_day for t, h in stored.items()} == {fx.MOD_T2: 42, fx.SHIP: 42}
    assert "Items with history</dt><dd>2" in client.get("/data").text


def test_sold_per_day_column(tmp_path: Path) -> None:
    from dataclasses import replace

    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    state.prices = replace(PRICES, units_per_day={fx.MOD_T2: D("12.5")})
    state._evaluate_all()
    rows = {r.type_id: r for r in state.results.rows}
    assert rows[fx.MOD_T2].units_per_day == D("12.5")
    assert rows[fx.SHIP].units_per_day is None  # not fetched
    page = client.get("/?min_market=0&sort=units_per_day").text
    assert ">Sold/day" in page and ">12.5<" in page


def test_plan_walks_the_sell_orders_for_purchases(tmp_path: Path) -> None:
    from industrytool.store import connect

    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    client.post("/project/add", data={"type_id": str(fx.MOD_T2), "units": "20"})
    project = state.projects().current()
    before = state.plan(project)
    assert before.depth == ()  # no price levels stored yet
    morphite = next(x for x in before.plan.purchases if x.item.type_id == fx.MORPHITE)
    price = morphite.unit_price
    assert morphite.quantity > 1

    # Only one unit at the cheapest price; the rest costs double.
    db = connect(state.db_path)
    db.executemany(
        "INSERT INTO sell_levels VALUES (?, ?, ?, ?, ?, ?)",
        [
            (10000002, fx.JITA_STATION, fx.MORPHITE, str(price), 1, 0),
            (10000002, fx.JITA_STATION, fx.MORPHITE, str(price * 2), 10**6, 1),
        ],
    )
    db.close()
    after = state.plan(project)
    extra = (morphite.quantity - 1) * price
    assert after.depth_extra == extra
    assert after.cash_cost == before.cash_cost + extra
    assert after.profit_cash == before.profit_cash - extra

    page = text(client.get("/plan").text)
    assert "Order depth" in page and "Morphite" in page
    assert f"order depth {extra:,.0f}" in page

    # Inputs bought through buy orders: no book to walk.
    settings = state.settings.model_copy(deep=True)
    settings.market.input_price = PriceSide.BUY
    state.save_settings(settings)
    state.prices = PRICES  # saving market settings reloads prices from the (empty) store
    assert state.plan(project).depth == ()


def test_plan_builds_inputs_too_thin_to_buy(tmp_path: Path) -> None:
    from dataclasses import replace

    from industrytool.store import connect

    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    price = D(100)  # cheap at the top of the book: buying wins on the cheapest price
    state.prices = replace(PRICES, buy={**PRICES.buy, fx.MOD_T1: price})
    client.post("/project/add", data={"type_id": str(fx.MOD_T2), "units": "20"})
    project = state.projects().current()

    def bought(planned: PlannedProject) -> dict[int, int]:
        return {x.item.type_id: x.quantity for x in planned.plan.purchases}

    def built(planned: PlannedProject) -> set[int]:
        return {s.item.type_id for s in planned.plan.steps if s.built}

    before = state.plan(project)
    assert fx.MOD_T1 in bought(before) and fx.MOD_T1 not in built(before)
    wanted = bought(before)[fx.MOD_T1]

    # One unit at the cheapest price; the rest costs far more than building.
    db = connect(state.db_path)
    db.executemany(
        "INSERT INTO sell_levels VALUES (?, ?, ?, ?, ?, ?)",
        [
            (10000002, fx.JITA_STATION, fx.MOD_T1, str(price), 1, 0),
            (10000002, fx.JITA_STATION, fx.MOD_T1, str(price * 10**5), 10**6, 1),
        ],
    )
    db.close()
    after = state.plan(project)
    assert fx.MOD_T1 in built(after) and fx.MOD_T1 not in bought(after)
    assert after.cash_cost < before.cash_cost + (wanted - 1) * price * (10**5 - 1)
    note = next(n for n in after.notes if n.startswith("Built instead of bought"))
    assert "Damage Control I (" in note

    # Told to always buy it, it's bought whatever the book.
    project.always_buy = [fx.MOD_T1]
    assert fx.MOD_T1 in bought(state.plan(project))


def test_price_changes_per_sale_are_a_setting(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    assert state.settings.market.relists_per_sale == 2  # the default
    fields = dict(form_fields(client.get("/settings").text, "/settings"))
    fields.update(relists_per_sale="3", advanced_broker_relations_level="4")
    client.post(
        "/settings",
        content=urlencode(list(fields.items())),
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    market = state.settings.market
    assert (market.relists_per_sale, market.advanced_broker_relations_level) == (3, 4)


def test_days_to_sell_in_table_settings_and_plan(tmp_path: Path) -> None:
    from dataclasses import replace

    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    settings = state.settings.model_copy(deep=True)
    settings.market.market_share = D("0.5")
    state.save_settings(settings)
    state.prices = replace(PRICES, units_per_day={fx.MOD_T2: D(4)})  # 2 a day at 50%
    state._evaluate_all()
    row = {r.type_id: r for r in state.results.rows}[fx.MOD_T2]
    assert row.days_to_sell == D(row.quantity) / 2
    assert row.days_held == row.lead_days + row.days_to_sell
    assert 'name="market_share_pct" class="short" value="50' in client.get("/settings").text

    client.post("/project/add", data={"type_id": str(fx.MOD_T2), "units": "10"})
    page = client.get("/plan").text
    assert "Days to sell" in page and ">5.0<" in page  # 10 units at 2 a day


def test_slot_settings_round_trip(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    fields = dict(form_fields(client.get("/settings").text, "/settings"))
    assert fields["slots_manufacturing"] == "11" and fields["cycle_days"] == "7"
    fields.update(slots_manufacturing="40", slots_reaction="35", slots_science="15")
    fields["cycle_days"] = "7.5"
    client.post(
        "/settings",
        content=urlencode(list(fields.items())),
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    slots = state.settings.slots
    assert (slots.manufacturing, slots.reaction, slots.science) == (40, 35, 15)
    assert slots.cycle_days == D("7.5")


def test_real_plans_convert_to_jobs(tmp_path: Path) -> None:
    from industrytool.engine.plan_schedule import plan_jobs

    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    client.post("/project/add", data={"type_id": str(fx.MOD_T2), "units": "20"})
    client.post("/project/add", data={"type_id": str(fx.REACTION_OUT), "units": "9000"})
    plan = state.plan(state.projects().current()).plan
    for step in plan.steps:
        assert len(step.job_seconds) == len(step.runs_per_job)
        assert sum(step.job_seconds) == step.seconds
        assert step.inputs  # every fixture recipe has materials
    jobs = plan_jobs(plan)
    inv = plan.inventions[0]
    assert inv.copy_seconds > 0
    science = [j for j in jobs if j.kind == "science"]
    assert len(science) == inv.attempts + 1  # the attempts and one copy job
    assert sum(j.seconds for j in science) == inv.seconds
    assert any(j.kind == "reaction" for j in jobs)


def test_plan_page_schedule(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    client.post("/project/add", data={"type_id": str(fx.MOD_T2), "units": "20"})
    page = text(client.get("/plan").text)
    assert "Schedule: this project every 7d" in page
    assert "Your slots keep up" in page and "Peak ISK tied up" in page

    settings = state.settings.model_copy(deep=True)
    settings.slots.science = 0
    state.save_settings(settings)
    state.prices = PRICES  # saving settings reloads prices from the (empty) store
    page = text(client.get("/plan").text)
    assert "have no slot of their kind" in page and "no slots" in page


def test_plan_page_with_too_many_jobs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = make_client(tmp_path)
    monkeypatch.setattr("industrytool.catalog.scheduling.MAX_JOBS", 1)
    client.post("/project/add", data={"type_id": str(fx.MOD_T2), "units": "20"})
    page = text(client.get("/plan").text)
    assert "Not scheduled:" in page and "Plan fewer units" in page
    assert "To buy" in page  # the rest of the plan still shows


def test_weekly_settings_round_trip(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    settings = state.settings.model_copy(deep=True)
    settings.weekly.standing_project = 7
    state.save_settings(settings)
    fields = dict(form_fields(client.get("/settings").text, "/settings"))
    assert fields["weekly_capital"] == "20000000000"
    fields.update(weekly_capital="5000000000", weekly_item_share_pct="40", weekly_max_changes="2")
    build_only = [("weekly_categories", "Module"), ("weekly_categories", "Ship")]
    build_only.append(("weekly_techs", "II"))
    client.post(
        "/settings",
        content=urlencode([*fields.items(), *build_only]),
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    # An amount past MAX_ISK is refused, and the settings stay as they were.
    huge = dict(fields, weekly_capital="1e999999")
    client.post(
        "/settings",
        content=urlencode(list(huge.items())),
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    weekly = state.settings.weekly
    assert (weekly.capital, weekly.max_item_share, weekly.max_changes) == (
        D(5_000_000_000), D("0.4"), 2,
    )  # fmt: skip
    assert weekly.standing_project == 7  # not on the form: kept
    assert (weekly.categories, weekly.techs) == (["Module", "Ship"], ["II"])
    # The choices show ticked on the form again, so saving it keeps them.
    again = form_fields(client.get("/settings").text, "/settings")
    assert [f for f in again if f[0] in ("weekly_categories", "weekly_techs")] == build_only
    # The market screen's defaults come back from the form unchanged.
    assert (weekly.skip_rigs, weekly.buy_intermediates) == (True, True)
    assert (weekly.max_price_premium, weekly.max_days_listed) == (D("1.1"), D(12))
    assert (weekly.min_days_traded, weekly.min_trend) == (20, D("0.6"))
    assert weekly.min_profit_per_job == 4_000_000
    assert weekly.min_profit_per_week == 100_000_000

    # Changed, and the two boxes unticked.
    fields = dict(form_fields(client.get("/settings").text, "/settings"))
    del fields["weekly_skip_rigs"], fields["weekly_buy_intermediates"]
    fields.update(
        weekly_max_premium_pct="120",
        weekly_max_days_listed="0",
        weekly_min_days_traded="25",
        weekly_min_trend_pct="50",
        weekly_min_profit_per_job="1000000",
        weekly_min_profit_per_week="250000000",
    )
    client.post(
        "/settings",
        content=urlencode(list(fields.items())),
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    weekly = state.settings.weekly
    assert (weekly.skip_rigs, weekly.buy_intermediates) == (False, False)
    assert (weekly.max_price_premium, weekly.max_days_listed) == (D("1.2"), 0)
    assert (weekly.min_days_traded, weekly.min_trend) == (25, D("0.5"))
    assert weekly.min_profit_per_job == 1_000_000
    assert weekly.min_profit_per_week == 250_000_000


def weekly_client(tmp_path: Path) -> TestClient:
    """A client whose item table is costed, with market history for two items."""
    from dataclasses import replace

    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    state.prices = replace(PRICES, units_per_day={fx.MOD_T2: D(50), fx.SHIP: D(20)})
    state.settings.weekly.min_profit_per_week = D(0)  # the fixture's items make little
    state._evaluate_all()
    return client


def test_invented_rows_keep_each_decryptor_as_a_variant(tmp_path: Path) -> None:
    client = weekly_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    row = next(r for r in state.results.rows if r.type_id == fx.MOD_T2)
    (other,) = row.variants
    assert other.decryptor != row.decryptor and other.type_id == fx.MOD_T2
    assert other.profit is not None and row.profit is not None and other.profit <= row.profit
    assert other.units_per_job and other.manufacturing_days is not None


def test_the_weekly_plan_shows_each_items_decryptor_and_its_copies(tmp_path: Path) -> None:
    from industrytool.web import weekly
    from industrytool.web.app import decryptor_label

    client = weekly_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    suggestion = weekly.suggest(state, state.settings, state.results.rows)
    (item,) = [i for i in suggestion.items() if i.type_id == fx.MOD_T2]
    row = suggestion.candidates.rows[fx.MOD_T2]
    assert item.decryptor == weekly.pinned_decryptor(row)
    page = text(client.get("/weekly").text)
    assert "Decryptor" in page
    assert decryptor_label(item.decryptor) in page
    copies = item.units // (row.units_per_job or 1)
    assert f"({copies} copies × {row.units_per_job})" in page  # noqa: RUF001
    assert decryptor_label("none") == "No decryptor" and decryptor_label("best") == ""
    assert decryptor_label("Augmentation Decryptor") == "Augmentation"


def test_weekly_page_suggests_and_checks(tmp_path: Path) -> None:
    client = weekly_client(tmp_path)
    page = text(client.get("/weekly").text)
    assert "Builds per week" in page
    assert "Damage Control II" in page and "Rifter" in page
    assert "Checked by the scheduler" in page
    assert "ISK tied up" in page
    assert "profitable item has no market history" in page  # the third fixture row


def test_weekly_suggestion_is_cut_until_it_fits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from industrytool.web import weekly

    client = weekly_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    settings = state.settings.model_copy(deep=True)
    full = weekly.suggest(state, settings, state.results.rows)
    assert full.fits and full.rounds == 1 and full.schedule is not None
    full_peak = full.schedule.peak_capital
    # The check allows half the ISK the full plan ties up, but the estimate ignores
    # the ISK limit, as if it had been far off: the first check fails and cuts.
    settings.weekly.capital = full_peak / 2
    real_limits = weekly.limits
    monkeypatch.setattr(weekly, "limits", lambda s: replace(real_limits(s), capital=full_peak * 10))
    cut = weekly.suggest(state, settings, state.results.rows)
    assert cut.fits and cut.rounds > 1 and cut.schedule is not None
    assert cut.schedule.peak_capital <= settings.weekly.capital
    assert sum(cut.allocation.steps.values()) < sum(full.allocation.steps.values())


def test_weekly_suggestion_uses_isk_the_estimate_wrongly_thought_tied_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from industrytool.engine.allocate import allocate, capital_per_step
    from industrytool.web import weekly

    client = weekly_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    settings = state.settings.model_copy(deep=True)
    full = weekly.suggest(state, settings, state.results.rows)
    assert full.fits and full.schedule is not None
    # Allow the ISK the full plan really ties up, but estimate each item's ISK at ten
    # times too much: the first pick stops early at the ISK limit.
    settings.weekly.capital = full.schedule.peak_capital
    settings.weekly.max_item_share = D(1)
    monkeypatch.setattr(
        "industrytool.web.weekly.capital_per_step", lambda *a: capital_per_step(*a) * 10
    )
    first = allocate(
        weekly.candidates(state.results.rows, settings).chosen, weekly.limits(settings)
    )
    assert sum(first.steps.values()) < sum(full.allocation.steps.values())
    # The check finds the real peak far lower and re-picks with the ISK scaled down.
    result = weekly.suggest(state, settings, state.results.rows)
    assert result.fits and result.rounds > 1 and result.schedule is not None
    assert result.allocation.steps == full.allocation.steps
    assert result.schedule.peak_capital <= settings.weekly.capital


def test_weekly_candidates_are_costed_at_their_weekly_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from industrytool.web import weekly

    client = weekly_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    monkeypatch.setattr(weekly, "start_sizing", lambda state: False)  # sized by hand below
    assert not weekly.sizes_current(state)
    assert "Still costing each candidate" in text(client.get("/weekly").text)

    weekly._size_all(state)
    assert weekly.sizes_current(state) and state.weekly_sizes
    rows = {r.type_id: r for r in state.results.rows}
    for type_id, size in state.weekly_sizes.items():
        assert size.units >= 1
        assert size.profit < rows[type_id].revenue  # per unit, after costs
    assert set(state.weekly_sizes) <= set(rows)
    assert "Still costing each candidate" not in text(client.get("/weekly").text)

    # New settings make the sizes stale until they are costed again.
    state.save_settings(state.settings.model_copy(deep=True))
    assert not weekly.sizes_current(state)


def test_weekly_page_shows_the_standing_plans_health(tmp_path: Path) -> None:
    client = weekly_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    client.post("/weekly/send")
    page = text(client.get("/weekly").text)
    section = page.split("Health of your weekly plan")[1].split("Suggested changes to")[0]
    # No history stored in the test database: both items are watched for it.
    assert section.count("no market history") == 2 and section.count("Watch") >= 2
    assert "Damage Control II" in section and "Rifter" in section
    assert state.settings.weekly.standing_project is not None
    assert "Weeks unsold" not in section  # no character logged in

    # A logged-in character with Damage Control IIs listed and in a hangar.
    project = state.settings.weekly.standing_project
    units = {i.type_id: i.units for i in state.projects().get(project).items}
    state.character_store().save(1, "Pilot", "o", [], "r")
    snapshots = state.snapshot_store()
    snapshots.save("character", 1, "orders", [
        {"order_id": 1, "type_id": fx.MOD_T2, "volume_remain": units[fx.MOD_T2] * 2,
         "price": 1.0, "location_id": fx.JITA_STATION}], 1, read_by=1)  # fmt: skip
    snapshots.save("character", 1, "assets", [
        {"item_id": 5, "location_id": fx.JITA_STATION, "location_flag": "Hangar",
         "type_id": fx.MOD_T2, "quantity": units[fx.MOD_T2] * 3, "is_singleton": False}],
        1, read_by=1)  # fmt: skip
    section = text(client.get("/weekly").text).split("Health of your weekly plan")[1]
    assert "Weeks unsold" in section
    # 2 cycles listed and 3 in the hangar, at a 7-day cycle: 5 weeks unsold.
    assert "5.0 weeks of your output unsold" in section


def test_rotating_an_item_out_of_the_standing_plan(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    client = weekly_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    client.post("/weekly/send")
    standing = state.settings.weekly.standing_project
    assert "Rotate out" in client.get("/weekly").text

    r = client.post("/weekly/rotate", data={"type_id": str(fx.SHIP)}, follow_redirects=False)
    assert r.status_code == 303
    project = state.projects().get(standing)
    assert [i.type_id for i in project.items] == [fx.MOD_T2]
    today = datetime.now(UTC).date()
    assert state.settings.weekly.benched == {fx.SHIP: today + timedelta(weeks=4)}
    page = text(client.get("/weekly").text)
    assert "Rotated out" in page and "Rifter" in page.split("Rotated out")[1]
    # It isn't suggested again while benched.
    from industrytool.web import weekly

    again = weekly.suggest(state, state.settings, state.results.rows)
    assert fx.SHIP not in again.allocation.steps
    assert again.candidates.screened.get("rotated out") == 1

    # Saving the settings form keeps the bench; the bench length is a setting.
    fields = dict(form_fields(client.get("/settings").text, "/settings"))
    fields["weekly_bench_weeks"] = "2"
    client.post(
        "/settings",
        content=urlencode(list(fields.items())),
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert state.settings.weekly.bench_weeks == 2
    assert fx.SHIP in state.settings.weekly.benched

    client.post("/weekly/unbench", data={"type_id": str(fx.SHIP)})
    assert state.settings.weekly.benched == {}
    assert "Rotated out" not in text(client.get("/weekly").text)


def test_routine_page_for_the_standing_plan(tmp_path: Path) -> None:
    client = weekly_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    assert "No weekly plan yet" in text(client.get("/routine").text)

    client.post("/weekly/send")
    page = text(client.get("/routine").text)
    assert "Daily jobs" in page and "Day 1" in page
    assert "multibuy text and hauls are on the Projects page" in page
    assert "Damage Control II" in page and "Rifter" in page
    assert "Batch" in page and "this cycle's" in page  # whose batch each job is
    assert "as if your hangars were empty" in page
    # Any project can be shown, and the picker names them.
    standing = state.settings.weekly.standing_project
    html = client.get(f"/routine?project={standing}").text
    assert "Day 1" in text(html)
    assert f'<option value="{standing}" selected>Weekly plan ' in html
    assert "(your weekly plan)" in html


def skill_read(**levels: int) -> dict[str, Any]:
    """An ESI skill list with these skills (fixture ids) trained."""
    ids = {"industry": fx.INDUSTRY, "mech": fx.MECH_ENG, "elec": fx.ELEC_ENG,
           "enc": fx.ENCRYPTION, "reactions": fx.REACTIONS}  # fmt: skip
    return {
        "skills": [
            {"skill_id": ids[k], "active_skill_level": v, "trained_skill_level": v}
            for k, v in levels.items()
        ]
    }


def test_routine_page_by_character(tmp_path: Path) -> None:
    client = weekly_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    client.post("/weekly/send")
    page = text(client.get("/routine?view=characters").text)
    assert "Log characters in on the Characters page" in page

    # Two characters, one slot of each kind each (no slot skills in the fixture).
    # The builder can't invent; the inventor has the best invention skills.
    snapshots = state.snapshot_store()
    state.character_store().save(1, "Builder", "o", [], "r")
    state.character_store().save(2, "Inventor", "o", [], "r")
    assert "No skills read for your characters yet" in text(
        client.get("/routine?view=characters").text
    )
    snapshots.save("character", 1, "skills", skill_read(industry=5, mech=1, reactions=1), 3, 1)
    snapshots.save("character", 2, "skills", skill_read(industry=5, mech=4, elec=4, enc=4), 4, 2)
    html = client.get("/routine?view=characters").text
    page = text(html)
    assert "Jobs per character" in page and "By day" in page
    assert '<input type="hidden" name="view" value="characters">' in html
    # Only the inventor has the encryption and both science skills; the chance shown is
    # the inventor's, next to the plan's (on the settings' skills).
    inventor = page[page.index("Inventor Day Slot") :]
    builder = page[page.index("Builder Day Slot") : page.index("Inventor Day Slot")]
    assert "Invent Damage Control II" in inventor and "Invent" not in builder
    assert "No decryptor" in inventor and "%" in inventor
    assert (
        "Copy Damage Control I Blueprint for Damage Control II" in builder
    )  # copies need no science skill
    assert "Damage Control I Blueprint" in builder  # the copy's source
    assert "invented copy, 10 runs" in page  # which copy a T2 build uses
    assert "Doesn't fit" not in page
    # Without the inventor's skills nobody can invent: shown, not dropped.
    snapshots.save("character", 2, "skills", skill_read(industry=5, mech=4), 2, 2)
    page = text(client.get("/routine?view=characters").text)
    assert "Doesn't fit" in page and "No character has the skills" in page
    unfit = page[page.index("Doesn't fit") : page.index("Builder Day Slot")]
    assert "Invent Damage Control II" in unfit
    # Per-kind totals and the day view stay.
    days = text(client.get("/routine").text)
    assert "Day 1" in days and "Jobs per character" not in days


def test_weekly_send_makes_the_standing_plan(tmp_path: Path) -> None:
    client = weekly_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    r = client.post("/weekly/send", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/plan?project=")
    standing = state.settings.weekly.standing_project
    project = state.projects().get(standing)
    assert project.name.startswith("Weekly plan ")
    assert {i.type_id for i in project.items} == {fx.MOD_T2, fx.SHIP}
    assert project.confidence == 0


def test_weekly_page_before_costing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    monkeypatch.setattr(state, "start_evaluate", lambda: False)  # stay uncosted
    assert "hasn't been costed yet" in text(client.get("/weekly").text)


def test_weekly_changes_to_the_standing_plan(tmp_path: Path) -> None:
    from industrytool.catalog.planning import ProjectItem

    client = weekly_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    client.post("/weekly/send")
    project = state.projects().get(state.settings.weekly.standing_project)
    best = {i.type_id: i.units for i in project.items}

    page = text(client.get("/weekly").text)
    assert "Suggested changes to" in page and "Ideal plan (starting over)" in page
    assert "No change would help" in page  # it is the best plan

    # Run fewer Damage Control IIs than the best plan, and an item with no history.
    project.items = [
        ProjectItem(fx.MOD_T2, 10, "best"),
        ProjectItem(fx.SHIP, best[fx.SHIP], "best"),
        ProjectItem(fx.REACTION_OUT, 3000, "best"),
    ]
    state.projects().save(project)
    page = text(client.get("/weekly").text)
    assert "Damage Control II 10" in page  # units now, then the suggestion
    assert "Kept as they are" in page and "Fullerides" in page
    assert "Apply these changes" in page

    client.post("/weekly/apply")
    after = {i.type_id: i.units for i in state.projects().get(project.project_id).items}
    assert after[fx.MOD_T2] == best[fx.MOD_T2]
    assert after[fx.REACTION_OUT] == 3000  # kept


def test_items_making_too_little_a_week_are_dropped_from_the_standing_plan(
    tmp_path: Path,
) -> None:
    client = weekly_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    client.post("/weekly/send")
    assert "drop" not in text(client.get("/weekly").text)
    # Now nothing makes enough a week to be worth building.
    state.settings.weekly.min_profit_per_week = D(10**12)
    page = text(client.get("/weekly").text)
    assert "too little profit a week, even at your full market share" in page
    assert page.count("drop: too little profit a week") == 2  # both items
    assert "Apply these changes" in page


def test_the_weekly_plan_invents_whole_copies(tmp_path: Path) -> None:
    from industrytool.catalog.planning import ProjectItem

    client = weekly_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    client.post("/weekly/send")
    project = state.projects().get(state.settings.weekly.standing_project)
    items = {i.type_id: (i.units, i.decryptor) for i in project.items}
    # A Damage Control II copy has 10 runs: whole copies, with the decryptor they're sized for.
    assert items[fx.MOD_T2] == (20, "none")
    assert items[fx.SHIP][1] == "best"  # not invented
    planned = state.plan(project)
    assert planned is not None
    assert [i.unused_runs for i in planned.plan.inventions] == [0]
    assert "20 (2 copies × 10)" in text(client.get("/weekly").text)  # noqa: RUF001

    # A plan with part of a copy is rounded on the next Apply, as no change of its own.
    project.items = [
        ProjectItem(fx.MOD_T2, 23, "best"),
        ProjectItem(fx.SHIP, items[fx.SHIP][0], "best"),
    ]
    state.projects().save(project)
    page = text(client.get("/weekly").text)
    assert "No change would help" in page
    assert "Also rounded to whole invented copies: Damage Control II 23 → 20" in page
    assert "Apply these changes" in page
    client.post("/weekly/apply")
    after = {
        i.type_id: (i.units, i.decryptor) for i in state.projects().get(project.project_id).items
    }
    assert after[fx.MOD_T2] == (20, "none")

    # Under half a copy stays as it is rather than growing to a whole copy.
    settings = state.settings.model_copy(deep=True)
    settings.weekly.max_changes = 0
    state.save_settings(settings)
    project.items = [ProjectItem(fx.MOD_T2, 4, "best")]
    state.projects().save(project)
    assert "Also rounded" not in text(client.get("/weekly").text)


def test_unsold_stock_is_built_less_until_it_sells(tmp_path: Path) -> None:
    client = weekly_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    client.post("/weekly/send")
    settings = state.settings.model_copy(deep=True)
    settings.weekly.max_changes = 0  # cuts and their undoing aren't changes
    state.save_settings(settings)
    project_id = state.settings.weekly.standing_project

    def units() -> dict[int, int]:
        return {i.type_id: i.units for i in state.projects().get(project_id).items}

    assert units()[fx.MOD_T2] == 20  # 2 copies of 10 a week

    # 32 Damage Control IIs in a hangar: 20 of them are the normal week, 12 more.
    state.character_store().save(1, "Pilot", "o", [], "r")
    state.snapshot_store().save("character", 1, "assets", [
        {"item_id": 5, "location_id": fx.JITA_STATION, "location_flag": "Hangar",
         "type_id": fx.MOD_T2, "quantity": 32, "is_singleton": False}], 1, read_by=1)  # fmt: skip
    page = text(client.get("/weekly").text)
    assert "Built less this week for unsold stock" in page
    assert "Damage Control II 20 → 10 (12 unsold)" in page
    client.post("/weekly/apply")
    assert units()[fx.MOD_T2] == 10
    assert state.settings.weekly.usual_units == {fx.MOD_T2: 20}
    # Still unsold next week: still built less, at the usual size's normal; nothing to apply.
    page = text(client.get("/weekly").text)
    assert "Damage Control II 20 → 10 (12 unsold)" in page
    assert "Apply these changes" not in page

    # Sold: back to the usual size.
    state.snapshot_store().save("character", 1, "assets", [], 1, read_by=1)
    page = text(client.get("/weekly").text)
    assert "Back to the usual size, as the unsold stock has sold: Damage Control II 20" in page
    client.post("/weekly/apply")
    assert units()[fx.MOD_T2] == 20
    assert state.settings.weekly.usual_units == {}


def test_a_change_doesnt_undo_a_cut_for_unsold_stock(tmp_path: Path) -> None:
    from dataclasses import replace

    client = weekly_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    client.post("/weekly/send")
    project_id = state.settings.weekly.standing_project

    def units() -> dict[int, int]:
        return {i.type_id: i.units for i in state.projects().get(project_id).items}

    assert units()[fx.MOD_T2] == 20
    # The market grows tenfold: the ideal plan would build far more Damage Control IIs.
    state.prices = replace(state.prices, units_per_day={fx.MOD_T2: D(500), fx.SHIP: D(20)})
    state._evaluate_all()
    # But 12 beyond the normal are unsold: this week it's built less, not more.
    state.character_store().save(1, "Pilot", "o", [], "r")
    state.snapshot_store().save("character", 1, "assets", [
        {"item_id": 5, "location_id": fx.JITA_STATION, "location_flag": "Hangar",
         "type_id": fx.MOD_T2, "quantity": 32, "is_singleton": False}], 1, read_by=1)  # fmt: skip
    client.post("/weekly/apply")
    assert units()[fx.MOD_T2] <= 10


def test_a_project_always_builds_its_listed_inputs(tmp_path: Path) -> None:
    """A project's always-build list beats the settings' Always buy, for that project only."""
    from industrytool.catalog.planning import ProjectItem
    from industrytool.store.project_store import Project

    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    settings = state.settings.model_copy(deep=True)
    settings.force_buy = [fx.MOD_T1]
    state.save_settings(settings)

    def built(project: Project) -> set[int]:
        planned = state.plan(project)
        assert planned is not None
        return {s.item.type_id for s in planned.plan.steps}

    items = [ProjectItem(fx.MOD_T2, 10, "best")]
    assert fx.MOD_T1 not in built(Project(0, "Bought", items))
    assert fx.MOD_T1 in built(Project(0, "Line", items, always_build=[fx.MOD_T1]))
    # And always buying beats the settings' Always build.
    settings = state.settings.model_copy(deep=True)
    settings.force_buy, settings.force_build = [], [fx.MOD_T1]
    state.save_settings(settings)
    assert fx.MOD_T1 in built(Project(0, "Built", items))
    assert fx.MOD_T1 not in built(Project(0, "Line", items, always_buy=[fx.MOD_T1]))
    assert state.settings.force_build == [fx.MOD_T1]  # the settings are unchanged


# -- production lines -----------------------------------------------------------------


def test_lines_page_suggests_checked_lines(tmp_path: Path) -> None:
    client = weekly_client(tmp_path)
    page = text(client.get("/lines").text)
    assert "Line 1:" in page and "Use this line" in page
    assert "Damage Control II" in page
    assert "ISK tied up" in page
    # The ISK per line defaults to a third of the weekly capital, and can be set.
    assert 'value="6,666,666,667"' in client.get("/lines").text
    assert 'value="5,000,000,000"' in client.get("/lines?isk=5,000,000,000").text
    assert 'value="6,666,666,667"' in client.get("/lines?isk=nonsense").text
    # Giant or odd amounts fall back to the default instead of building huge numbers.
    for odd in ("1e999999", "-5", "Infinity", "NaN", "1e16"):
        assert 'value="6,666,666,667"' in client.get(f"/lines?isk={odd}").text


def test_lines_page_before_costing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    monkeypatch.setattr(state, "start_evaluate", lambda: None)
    assert "hasn't been costed yet" in text(client.get("/lines").text)


def test_use_a_line(tmp_path: Path) -> None:
    client = weekly_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    response = client.post(
        "/lines/use",
        data={
            "item": [f"{fx.MOD_T2}:20", "999999999:5", "junk"],  # unknown and bad items dropped
            "build": [str(fx.MOD_T1), str(fx.TRITANIUM), "x"],  # only things with a recipe
            "buy": [str(fx.REACTION_OUT), str(fx.MOD_T1)],  # building wins over buying
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    project = state.projects().current()
    assert response.headers["location"] == f"/plan?project={project.project_id}"
    assert project.name == "Line: Damage Control II"
    assert [(i.type_id, i.units) for i in project.items] == [(fx.MOD_T2, 20)]
    assert project.always_build == [fx.MOD_T1]
    assert project.always_buy == [fx.REACTION_OUT]
    assert project.confidence == 0
    # Nothing valid: nothing saved.
    before = len(state.projects().list())
    client.post("/lines/use", data={"item": ["junk"]})
    assert len(state.projects().list()) == before


def test_settings_blueprints_npcs_do_not_sell(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    fields = dict(form_fields(client.get("/settings").text, "/settings"))
    fields["not_seeded"] = "Damage Control I\n"  # an item's name means its blueprint
    client.post(
        "/settings",
        content=urlencode(list(fields.items())),
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert state.settings.not_npc_seeded == [fx.MOD_T1_BP]
    # Shown back by name, so saving the form again keeps it.
    again = dict(form_fields(client.get("/settings").text, "/settings"))
    assert again["not_seeded"].strip() == "Damage Control I Blueprint"


def wait_for(state: Any, job: str) -> None:
    for _ in range(200):
        if not state.jobs[job].running:
            break
        time.sleep(0.02)
    assert not state.jobs[job].running and state.jobs[job].error is None


def test_character_login(tmp_path: Path) -> None:
    from urllib.parse import parse_qs, urlsplit

    from industrytool.config import SsoConfig
    from industrytool.engine.schedule import SlotKind
    from industrytool.esi.sso import SCOPES
    from tests.sso_fake import CLIENT_ID, LOGIN, FakeEsi, FakeLogin

    client = make_client(tmp_path)
    r = client.get("/characters")
    assert "Character login is off" in text(r.text)
    assert "Director" in r.text  # the corporation roles table

    state = client.app.state.app_state  # type: ignore[attr-defined]
    state.config.sso = SsoConfig(client_id=CLIENT_ID, login_url=LOGIN)
    fake = FakeLogin()
    fake.scopes = list(SCOPES)
    state.sso_transport = fake.transport()
    state.esi_transport = FakeEsi(fake, roles=["Factory_Manager"]).transport()
    assert "Add character" in client.get("/characters").text

    r = client.post("/sso/login", follow_redirects=False)
    assert r.status_code == 303
    to_eve = urlsplit(r.headers["location"])
    assert to_eve.netloc == "login.example"
    login_state = parse_qs(to_eve.query)["state"][0]

    r = client.get("/sso/callback", params={"code": "c", "state": "forged"})
    assert "unknown or expired" in text(client.get(r.url).text)

    r = client.get(
        "/sso/callback", params={"code": "c", "state": login_state}, follow_redirects=False
    )
    assert r.headers["location"].startswith("/characters?added=")
    wait_for(state, "characters")
    page = client.get(r.headers["location"]).text
    assert "Logged in Test O&#39;Pilot" in page
    assert 'data-ask="Forget the login of Test O&#39;Pilot?"' in page
    saved = state.character_store().get(fake.character_id)
    assert (saved.corporation_name, saved.roles) == ("Test Corp [TEST]", ("Factory_Manager",))
    assert saved.refresh_token == "refresh-2"  # renewed for the roles read
    read = text(page.split("Data read")[1].split("Corporation data")[0])
    # orders 1, jobs 2, assets 5, skills 2, blueprints 0, transactions 1, journal 3;
    # corp jobs 3, and nothing tried for the reads the role doesn't allow.
    mine = "Test O&#39;Pilot" + "".join(f" {n} just now" for n in (1, 2, 5, 2, 0, 1, 3))
    assert mine in read
    # The wallet reads went into the stored history, once each.
    wallet = state.wallet_store()
    assert [t.transaction_id for t in wallet.transactions()] == [7]
    assert [e.entry_id for e in wallet.journal()] == [72, 70, 71]
    assert state.record_wallets() == 0
    assert "Test Corp [TEST] — 3 just now — — —" in read
    corp = text(page.split("Corporation data")[1])
    assert "industry jobs Test O&#39;Pilot" in corp
    assert "assets nobody: needs Director" in corp

    # Hangars: named from EVE, and one of them made a build site's stock.
    hangars = text(client.get("/stock").text)
    assert "Jita IV - Moon 4 1 400" in hangars
    assert "KQK - Sotiyo 1 7" in hangars
    site = state.stock_sites()[0]
    client.post("/stock/locations", data={"site_60003760": site, "site_1035466617946": ""})
    assert state.stock()[site] == {34: 400}
    assert f"{site} from your hangars" in text(client.get("/stock").text)
    client.post("/stock/locations", data={"site_60003760": ""})
    assert site not in state.stock()
    # The structure: 7 Pyerite in the hangar, and 4 Damage Control II still being built.
    client.post("/stock/locations", data={"site_1035466617946": site})
    assert state.stock()[site] == {35: 7, fx.MOD_T2: 4}

    # The Week page: our jobs only (corporation job 12 is another member's).
    state.cheapest_sells = lambda settings: {fx.MOD_T2: D(100)}  # the hub's book
    week = text(client.get("/week").text)
    assert "Running now 1 0 0" in week
    assert "Damage Control II 4" in week  # left over: not in a standing plan here
    # To do: the Damage Control II order at 999,999 is above the hub's cheapest.
    assert "Damage Control II 999,999.00 100.00 3" in week
    client.post("/week/done")
    assert len(state.settings.weekly.week_marks) == 1
    assert "Finished last week" in text(client.get("/week").text)

    # A structure whose name failed before is tried again after a newer login.
    names = state.location_store()
    names.set_name(1035466617946, "")
    time.sleep(0.01)
    r = client.post("/sso/login", follow_redirects=False)
    again = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
    client.get("/sso/callback", params={"code": "c", "state": again})
    wait_for(state, "characters")
    assert names.names()[1035466617946][0] == "KQK - Sotiyo"

    # Skills and slots from the characters, once asked for.
    settings = state.settings.model_copy(deep=True)
    settings.skills.from_characters = settings.slots.from_characters = True
    state.save_settings(settings)
    state.apply_characters()
    skills = state.settings.skills
    assert skills.default_level == 0
    assert skills.levels == {"Industry": 4, "Advanced Industry": 2}
    assert state.settings.slots.counts() == dict.fromkeys(SlotKind, 1)  # no slot skills
    assert "2 trained skills" in text(client.get("/settings").text)

    # A revoked login is marked, not dropped.
    fake.refuse_refresh = True
    state.sessions.forget(fake.character_id)
    client.post("/characters/check")
    wait_for(state, "characters")
    assert "EVE refused the login: log in again." in text(client.get("/characters").text)

    # The state is used up: a replayed callback fails.
    r = client.get("/sso/callback", params={"code": "c", "state": login_state})
    assert "unknown or expired" in text(r.text)
    r = client.get("/sso/callback", params={"error": "access_denied"})
    assert "not finished" in text(r.text)

    client.post(f"/characters/{fake.character_id}/delete")
    assert state.character_store().list() == []
    assert state.snapshot_store().list() == []  # its corporation's too: no member left


def test_characters_are_read_regularly(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    waits: list[float] = []
    started: list[bool] = []

    class Stop:
        def wait(self, seconds: float) -> bool:
            waits.append(seconds)
            return len(waits) > 4  # stop on the fifth wait

    state._stop = Stop()

    def start() -> bool:
        started.append(True)
        return True

    state.start_character_check = start
    state._read_characters_regularly()
    assert started == []  # nobody logged in: nothing to read
    state.character_store().save(1, "Pilot", "o", [], "r")
    waits.clear()
    state._read_characters_regularly()
    assert waits[:3] == [60, 3540, 60] and len(started) == 2


def test_results_page(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    from industrytool.market import ledger

    client = weekly_client(tmp_path)
    state = client.app.state.app_state  # type: ignore[attr-defined]
    assert "Log characters in" in text(client.get("/results").text)
    assert 'href="/results"' in client.get("/week").text  # in the nav

    client.post("/weekly/send")
    state.character_store().save(1, "Pilot", "o", [], "r")
    page = text(client.get("/results").text)
    assert "No wallet history stored yet" in page
    assert "Damage Control II" in page and "Nothing sold" not in page  # plan items listed

    # Wallet reads, as the character check stores them.
    now = datetime.now(UTC)

    def at(days: float) -> str:
        return (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    snapshots = state.snapshot_store()
    snapshots.save("character", 1, "transactions", [
        {"transaction_id": 1, "date": at(1), "type_id": fx.MOD_T2, "quantity": 3,
         "unit_price": 1_234_567.5, "is_buy": False, "location_id": fx.JITA_STATION},
        {"transaction_id": 2, "date": at(2), "type_id": 34, "quantity": 1000,
         "unit_price": 5.0, "is_buy": True, "location_id": fx.JITA_STATION},
        {"transaction_id": 3, "date": at(10), "type_id": fx.MOD_T2, "quantity": 1,
         "unit_price": 1_000_000.0, "is_buy": False, "location_id": fx.JITA_STATION},
    ], 3, read_by=1)  # fmt: skip
    snapshots.save("character", 1, "journal", [
        {"id": 1, "date": at(1), "ref_type": "transaction_tax", "amount": -100_000.0},
        {"id": 2, "date": at(1), "ref_type": "brokers_fee", "amount": -50_000.0},
        {"id": 3, "date": at(1), "ref_type": "manufacturing", "amount": -25_000.0},
        {"id": 4, "date": at(1), "ref_type": "bounty_prizes", "amount": 9_000.0},
    ], 4, read_by=1)  # fmt: skip
    assert state.record_wallets() == 7
    assert state.record_wallets() == 0

    page = text(client.get("/results").text)
    # Sales 3,703,702.50 (full figures), purchases 5,000, fees; net leaves out the bounty.
    net = 3_703_702 - 5_000 - 50_000 - 100_000 - 25_000
    assert f"(so far) 3,703,702 5,000 50,000 100,000 25,000 0 {net:,} 9,000" in page
    assert "All 2 weeks" in page
    assert "bounty prizes 9,000" in page
    row = page.split("Items sold")[1].split("Damage Control II")[1]
    assert row.startswith(" 3 ")  # units sold
    assert "1,234,567.50" in row  # your average price
    forecasts = results.forecasts(
        state.settings,
        state.projects().get(state.settings.weekly.standing_project),
        state.results.rows,
        {},
    )
    assert fx.MOD_T2 in forecasts and forecasts[fx.MOD_T2].units_per_week > 0
    assert ledger.category("transaction_tax") == "sales_tax"

    # The older week, chosen by its link.
    older = text(client.get("/results?week=1").text).split("Items sold")[1]
    assert "Damage Control II 1 " in older
    assert client.get("/results?week=99").status_code == 200

    r = client.post("/results/refresh", follow_redirects=False)
    assert r.headers["location"] == "/results"
