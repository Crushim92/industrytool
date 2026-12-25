"""FastAPI app: the item table, item details, settings and data status."""

from __future__ import annotations

import time
from collections import Counter, defaultdict
from collections.abc import Iterable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from fastapi import FastAPI, Form, Query, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from starlette.datastructures import QueryParams

from industrytool.catalog import scheduling
from industrytool.catalog.blueprint_needs import blueprint_needs
from industrytool.catalog.catalog import Catalog
from industrytool.catalog.facilities import SettingsError
from industrytool.catalog.planning import (
    BEST,
    MAX_UNITS,
    PlannedProject,
    ProjectItem,
    decryptor_options,
)
from industrytool.catalog.scheduling import TooManyJobs, schedule_plan, sell_days
from industrytool.catalog.settings import (
    INPUT_MODES,
    MAX_ISK,
    MAX_RUNS,
    BlueprintOverride,
    FacilitySettings,
    PriceSide,
    Settings,
    ShipClass,
    input_mode,
    set_input_mode,
)
from industrytool.config import Config
from industrytool.engine.build import Decision
from industrytool.engine.depth import Walk
from industrytool.engine.plan import PlanError
from industrytool.engine.schedule import SlotKind
from industrytool.engine.types import Activity
from industrytool.esi.character_data import (
    CHARACTER,
    CHARACTER_DATASETS,
    CORPORATION,
    CORPORATION_DATASETS,
)
from industrytool.esi.characters import corporation_reads
from industrytool.esi.sso import (
    CHARACTER_SCOPES,
    CORPORATION_ROLES,
    ORDERS_SCOPE,
    WALLETS_SCOPE,
    SsoError,
)
from industrytool.market.sales import undercut_orders
from industrytool.stock.jobs import on_the_way, week_report
from industrytool.store.project_store import Project, ProjectStore
from industrytool.web import lines, results, weekly
from industrytool.web.state import AppState, Row

HERE = Path(__file__).parent
# Host names the app answers to. Any other Host header is refused, which blocks DNS
# rebinding (a web page whose domain points at 127.0.0.1).
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
SORTABLE = {
    "name",
    "group",
    "category",
    "tech",
    "seconds",
    "on_market",
    "units_per_day",
    "runs",
    "quantity",
    "roi",
    "cost",
    "excess",
    "shipping",
    "revenue",
    "fees",
    "profit",
    "isk_per_hour",
    "isk_per_m3",
    "slot_days",
    "isk_per_slot_day",
    "lead_days",
    "days_to_sell",
    "roi_per_day",
    "me",
    "te",
}
# Runs offered in each row's Runs dropdown; "Other…" takes any number.
RUN_CHOICES = (1, 5, 10, 20, 50, 100)
# Trade hubs: (label, region id, station id). Ids from the SDE (npcStations).
HUBS = [
    ("Jita IV - Moon 4 - Caldari Navy Assembly Plant", 10000002, 60003760),
    ("Amarr VIII (Oris) - Emperor Family Academy", 10000043, 60008494),
    ("Dodixie IX - Moon 20 - Federation Navy Assembly Plant", 10000032, 60011866),
    ("Rens VI - Moon 8 - Brutor Tribe Treasury", 10000030, 60004588),
    ("Hek VIII - Moon 12 - Boundless Creation Factory", 10000042, 60005686),
]


# -- formatting -------------------------------------------------------------------


def isk(value: Decimal | None, places: int = 2) -> str:
    return "" if value is None else f"{value:,.{places}f}"


def pct(value: Decimal | None) -> str:
    return "" if value is None else f"{value * 100:,.1f}%"


def duration(seconds: Decimal | int | None) -> str:
    if seconds is None:
        return ""
    s = int(seconds)
    days, rem = divmod(s, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    return (f"{days}d " if days else "") + f"{hours:02}:{minutes:02}:{secs:02}"


# What each kind of job slot is called on the pages.
SLOT_LABELS = {
    SlotKind.MANUFACTURING.value: "Manufacturing",
    SlotKind.REACTION.value: "Reactions",
    SlotKind.SCIENCE.value: "Copy & invent",
}


def cycle(days: Decimal | int) -> str:
    """The plan's cycle in words: "week" for 7 days, else "14-day cycle"."""
    return "week" if days == 7 else f"{days:g}-day cycle"


def staleness(timestamp: float | None) -> str:
    """CSS class for the prices' age: fresh, stale (1 h+) or old (6 h+)."""
    if timestamp is None:
        return "old"
    hours = (time.time() - timestamp) / 3600
    return "old" if hours >= 6 else "stale" if hours >= 1 else "fresh"


def age(timestamp: float | None) -> str:
    if timestamp is None:
        return "never"
    minutes = int((time.time() - timestamp) // 60)
    if minutes < 1:
        return "just now"
    if minutes < 120:
        return f"{minutes} min ago"
    return f"{minutes // 60} h ago"


# -- filtering --------------------------------------------------------------------


def decryptor_label(choice: str) -> str:
    """A project item's decryptor choice, for a page: blank when not invented."""
    if choice == BEST:
        return ""
    if choice == "none":
        return "No decryptor"
    return choice.removesuffix(" Decryptor")


def _units_per_copy(state: AppState, *projects: Iterable[ProjectItem]) -> dict[int, int]:
    """Invented item -> units one invented copy makes (all its runs), from the item table.

    An item in ``projects`` with a decryptor chosen uses that decryptor's copies.
    """
    chosen = {i.type_id: i.decryptor for items in projects for i in items}
    with state.lock:
        rows = list(state.results.rows)
    out: dict[int, int] = {}
    for r in rows:
        wanted = chosen.get(r.type_id)
        match = next(
            (v for v in (r, *r.variants) if wanted and weekly.pinned_decryptor(v) == wanted), r
        )
        if match.units_per_job:
            out[r.type_id] = match.units_per_job
    return out


def _truthy(value: str | None) -> bool:
    return value in ("1", "on", "true", "yes")


DEFAULT_MIN_ON_MARKET = 2  # one lone sell order is usually not a real market


def min_on_market(params: Any) -> int:
    """Units for sale at the hub an item needs to be listed; absent = the default."""
    raw = params.get("min_market")
    if raw is None:
        return DEFAULT_MIN_ON_MARKET
    try:
        return max(0, int(raw.strip() or 0))
    except ValueError:
        return DEFAULT_MIN_ON_MARKET


def filter_rows(rows: Iterable[Row], params: Any, settings: Settings) -> list[Row]:
    q = (params.get("q") or "").strip().lower()
    min_market = min_on_market(params)
    cats = set(params.getlist("cat"))
    techs = set(params.getlist("tech"))
    sizes = set(params.getlist("size"))
    show_unowned = _truthy(params.get("unowned"))
    show_flagged = _truthy(params.get("flagged"))
    favorites_only = _truthy(params.get("favorites"))
    favorites, blacklist = set(settings.favorites), set(settings.blacklist)
    result = []
    for row in rows:
        if row.type_id in blacklist and not favorites_only:
            continue
        if favorites_only and row.type_id not in favorites:
            continue
        if q and q not in row.name.lower() and q not in row.group.lower():
            continue
        if cats and row.category not in cats:
            continue
        if techs and row.tech not in techs:
            continue
        if sizes and row.ship_class not in sizes:
            continue
        # Capital and supercapital ships always show, for their build cost, even
        # without an owned blueprint, a sell price or orders at the hub.
        if row.category == "Ship" and row.ship_class != "standard":
            result.append(row)
            continue
        if not row.obtainable and not show_unowned:
            continue
        thin = (row.on_market or 0) < min_market and not row.average_price
        if thin and row.type_id not in favorites:
            continue
        if row.flags and not show_flagged:
            continue
        result.append(row)
    return result


def sort_rows(rows: list[Row], key: str, descending: bool) -> list[Row]:
    if key not in SORTABLE:
        key = "profit"
    present = [r for r in rows if getattr(r, key) is not None]
    missing = [r for r in rows if getattr(r, key) is None]
    present.sort(key=lambda r: getattr(r, key), reverse=descending)
    return present + missing


# -- app --------------------------------------------------------------------------


def _host_name(netloc: str) -> str:
    """Host name of a Host header or URL netloc, without port or IPv6 brackets."""
    return (urlsplit("//" + netloc).hostname or "").lower()


def request_refusal(method: str, headers: Any, allowed_hosts: frozenset[str]) -> str | None:
    """Why a request must be refused, or None to let it through.

    Every request must name an allowed host. A request that changes something must
    also come from this app's own pages: another site's page could otherwise submit
    a form to it (cross-site request forgery).
    """
    host = headers.get("host", "")
    if _host_name(host) not in allowed_hosts:
        return "unknown host"
    if method not in UNSAFE_METHODS:
        return None
    origin = headers.get("origin")
    if origin is not None:
        return None if urlsplit(origin).netloc.lower() == host.lower() else "cross-site request"
    if headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
        return "cross-site request"
    return None


def create_app(
    config: Config,
    *,
    start_background: bool = True,
    allowed_hosts: Iterable[str] = (),
) -> FastAPI:
    """The web app. ``allowed_hosts`` adds host names to localhost's."""
    state = AppState(config)
    hosts = LOCAL_HOSTS | {h.strip("[]").lower() for h in allowed_hosts}

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> Any:
        if start_background:
            state.start_scheduler()
            if state.needs_evaluation():
                state.start_evaluate()
        yield
        state.stop()

    app = FastAPI(title="industrytool", lifespan=lifespan)
    app.state.app_state = state

    @app.middleware("http")
    async def same_origin_only(request: Request, call_next: Any) -> Response:
        refusal = request_refusal(request.method, request.headers, hosts)
        if refusal is not None:
            return PlainTextResponse(f"Refused: {refusal}.", status_code=403)
        response: Response = await call_next(request)
        return response

    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    # Changes whenever a static file does, so browsers never use a stale copy.
    asset_version = str(int(max(f.stat().st_mtime for f in (HERE / "static").iterdir())))
    templates.env.globals["asset_version"] = asset_version
    templates.env.globals["run_choices"] = RUN_CHOICES
    templates.env.globals["max_runs"] = MAX_RUNS
    templates.env.globals["max_units"] = MAX_UNITS
    templates.env.globals["slot_label"] = SLOT_LABELS
    templates.env.globals["decryptor_label"] = decryptor_label
    templates.env.filters.update(
        isk=isk, pct=pct, duration=duration, age=age, staleness=staleness, cycle=cycle
    )

    def render(request: Request, name: str, **context: Any) -> HTMLResponse:
        with state.lock:
            static = state.static
            prices = state.prices
        context.update(
            state=state,
            jobs=state.jobs,
            sde_release=static.release.get("release") if static else None,
            prices_at=prices.as_of if prices else None,
        )
        return templates.TemplateResponse(request, name, context)

    # -- item table ---------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        if state.needs_evaluation():
            state.start_evaluate()
        params = request.query_params
        with state.lock:
            rows = list(state.results.rows)
            settings = state.settings
        all_categories = sorted({r.category for r in rows})
        all_techs = sorted({r.tech for r in rows})
        filtered = filter_rows(rows, params, settings)
        min_market = min_on_market(params)
        thin = 0
        if min_market:
            loose = QueryParams(
                [
                    *((k, v) for k, v in params.multi_items() if k != "min_market"),
                    ("min_market", "0"),
                ]
            )
            thin = len(filter_rows(rows, loose, settings)) - len(filtered)
        sort = params.get("sort") or "profit"
        descending = params.get("dir", "desc") != "asc"
        shown = sort_rows(filtered, sort, descending)
        limit = int(params.get("limit") or 300)

        base = [(k, v) for k, v in params.multi_items() if k not in ("sort", "dir")]

        def sort_link(column: str) -> str:
            new_dir = "asc" if (column == sort and descending) else "desc"
            return "?" + urlencode([*base, ("sort", column), ("dir", new_dir)])

        return render(
            request,
            "index.html",
            rows=shown[:limit],
            total=len(filtered),
            all_rows=len(rows),
            limit=limit,
            params=params,
            min_market=min_market,
            thin=thin,
            categories=all_categories,
            techs=all_techs,
            sizes=[c.value for c in ShipClass],
            sort=sort,
            descending=descending,
            sort_link=sort_link,
            favorites=set(settings.favorites),
            settings=settings,
            decryptors=state.decryptor_names(),
            input_modes=INPUT_MODES,
            current_mode=input_mode(settings),
            more_link="?"
            + urlencode(
                [
                    *[(k, v) for k, v in params.multi_items() if k != "limit"],
                    ("limit", str(limit + 500)),
                ]
            ),
            query=str(request.url.query),
        )

    @app.get("/api/status")
    def status() -> JSONResponse:
        with state.lock:
            computed_at = state.results.computed_at
        return JSONResponse(
            {
                name: {
                    "running": job.running,
                    "message": job.message,
                    "error": job.error,
                    "done": job.done,
                    "total": job.total,
                }
                for name, job in state.jobs.items()
            }
            | {"computed_at": computed_at, "stale": state.needs_evaluation()}
        )

    @app.post("/decryptor")
    def set_decryptor(decryptor: str = Form(...), back: str = Form("")) -> Response:
        """Decryptor for the whole item table: optimal (maximize profit), none, or one."""
        if decryptor in ("optimal", "none") or decryptor in state.decryptor_names():
            settings = state.settings.model_copy(deep=True)
            settings.invention.decryptor = decryptor
            state.save_settings(settings)
        return RedirectResponse("/" + (f"?{back}" if back else ""), status_code=303)

    @app.post("/input-mode")
    def set_mode(mode: str = Form(...), back: str = Form("")) -> Response:
        """Build or buy inputs, for the item table and plans: cheapest, build or buy."""
        if mode in INPUT_MODES:
            settings = state.settings.model_copy(deep=True)
            set_input_mode(settings, mode)
            state.save_settings(settings)
        return RedirectResponse("/" + (f"?{back}" if back else ""), status_code=303)

    @app.post("/item/{type_id}/runs")
    def set_runs(type_id: int, runs: str = Form(...), back: str = Form("")) -> Response:
        """Runs to cost one item at, from the table; only its row is re-costed."""
        if runs.strip().isdigit():
            state.set_runs(type_id, int(runs))
        return RedirectResponse("/" + (f"?{back}" if back else ""), status_code=303)

    @app.post("/refresh-prices")
    def refresh_prices(back: str = Form(""), next: str = Form("")) -> Response:
        state.start_price_refresh()
        if next.startswith("/") and not next.startswith("//"):
            return RedirectResponse(next, status_code=303)
        return RedirectResponse("/" + (f"?{back}" if back else ""), status_code=303)

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        return RedirectResponse("/static/favicon.svg", status_code=301)

    @app.post("/recompute")
    def recompute(back: str = Form("")) -> Response:
        state.start_evaluate()
        return RedirectResponse("/" + (f"?{back}" if back else ""), status_code=303)

    # -- item detail -----------------------------------------------------------------

    @app.get("/item/{type_id}", response_class=HTMLResponse)
    def item(request: Request, type_id: int) -> HTMLResponse:
        result, catalog = state.evaluate_one(type_id)
        if result is None or catalog is None:
            return HTMLResponse("<p class='muted'>Cannot be built with the current data.</p>")
        ev = result.evaluation
        settings = state.settings
        bp_id = ev.plan.blueprint_type_id if ev else None
        override = settings.blueprints.get(bp_id) if bp_id is not None else None
        prices = catalog.prices
        return render(
            request,
            "item.html",
            result=result,
            ev=ev,
            catalog=catalog,
            override=override,
            runs=settings.runs.get(type_id, 1),
            favorite=type_id in settings.favorites,
            blacklisted=type_id in settings.blacklist,
            force_buy=set(settings.force_buy),
            force_build=set(settings.force_build),
            market={
                "buy_price": catalog.buy_price.get(type_id),
                "sell_price": catalog.sell_price.get(type_id),
                "sell_average": type_id in catalog.sell_from_average,
                "adjusted": prices.adjusted.get(type_id),
                "average": prices.average.get(type_id),
                "on_market": prices.sell_volume.get(type_id),
            },
            Decision=Decision,
            buildable={
                line.item.type_id
                for line in (ev.pooled.plan.purchases if ev and ev.pooled else ())
                if catalog.recipe(line.item.type_id) is not None
            },
        )

    @app.post("/item/{type_id}/settings")
    def item_settings(
        type_id: int,
        runs: int = Form(1),
        me: str = Form(""),
        te: str = Form(""),
        back: str = Form(""),
    ) -> Response:
        settings = state.settings.model_copy(deep=True)
        settings.runs[type_id] = max(1, min(runs, MAX_RUNS))
        result, _ = state.evaluate_one(type_id)
        if result is not None and result.evaluation is not None and me != "" and te != "":
            plan = result.evaluation.plan
            bp_id = plan.blueprint_type_id
            # The panel shows the ME/TE in use, maybe from your character's original.
            # Sent back unchanged, it isn't set by hand: later research still counts.
            by_hand = bp_id in settings.blueprints or (int(me), int(te)) != (plan.me, plan.te)
            invented = bool(state.static and state.static.inventors.get(bp_id))
            if by_hand and not invented:  # invented copies get ME/TE from the decryptor
                settings.blueprints[bp_id] = BlueprintOverride(me=int(me), te=int(te))
        state.save_settings(settings)
        return RedirectResponse("/" + (f"?{back}" if back else ""), status_code=303)

    @app.post("/item/{type_id}/toggle")
    def item_toggle(type_id: int, what: str = Form(...), back: str = Form("")) -> Response:
        settings = state.settings.model_copy(deep=True)
        lists = {
            "favorite": settings.favorites,
            "blacklist": settings.blacklist,
            "force_buy": settings.force_buy,
            "force_build": settings.force_build,
        }
        target = lists.get(what)
        if target is not None:
            if type_id in target:
                target.remove(type_id)
            else:
                target.append(type_id)
                if what == "force_buy" and type_id in settings.force_build:
                    settings.force_build.remove(type_id)
                if what == "force_build" and type_id in settings.force_buy:
                    settings.force_buy.remove(type_id)
            state.save_settings(settings)
        return RedirectResponse("/" + (f"?{back}" if back else ""), status_code=303)

    # -- stockpiles ----------------------------------------------------------------------

    def stock_page(request: Request, site: str, report: Any = None) -> HTMLResponse:
        sites = state.stock_sites()
        stock = state.stock()
        static = state.static
        with state.lock:
            prices = dict(state.prices.buy) if state.prices else {}
        summary = []
        for name in sites:
            items = stock.get(name, {})
            value = sum((prices.get(t, Decimal(0)) * q for t, q in items.items()), Decimal(0))
            summary.append((name, len(items), value, name in stock))
        selected = site if site in sites else (sites[0] if sites else "")
        rows = []
        if static is not None:
            for type_id, qty in stock.get(selected, {}).items():
                info = static.types.get(type_id)
                price = prices.get(type_id)
                rows.append(
                    (
                        info.item.name if info else f"type {type_id}",
                        info.group_name if info else "",
                        qty,
                        price,
                        price * qty if price is not None else None,
                    )
                )
        rows.sort()
        assigned = state.location_store().sites()
        names = state.location_store().names()
        held = state.hangars()
        coming = on_the_way(state.industry_jobs())
        hangars = []
        for location_id in set(held) | set(coming) | set(assigned):
            units = held.get(location_id, Counter())
            value = sum((prices.get(t, Decimal(0)) * q for t, q in units.items()), Decimal(0))
            name = names.get(location_id, ("", 0.0))[0] or _unnamed(location_id)
            hangars.append(
                (
                    name,
                    location_id,
                    len(units),
                    sum(units.values()),
                    value,
                    assigned.get(location_id, ""),
                    sum(coming.get(location_id, Counter()).values()),
                )
            )
        hangars.sort(key=lambda h: (not h[5], -h[4]))
        return render(
            request,
            "stock.html",
            hangars=hangars,
            from_eve=set(assigned.values()),
            summary=summary,
            selected=selected,
            rows=rows,
            report=report,
            updated=state._stock_store().sites().get(selected),
        )

    @app.get("/stock", response_class=HTMLResponse)
    def stock_view(request: Request, site: str = "") -> HTMLResponse:
        return stock_page(request, site)

    @app.post("/stock", response_class=HTMLResponse)
    def stock_save(
        request: Request,
        site: str = Form(...),
        text: str = Form(""),
        mode: str = Form("replace"),
    ) -> Response:
        if site not in state.stock_sites():
            return PlainTextResponse(f"No build site called {site!r}.", status_code=400)
        report = state.save_stock(site, text, add=mode == "add")
        return stock_page(request, site, report)

    @app.post("/stock/locations")
    async def stock_locations(request: Request) -> Response:
        form = await request.form()
        sites = set(state.stock_sites())
        # A hangar the form doesn't list (the page was opened before) keeps its facility.
        chosen = {loc: s for loc, s in state.location_store().sites().items() if s in sites}
        for key, value in form.items():
            if key.startswith("site_") and key[5:].isdigit():
                chosen[int(key[5:])] = str(value) if value in sites else ""
        state.set_stock_locations(chosen)
        return RedirectResponse("/stock", status_code=303)

    @app.post("/stock/delete")
    def stock_delete(site: str = Form(...)) -> Response:
        state.delete_stock(site)
        return RedirectResponse("/stock", status_code=303)

    # -- projects and build plans ------------------------------------------------------

    def current_or_new(store: ProjectStore) -> Project:
        return store.current() or store.create("Project 1")

    @app.post("/project/add")
    async def project_add(request: Request) -> Response:
        """Add items (with the item table's quantities) to the current project."""
        form = await request.form()
        type_ids = [int(str(v)) for v in form.getlist("type_id")]
        back = str(form.get("back") or "")
        units = str(form.get("units") or "")
        store = state.projects()
        project = current_or_new(store)
        store.add(
            project,
            [(t, int(units) if units else state.row_quantity(t)) for t in type_ids],
        )
        if form.get("go"):
            return RedirectResponse(f"/plan?project={project.project_id}", status_code=303)
        kept = [(k, v) for k, v in parse_qsl(back) if k not in ("added", "project")]
        query = urlencode([*kept, ("added", str(len(type_ids))), ("project", project.name)])
        return RedirectResponse("/?" + query, status_code=303)

    @app.post("/project/new")
    def project_new(name: str = Form("")) -> Response:
        project = state.projects().create(name)
        return RedirectResponse(f"/plan?project={project.project_id}", status_code=303)

    @app.post("/project/{project_id}/delete")
    def project_delete(project_id: int) -> Response:
        state.projects().delete(project_id)
        return RedirectResponse("/plan", status_code=303)

    @app.post("/project/{project_id}")
    async def project_save(request: Request, project_id: int) -> Response:
        form = await request.form()
        store = state.projects()
        project = store.get(project_id)
        if project is None:
            return RedirectResponse("/plan", status_code=303)
        error = ""
        try:
            project.name = str(form.get("name") or project.name).strip() or project.name
            removed = {int(str(v)) for v in form.getlist("remove")}
            items = []
            for t, u, d in zip(
                form.getlist("item_type"),
                form.getlist("item_units"),
                form.getlist("item_decryptor"),
                strict=True,
            ):
                type_id = int(str(t))
                if type_id not in removed:
                    items.append(ProjectItem(type_id, max(1, int(str(u))), str(d)))
            project.items = items
            project.sites = [str(s) for s in form.getlist("site")]
            project.build_all = bool(form.get("build_all"))
            confidence = Decimal(str(form.get("confidence") or "90"))
            if not 0 <= confidence < 100:
                raise ValueError("confidence must be from 0 up to (not including) 100%")
            project.confidence = confidence
            new_name = str(form.get("add_item") or "").strip()
            if new_name:
                static = state.static
                type_id_new = static.find_type(new_name) if static else None
                if type_id_new is None:
                    error = f"No item called {new_name!r}."
                else:
                    store.add(project, [(type_id_new, int(str(form.get("add_units") or 1)))])
        except (ValueError, InvalidOperation) as exc:
            error = str(exc)
        if not error or project.items:
            store.save(project)
        suffix = "&" + urlencode({"error": error}) if error else ""
        return RedirectResponse(f"/plan?project={project_id}{suffix}", status_code=303)

    @app.get("/plan", response_class=HTMLResponse)
    def plan_view(request: Request, project: int = 0, error: str = "") -> HTMLResponse:
        store = state.projects()
        current = store.get(project) if project else store.current()
        static = state.static
        sites = state.stock_sites()
        planned = None
        if current is not None and current.items and not error:
            try:
                planned = state.plan(current)
            except PlanError as exc:
                error = str(exc)
            if planned is None and not error:
                error = "Load static data and prices first (see Data)."
        catalog = state.catalog()
        days = (
            sell_days(planned, catalog.prices, catalog.settings.market.market_share)
            if planned and catalog
            else {}
        )
        schedule, schedule_error = None, ""
        if planned is not None:
            try:
                schedule = schedule_plan(planned, state.settings.slots, days)
            except TooManyJobs as exc:
                schedule_error = str(exc)
        needs = (
            blueprint_needs(
                planned.plan,
                catalog,
                state.owned_originals(),
                schedule.steady.schedule.placed if schedule else None,
                state.settings.slots.logins(),
            )
            if planned is not None and catalog is not None
            else []
        )
        return render(
            request,
            "plan.html",
            blueprints=needs,
            global_build_all=state.settings.build_all,
            projects=store.list(),
            project=current,
            names={
                i.type_id: static.types[i.type_id].item.name
                for i in (current.items if current else [])
                if static is not None and i.type_id in static.types
            },
            inventable={
                i.type_id
                for i in (current.items if current else [])
                if catalog is not None
                and (r := catalog.recipe(i.type_id)) is not None
                and catalog.static.inventors.get(r.blueprint_type_id)
            },
            decryptors=[d.name for d in catalog.decryptors] if catalog else [],
            decryptor_profits=_decryptor_profits(state, current),
            sites=sites,
            chosen=set(sites if current is None or current.sites is None else current.sites),
            error=error,
            planned=planned,
            products=sorted({e.info.item.name for e in catalog.entries()}) if catalog else [],
            multibuy=_multibuy(planned) if planned else {},
            combined=_combined_purchases(planned) if planned else [],
            depth=_depth_rows(planned) if planned else [],
            sell_days=days,
            schedule=schedule,
            schedule_error=schedule_error,
        )

    # -- weekly plan ---------------------------------------------------------------------

    def weekly_suggestion() -> weekly.Suggestion | None:
        with state.lock:
            rows = list(state.results.rows)
            settings = state.settings
        if not rows:
            return None
        return weekly.suggest(state, settings, rows)

    def standing_project() -> Project | None:
        project_id = state.settings.weekly.standing_project
        project = state.projects().get(project_id) if project_id else None
        # Every item can be cut to none until its unsold stock sells: still the plan.
        cut = state.settings.weekly.usual_units
        return project if project is not None and (project.items or cut) else None

    def weekly_changes() -> weekly.Changes | None:
        standing = standing_project()
        with state.lock:
            rows = list(state.results.rows)
            settings = state.settings
        if standing is None or not rows:
            return None
        return weekly.standing_changes(state, settings, rows, standing)

    @app.get("/weekly", response_class=HTMLResponse)
    def weekly_view(request: Request) -> HTMLResponse:
        if state.needs_evaluation():
            state.start_evaluate()
        elif not state.jobs["evaluate"].running:
            weekly.start_sizing(state)
        changes = weekly_changes()
        suggestion = changes.target if changes else weekly_suggestion()
        health = (
            weekly.standing_health(state, state.settings, state.results.rows, changes.standing)
            if changes
            else []
        )
        static = state.static
        return render(
            request,
            "weekly.html",
            suggestion=suggestion,
            changes=changes,
            sized=weekly.sizes_current(state),
            health=health,
            own=any(h.sales is not None for h in health),
            unread=_unread_sales(state),
            benched=sorted(
                (t, until)
                for t, until in state.settings.weekly.benched.items()
                if until > datetime.now(UTC).date()
            ),
            names=({t: info.item.name for t, info in static.types.items()} if static else {}),
            # The ideal plan may use other decryptors than the plan you run.
            per_copy=_units_per_copy(state, changes.items() if changes else ()),
            ideal_per_copy=_units_per_copy(state, suggestion.items() if suggestion else ()),
            settings=state.settings,
        )

    @app.post("/weekly/apply")
    def weekly_apply() -> Response:
        """Make the suggested changes to the standing weekly plan."""
        changes = weekly_changes()
        if changes is None:
            return RedirectResponse("/weekly", status_code=303)
        project = changes.standing
        items = changes.items()
        project.always_build, project.always_buy = weekly.plan_inputs(
            state, state.settings, project, (i.type_id for i in items)
        )
        project.items = items
        state.projects().save(project)
        if changes.usual_record != state.settings.weekly.usual_units:
            settings = state.settings.model_copy(deep=True)
            settings.weekly.usual_units = changes.usual_record
            state.save_settings(settings)
        return RedirectResponse(f"/plan?project={project.project_id}", status_code=303)

    @app.post("/weekly/rotate")
    def weekly_rotate(type_id: int = Form(...)) -> Response:
        """Take an item out of the standing plan and bench it for some weeks."""
        settings = state.settings.model_copy(deep=True)
        today = datetime.now(UTC).date()
        settings.weekly.benched = {
            t: until for t, until in settings.weekly.benched.items() if until > today
        }
        settings.weekly.benched[type_id] = today + timedelta(weeks=settings.weekly.bench_weeks)
        settings.weekly.usual_units.pop(type_id, None)
        standing = standing_project()
        if standing is not None:
            standing.items = [i for i in standing.items if i.type_id != type_id]
            state.projects().save(standing)
        state.save_settings(settings)
        return RedirectResponse("/weekly", status_code=303)

    @app.post("/weekly/unbench")
    def weekly_unbench(type_id: int = Form(...)) -> Response:
        """Let a rotated-out item be suggested again now."""
        settings = state.settings.model_copy(deep=True)
        if settings.weekly.benched.pop(type_id, None) is not None:
            state.save_settings(settings)
        return RedirectResponse("/weekly", status_code=303)

    @app.post("/weekly/send")
    def weekly_send() -> Response:
        """Save the suggestion as a project and make it the standing weekly plan: the
        ideal plan the page shows, which counts your unsold stock when there is a plan."""
        changes = weekly_changes()
        suggestion = changes.target if changes else weekly_suggestion()
        if suggestion is None or not suggestion.allocation.steps:
            return RedirectResponse("/weekly", status_code=303)
        store = state.projects()
        project = store.create(f"Weekly plan {time.strftime('%Y-%m-%d', time.gmtime())}")
        project.items = suggestion.items()
        project.confidence = Decimal(0)  # a running operation: expected invention attempts
        project.always_build, project.always_buy = weekly.chain_choices(
            state, state.settings, (i.type_id for i in project.items)
        )
        store.save(project)
        settings = state.settings.model_copy(deep=True)
        settings.weekly.standing_project = project.project_id
        settings.weekly.usual_units = {}
        state.save_settings(settings)
        return RedirectResponse(f"/plan?project={project.project_id}", status_code=303)

    # -- weekly routine ------------------------------------------------------------------

    @app.get("/week", response_class=HTMLResponse)
    def week_view(request: Request) -> HTMLResponse:
        settings = state.settings
        marks = settings.weekly.week_marks
        now = datetime.now(UTC)
        week = timedelta(days=7)
        jobs = state.industry_jobs()
        this = week_report(jobs, marks[-1] if marks else now - week, now)
        last = None
        if marks:
            last = week_report(jobs, marks[-2] if len(marks) > 1 else marks[-1] - week, marks[-1])
        standing = standing_project()
        cycle = settings.slots.cycle_days
        planned = []
        for item in standing.items if standing else []:
            days = Decimal((this.until - this.since).total_seconds()) / 86400
            planned.append(
                (
                    item.type_id,
                    item.units,
                    int(item.units * days / cycle),
                    this.made.get(item.type_id, 0),
                    last.made.get(item.type_id, 0) if last else None,
                )
            )
        in_plan = {item.type_id for item in standing.items} if standing else set()
        other_made = sorted(
            ((t, n) for t, n in this.made.items() if t not in in_plan), key=lambda x: -x[1]
        )
        sites = set(state.location_store().sites().values())
        with state.lock:
            prices = dict(state.prices.buy) if state.prices else {}
        leftovers = []
        for site, items in state.stock().items():
            if site in sites:
                for t, q in items.items():
                    if t not in in_plan:
                        leftovers.append((site, t, q, prices.get(t, Decimal(0)) * q))
        leftovers.sort(key=lambda x: -x[3])
        # To do: finished plan items to list, and undercut orders to reprice.
        cheapest = state.cheapest_sells(settings)
        names_at = state.location_store().names()
        to_list = sorted(
            (
                (t, names_at.get(loc, ("", 0.0))[0] or _unnamed(loc), units[t], cheapest.get(t))
                for loc, units in state.hangars().items()
                for t in in_plan
                if units.get(t)
            ),
            key=lambda x: (x[0], -x[2]),
        )
        reprice = undercut_orders(state.sell_orders(), settings.market.station_id, cheapest)
        read = [
            s.fetched_at
            for s in state.snapshot_store().list()
            if s.dataset == "jobs" and s.fetched_at
        ]
        static = state.static
        return render(
            request,
            "week.html",
            this=this,
            last=last,
            planned=planned,
            per_copy=_units_per_copy(state, standing.items if standing else ()),
            other_made=other_made,
            leftovers=leftovers[:40],
            to_list=to_list,
            reprice=reprice,
            cheapest=cheapest,
            leftover_value=sum((x[3] for x in leftovers), Decimal(0)),
            sites=sorted(sites),
            standing=standing,
            read_at=min(read) if read else None,
            characters=bool(state.character_store().list()),
            kinds=SlotKind,
            names=({t: info.item.name for t, info in static.types.items()} if static else {}),
            settings=settings,
        )

    @app.post("/week/done")
    def week_done() -> Response:
        """Start a new week: the Week page then counts from now."""
        settings = state.settings.model_copy(deep=True)
        settings.weekly.week_marks = [*settings.weekly.week_marks, datetime.now(UTC)][-8:]
        state.save_settings(settings)
        return RedirectResponse("/week", status_code=303)

    # -- results: real profit and loss -------------------------------------------------

    @app.get("/results", response_class=HTMLResponse)
    def results_view(request: Request, week: int = 0) -> HTMLResponse:
        """What the wallets say you made each week, against the weekly plan."""
        settings = state.settings
        page = results.results(state, settings, standing_project(), datetime.now(UTC), week)
        read = [
            s.fetched_at
            for s in state.snapshot_store().list()
            if s.dataset in ("transactions", "journal") and s.kind == CHARACTER and s.fetched_at
        ]
        static = state.static
        return render(
            request,
            "results.html",
            page=page,
            standing=standing_project(),
            characters=bool(state.character_store().list()),
            read_at=min(read) if read else None,
            names=({t: info.item.name for t, info in static.types.items()} if static else {}),
            settings=settings,
        )

    @app.post("/results/refresh")
    def results_refresh() -> Response:
        """Read the characters' wallets (and everything else) again now."""
        state.start_character_check()
        return RedirectResponse("/results", status_code=303)

    @app.get("/routine", response_class=HTMLResponse)
    def routine_view(request: Request, project: int = 0, view: str = "days") -> HTMLResponse:
        """What to start on each day of a cycle, for the standing plan or a project:
        by day and slot (``view=days``), or by character (``view=characters``)."""
        store = state.projects()
        current = store.get(project) if project else standing_project()
        settings = state.settings
        planned, plan_routine, error = None, None, ""
        if current is not None and current.items:
            try:
                # A running cycle: its stock is used up, so everything is built.
                planned = state.plan(current, use_stock=False)
                if planned is None:
                    error = "Load static data and prices first (see Data)."
                else:
                    plan_routine = scheduling.plan_routine(planned, settings.slots)
            except (PlanError, TooManyJobs) as exc:
                error = str(exc)
        by_character = view == "characters"
        assignment = None
        if by_character and planned is not None and plan_routine is not None:
            assignment = state.assign_routine(planned, plan_routine)
        return render(
            request,
            "routine.html",
            project=current,
            projects=store.list(),
            planned=planned,
            routine=plan_routine,
            error=error,
            settings=settings,
            kinds=SlotKind,
            by_character=by_character,
            assignment=assignment,
            characters=bool(state.character_store().list()),
        )

    # -- production lines ----------------------------------------------------------------

    @app.get("/lines", response_class=HTMLResponse)
    def lines_view(request: Request, isk: str = "", composites: str = "") -> HTMLResponse:
        if state.needs_evaluation():
            state.start_evaluate()
        settings = state.settings
        per_line = _whole_isk(isk) or (settings.weekly.capital / 3).to_integral_value()
        with state.lock:
            rows = list(state.results.rows)
        suggestions = (
            lines.suggest_lines(
                state, settings, rows, isk=per_line, composites_only=bool(composites)
            )
            if rows
            else None
        )
        static = state.static
        return render(
            request,
            "lines.html",
            suggestions=suggestions,
            isk=per_line,
            composites=bool(composites),
            names=({t: info.item.name for t, info in static.types.items()} if static else {}),
            settings=settings,
        )

    @app.post("/lines/use")
    async def lines_use(request: Request) -> Response:
        """Save a suggested line as a project that always builds its intermediates."""
        form = await request.form()
        static = state.static
        if static is None:
            return RedirectResponse("/lines", status_code=303)
        items: list[ProjectItem] = []
        for field in form.getlist("item"):
            type_id, _, units = str(field).partition(":")
            if type_id.isdigit() and units.isdigit() and int(type_id) in static.types:
                items.append(ProjectItem(int(type_id), int(units), BEST))

        def buildables(name: str) -> list[int]:
            wanted = [str(t) for t in form.getlist(name)]
            return [int(t) for t in wanted if t.isdigit() and int(t) in static.producers]

        build = buildables("build")
        buy = [t for t in buildables("buy") if t not in build]
        if not items:
            return RedirectResponse("/lines", status_code=303)
        store = state.projects()
        project = store.create(f"Line: {static.types[items[0].type_id].item.name}")
        project.items = items
        project.confidence = Decimal(0)  # run every week: expected invention attempts
        project.always_build = build
        project.always_buy = buy
        store.save(project)
        return RedirectResponse(f"/plan?project={project.project_id}", status_code=303)

    # -- settings ------------------------------------------------------------------------

    # -- characters (EVE SSO) -----------------------------------------------------

    @app.get("/characters", response_class=HTMLResponse)
    def characters_view(request: Request, added: str = "", error: str = "") -> HTMLResponse:
        characters = state.character_store().list()
        if any(c.checked_at is None for c in characters):
            state.start_character_check()
        return render(
            request,
            "characters.html",
            characters=characters,
            corporations=corporation_reads(characters),
            snapshots={(s.kind, s.owner_id, s.dataset): s for s in state.snapshot_store().list()},
            datasets={CHARACTER: CHARACTER_DATASETS, CORPORATION: CORPORATION_DATASETS},
            missing={
                c.character_id: [s for s in CHARACTER_SCOPES if s not in c.scopes]
                for c in characters
            },
            corporation_roles=CORPORATION_ROLES,
            client_id=config.sso.client_id,
            callback_url=config.sso.callback_url,
            added=added,
            error=error,
        )

    @app.post("/sso/login")
    def sso_login() -> Response:
        try:
            login_state, challenge = state.logins.start()
            url = state.sso().authorize_url(login_state, challenge)
        except SsoError as e:
            return _redirect_error(str(e))
        return RedirectResponse(url, status_code=303)

    @app.get("/sso/callback")
    def sso_callback(
        code: str = "", state_: str = Query("", alias="state"), error: str = ""
    ) -> Response:
        if error:
            return _redirect_error(f"EVE's login was not finished ({error}).")
        verifier = state.logins.take(state_) if state_ else None
        if verifier is None or not code:
            return _redirect_error("That login link is unknown or expired. Try again.")
        try:
            token = state.sso().exchange(code, verifier)
        except SsoError as e:
            return _redirect_error(str(e))
        state.character_store().save(
            token.character_id, token.name, token.owner, token.scopes, token.refresh_token
        )
        state.sessions.forget(token.character_id)
        state.start_character_check()
        return RedirectResponse(f"/characters?{urlencode({'added': token.name})}", 303)

    @app.post("/characters/check")
    def characters_check() -> Response:
        state.start_character_check()
        return RedirectResponse("/characters", status_code=303)

    @app.post("/characters/{character_id}/delete")
    def character_delete(character_id: int) -> Response:
        state.remove_character(character_id)
        return RedirectResponse("/characters", status_code=303)

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, error: str = "", saved: str = "") -> HTMLResponse:
        try:
            catalog = state.catalog()
        except SettingsError:
            catalog = None
        return render(
            request,
            "settings.html",
            settings=state.settings,
            input_modes=INPUT_MODES,
            current_mode=input_mode(state.settings),
            error=error,
            saved=bool(saved),
            activities=list(Activity),
            ship_classes=list(ShipClass),
            hubs=HUBS,
            structures=_structure_names(state),
            rigs=_rig_names(state),
            decryptors=[d.name for d in catalog.decryptors] if catalog else [],
            text=_settings_text(state),
            **_weekly_choices(state),
        )

    @app.post("/settings")
    async def settings_save(request: Request) -> Response:
        form = await request.form()
        try:
            settings = state.with_characters(_settings_from_form(form, state))
            catalog_check(state, settings)
        except (ValueError, ValidationError, SettingsError, InvalidOperation) as exc:
            return RedirectResponse(
                "/settings?" + urlencode({"error": str(exc)[:500]}), status_code=303
            )
        state.save_settings(settings)
        return RedirectResponse("/settings?saved=1", status_code=303)

    # -- data status -------------------------------------------------------------------

    @app.get("/data", response_class=HTMLResponse)
    def data_page(request: Request) -> HTMLResponse:
        sync = state.sde_sync()
        sde_state = sync.load_state()
        sync.close()
        store = state._market_store()
        history_times = store.history_fetched_at(state.settings.market.region_id)
        return render(
            request,
            "data.html",
            sde=sde_state,
            fetched=store.fetched_at(),
            history_count=len(history_times),
            history_oldest=min(history_times.values(), default=None),
        )

    @app.post("/data/history")
    def history_fetch() -> Response:
        state.start_history_fetch()
        return RedirectResponse("/data", status_code=303)

    @app.post("/data/sde-update")
    def sde_update() -> Response:
        state.start_sde_update()
        return RedirectResponse("/data", status_code=303)

    return app


def _unread_sales(state: AppState) -> list[str]:
    """Corporations whose orders or wallets no logged-in character can read."""
    gaps = []
    for corp in corporation_reads(state.character_store().list()):
        missing = [
            CORPORATION_ROLES[scope][0]
            for scope in (ORDERS_SCOPE, WALLETS_SCOPE)
            if not corp.readers[scope]
        ]
        if missing:
            gaps.append(f"{corp.name}: {' and '.join(missing)}")
    return gaps


def _unnamed(location_id: int) -> str:
    kind = "Station" if location_id < 1_000_000_000_000 else "Structure"
    return f"{kind} {location_id}"


def _redirect_error(message: str) -> Response:
    return RedirectResponse(f"/characters?{urlencode({'error': message})}", status_code=303)


def _decryptor_profits(
    state: AppState, project: Project | None
) -> dict[int, dict[str, Decimal | None]]:
    """Per invented item: decryptor name -> estimated profit, for the dropdown."""
    catalog = state.catalog(assume_owned=True)
    if catalog is None or project is None:
        return {}
    result: dict[int, dict[str, Decimal | None]] = {}
    for entry in project.items:
        options = decryptor_options(catalog, entry.type_id, entry.units)
        if any(cost is not None for _, cost, _ in options):
            result[entry.type_id] = {d.name: profit for d, _, profit in options}
    return result


def _multibuy(planned: PlannedProject) -> dict[str, str]:
    """Multibuy text per site the purchases are for."""
    by_site: dict[str, list[str]] = defaultdict(list)
    for line in planned.plan.purchases:
        by_site[line.site].append(f"{line.item.name} {line.quantity}")
    return {site: "\n".join(lines) for site, lines in by_site.items()}


def _depth_rows(planned: PlannedProject) -> list[tuple[str, Walk]]:
    """(item name, walk) for purchases the order depth makes dearer, dearest first."""
    names = {line.item.type_id: line.item.name for line in planned.plan.purchases}
    walks = [w for w in planned.depth if w.extra > 0 or w.short]
    walks.sort(key=lambda w: w.extra, reverse=True)
    return [(names[w.type_id], w) for w in walks]


def _combined_purchases(planned: PlannedProject) -> list[tuple[str, int, Decimal | None]]:
    """Every purchase summed over sites: (name, quantity, cost or None if unpriced)."""
    quantity: dict[str, int] = defaultdict(int)
    cost: dict[str, Decimal | None] = {}
    for line in planned.plan.purchases:
        name = line.item.name
        quantity[name] += line.quantity
        so_far = cost.get(name, Decimal(0))
        cost[name] = None if so_far is None or line.value is None else so_far + line.value
    return [(name, quantity[name], cost[name]) for name in sorted(quantity)]


def _structure_names(state: AppState) -> list[str]:
    static = state.static
    if static is None:
        return []
    names = {
        info.item.name
        for type_id, info in static.types.items()
        if info.published and info.item.category_id == 65 and static.modifiers.get(type_id)
    }
    return sorted(names)


def _rig_names(state: AppState) -> list[str]:
    static = state.static
    if static is None:
        return []
    return sorted(
        info.item.name
        for type_id, info in static.types.items()
        if info.published and info.item.category_id == 66 and static.modifiers.get(type_id)
    )


def _name_lines(ids: Iterable[int], state: AppState) -> str:
    static = state.static
    return "\n".join(
        static.types[i].item.name if static and i in static.types else str(i) for i in ids
    )


def _settings_text(state: AppState) -> dict[str, str]:
    s = state.settings
    static = state.static

    def name(type_id: int) -> str:
        return (
            static.types[type_id].item.name if static and type_id in static.types else str(type_id)
        )

    return {
        "skills": "\n".join(f"{k} = {v}" for k, v in sorted(s.skills.levels.items())),
        "custom_prices": "\n".join(
            f"{name(t)} = {p}" for t, p in sorted(s.market.custom_prices.items())
        ),
        "blueprints": "\n".join(
            f"{name(t)} = {o.me}/{o.te}" for t, o in sorted(s.blueprints.items())
        ),
        "owned": _name_lines(s.owned_blueprints, state),
        "not_seeded": _name_lines(s.not_npc_seeded, state),
        "force_buy": _name_lines(s.force_buy, state),
        "force_build": _name_lines(s.force_build, state),
    }


def _item_list(state: AppState, text: str) -> list[int]:
    """Item names, one per line (case doesn't matter), as unique type ids in order."""
    result: list[int] = []
    static = state.static
    for line in text.splitlines():
        name = line.strip()
        if not name:
            continue
        type_id = static.find_type(name) if static else None
        if type_id is None:
            raise ValueError(f"unknown item {name!r}")
        if type_id not in result:
            result.append(type_id)
    return result


def _type_by_name(state: AppState, name: str) -> int:
    static = state.static
    type_id = static.type_id(name.strip()) if static else None
    if type_id is None:
        raise ValueError(f"unknown item {name.strip()!r}")
    return type_id


def _pairs(text: str) -> list[tuple[str, str]]:
    result = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if "=" not in line:
            raise ValueError(f"expected 'name = value', got {line!r}")
        key, value = line.rsplit("=", 1)
        result.append((key.strip(), value.strip()))
    return result


def _whole_isk(text: str) -> Decimal | None:
    """A positive whole ISK amount up to MAX_ISK from a form field (commas allowed), or None."""
    try:
        value = Decimal(text.replace(",", "").strip())
    except ArithmeticError:
        return None
    if not value.is_finite() or not 0 < value <= MAX_ISK:
        return None
    return value.to_integral_value()


def _blueprint_list(state: AppState, text: str) -> list[int]:
    """Blueprints named one per line; an item's name stands for the blueprint making it."""
    found = []
    for line in text.splitlines():
        if line.strip():
            bp = _type_by_name(state, line)
            static = state.static
            if static and bp not in static.blueprints and bp in static.producers:
                bp = static.producers[bp][0]
            found.append(bp)
    return found


def _weekly_choices(state: AppState) -> dict[str, list[str]]:
    """Categories and tech levels to offer in the weekly "Build only" filter.

    Taken from the costed item table, plus whatever is already chosen, so a
    choice stays visible before the table is costed.
    """
    with state.lock:
        rows = list(state.results.rows)
    weekly = state.settings.weekly
    return {
        "weekly_categories": sorted({r.category for r in rows} | set(weekly.categories)),
        "weekly_techs": sorted({r.tech for r in rows} | set(weekly.techs)),
    }


def _settings_from_form(form: Any, state: AppState) -> Settings:
    current = state.settings
    facilities = []
    for i in range(int(form.get("facility_count", 0)) + 1):
        name = (form.get(f"f{i}_name") or "").strip()
        if not name or form.get(f"f{i}_delete"):
            continue
        tax = (form.get(f"f{i}_tax") or "").strip()
        structure = (form.get(f"f{i}_structure") or "").strip()
        facilities.append(
            FacilitySettings(
                name=name,
                structure=structure or None,
                rigs=[r for r in form.getlist(f"f{i}_rigs") if r.strip()],
                system=(form.get(f"f{i}_system") or "").strip(),
                tax=Decimal(tax) / 100 if tax else None,
                activities=[Activity(a) for a in form.getlist(f"f{i}_activities")],
                ship_classes=[ShipClass(c) for c in form.getlist(f"f{i}_classes")]
                or [ShipClass.STANDARD],
            )
        )
    if not facilities:
        raise ValueError("at least one facility is needed")

    hub = int(form.get("hub", 0))
    region_id = HUBS[hub][1]
    station_id: int | None = None if form.get("region_wide") else HUBS[hub][2]

    def dec(name: str, default: str = "0") -> Decimal:
        return Decimal((form.get(name) or default).strip())

    custom = {_type_by_name(state, k): Decimal(v) for k, v in _pairs(form.get("custom_prices", ""))}
    overrides: dict[int, BlueprintOverride] = {}
    for k, v in _pairs(form.get("blueprints", "")):
        me, _, te = v.partition("/")
        bp = _type_by_name(state, k)
        static = state.static
        if static and bp not in static.blueprints and bp in static.producers:
            bp = static.producers[bp][0]  # a product name was given
        overrides[bp] = BlueprintOverride(me=int(me), te=int(te or 0))
    owned = _blueprint_list(state, form.get("owned") or "")
    not_seeded = _blueprint_list(state, form.get("not_seeded") or "")

    force_buy = _item_list(state, form.get("force_buy") or "")
    force_build = _item_list(state, form.get("force_build") or "")
    both = [i for i in force_buy if i in force_build]
    if both:
        names = ", ".join(_name_lines(both, state).splitlines())
        raise ValueError(f"in both Always buy and Always build: {names}")
    static = state.static
    no_recipe = [i for i in force_build if static is not None and i not in static.producers]
    if no_recipe:
        names = ", ".join(_name_lines(no_recipe, state).splitlines())
        raise ValueError(f"Always build: no blueprint makes {names}")

    data = current.model_dump()
    data.update(
        force_buy=force_buy,
        force_build=force_build,
        facilities=[f.model_dump() for f in facilities],
        default_me=int(form.get("default_me", 10)),
        default_te=int(form.get("default_te", 20)),
        build_components=form.get("input_mode", "cheapest") != "buy",
        build_all=form.get("input_mode") == "build",
        alpha_clone=bool(form.get("alpha_clone")),
        max_job_days=dec("max_job_days", "30"),
        slots={
            "from_characters": bool(form.get("slots_from_characters")),
            "manufacturing": int(form.get("slots_manufacturing") or 11),
            "reaction": int(form.get("slots_reaction") or 11),
            "science": int(form.get("slots_science") or 11),
            "cycle_days": dec("cycle_days", "7"),
            "manufacturing_login_days": dec("manufacturing_login_days", "1"),
            "reaction_login_days": dec("reaction_login_days", "7"),
            "science_login_days": dec("science_login_days", "7"),
        },
        weekly={
            "capital": dec("weekly_capital", "20000000000").to_integral_value(),
            "max_item_share": dec("weekly_item_share_pct", "25") / 100,
            "max_changes": int(form.get("weekly_max_changes") or 3),
            # Chosen on the Weekly page, not here.
            "standing_project": current.weekly.standing_project,
            "benched": current.weekly.benched,
            "week_marks": current.weekly.week_marks,
            "usual_units": current.weekly.usual_units,
            "normal_unsold_weeks": dec("weekly_normal_unsold_weeks", "1"),
            "bench_weeks": int(form.get("weekly_bench_weeks") or 4),
            "categories": form.getlist("weekly_categories"),
            "techs": form.getlist("weekly_techs"),
            "skip_rigs": bool(form.get("weekly_skip_rigs")),
            "max_price_premium": dec("weekly_max_premium_pct", "110") / 100,
            "max_days_listed": dec("weekly_max_days_listed", "12"),
            "min_days_traded": int(form.get("weekly_min_days_traded") or 20),
            "min_trend": dec("weekly_min_trend_pct", "60") / 100,
            "min_profit_per_job": dec("weekly_min_profit_per_job", "4000000").to_integral_value(),
            "min_profit_per_week": dec(
                "weekly_min_profit_per_week", "100000000"
            ).to_integral_value(),
            "buy_intermediates": bool(form.get("weekly_buy_intermediates")),
        },
        blueprints={k: v.model_dump() for k, v in overrides.items()},
        owned_blueprints=owned,
        blueprints_from_characters=bool(form.get("blueprints_from_characters")),
        not_npc_seeded=not_seeded,
    )
    data["skills"].update(
        from_characters=bool(form.get("skills_from_characters")),
        default_level=int(form.get("default_skill_level", 5)),
        levels={k: int(v) for k, v in _pairs(form.get("skills", ""))},
    )
    data["market"].update(
        region_id=region_id,
        station_id=station_id,
        input_price=PriceSide(form.get("input_price", "sell")),
        output_price=PriceSide(form.get("output_price", "sell")),
        accounting_level=int(form.get("accounting_level", 5)),
        broker_relations_level=int(form.get("broker_relations_level", 5)),
        advanced_broker_relations_level=int(form.get("advanced_broker_relations_level", 5)),
        relists_per_sale=dec("relists_per_sale", "2"),
        faction_standing=dec("faction_standing"),
        corp_standing=dec("corp_standing"),
        shipping_per_m3=dec("shipping_per_m3"),
        shipping_collateral_rate=dec("shipping_collateral_pct") / 100,
        shipping_in_per_m3=dec("shipping_in_per_m3"),
        market_share=dec("market_share_pct", "5") / 100,
        custom_prices=custom,
        use_custom_prices=bool(form.get("use_custom_prices")),
    )
    data["invention"].update(
        # The decryptor is chosen on the Items page; keep it unless a form sends one.
        decryptor=form.get("decryptor", current.invention.decryptor),
        relic=form.get("relic", "Intact"),
    )
    return Settings.model_validate(data)


def catalog_check(state: AppState, settings: Settings) -> None:
    """Resolve every name in the settings now, so errors show on the settings page."""
    if state.static is None or state.prices is None:
        return
    Catalog(state.static, settings, state.prices, state.constants)
