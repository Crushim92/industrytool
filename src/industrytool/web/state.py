"""Shared state of the web app: data, settings, cached results, background jobs.

Evaluating every buildable item takes several seconds, so it runs in a
background thread whenever settings or prices change; requests read the last
finished result set. All database access opens its own connection, so threads
never share one.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from industrytool import __version__
from industrytool.catalog import character_blueprints, character_skills, crew
from industrytool.catalog.catalog import Catalog, CatalogEntry, ItemResult, Prices
from industrytool.catalog.planning import (
    PlannedProject,
    build_thin_purchases,
    plan_project,
    with_depth,
)
from industrytool.catalog.settings import MAX_RUNS, BlueprintOverride, PriceSide, Settings
from industrytool.catalog.static import StaticData
from industrytool.config import Config, load_game_constants
from industrytool.engine.assign import Assignment, assign
from industrytool.engine.build import Decision, Flag
from industrytool.engine.constants import GameConstants
from industrytool.engine.routine import Routine
from industrytool.engine.schedule import SlotKind
from industrytool.engine.slots import DAY, slot_use
from industrytool.engine.types import Activity
from industrytool.esi import EsiClient, HttpCache, character_data
from industrytool.esi import characters as esi_characters
from industrytool.esi.character_data import (
    CHARACTER,
    CHARACTER_DATASETS,
    CORPORATION,
    CORPORATION_DATASETS,
    STRUCTURE_SCOPE,
    Dataset,
)
from industrytool.esi.characters import CharacterLogin, Sessions, corporation_reads
from industrytool.esi.client import CircuitOpenError, EsiError
from industrytool.esi.sso import LoginRefused, LoginStarts, Sso
from industrytool.market import ledger
from industrytool.market.data import MarketStore
from industrytool.market.history import (
    RateLimiter,
    days_to_sell,
    fetch_history,
    published_before,
)
from industrytool.market.sales import OwnSales, SellOrder, own_sales, sell_orders
from industrytool.market.signals import MarketSignals, market_signals
from industrytool.sde import SdeSync
from industrytool.stock import jobs as industry_jobs
from industrytool.stock.assets import hangar_stock
from industrytool.stock.parse import ParsedStock, parse_stock
from industrytool.store import connect
from industrytool.store.character_store import CharacterStore
from industrytool.store.location_store import LocationStore
from industrytool.store.project_store import Project, ProjectStore
from industrytool.store.settings_store import SettingsStore
from industrytool.store.snapshot_store import Snapshot, SnapshotStore
from industrytool.store.stock_store import StockStore
from industrytool.store.wallet_store import WalletStore

log = logging.getLogger(__name__)
BLUEPRINT_CATEGORY = 9
# A row is highlighted when its excess (whole-run leftovers) is more than this share of its cost.
EXCESS_WARNING = Decimal("0.25")


@dataclass(frozen=True)
class Row:
    """One line of the item table: plain values, ready to filter and sort."""

    type_id: int
    name: str
    group: str
    category: str
    tech: str
    ship_class: str
    activity: str
    obtainable: bool
    runs: int
    quantity: int
    seconds: Decimal | None
    cost: Decimal | None
    revenue: Decimal | None
    fees: Decimal | None
    shipping: Decimal | None
    profit: Decimal | None
    roi: Decimal | None
    isk_per_hour: Decimal | None
    isk_per_m3: Decimal | None
    me: int | None
    te: int | None
    on_market: int | None
    decryptor: str | None
    flags: tuple[str, ...]
    average_price: bool = False  # sell price is CCP's average: no orders at the hub
    excess: Decimal | None = None  # leftovers from whole runs, at buy prices; inside cost
    custom_runs: bool = False  # runs set for this item, not the default of 1
    # Slot-days the whole chain uses per kind of job slot (see engine.slots), and the
    # lead time in days from the first job to the finished item.
    manufacturing_days: Decimal | None = None
    reaction_days: Decimal | None = None
    science_days: Decimal | None = None  # copying and invention
    lead_days: Decimal | None = None
    units_per_day: Decimal | None = None  # sold in the hub's region; None = not fetched
    days_to_sell: Decimal | None = None  # the row's quantity at our market share
    units_per_job: int | None = None  # an invented item: units from one copy's runs
    # An invented item: this row with each other decryptor, most profitable first.
    variants: tuple[Row, ...] = ()

    @property
    def profit_per_job(self) -> Decimal | None:
        """Profit from one manufacturing job of an invented item; None otherwise."""
        if self.units_per_job is None or self.profit is None or not self.quantity:
            return None
        return self.profit / self.quantity * self.units_per_job

    @property
    def mostly_excess(self) -> bool:
        return bool(self.excess and self.cost and self.excess > self.cost * EXCESS_WARNING)

    @property
    def slot_days(self) -> Decimal | None:
        """Slot-days of every kind together."""
        parts = (self.manufacturing_days, self.reaction_days, self.science_days)
        if any(p is None for p in parts):
            return None
        return sum((p for p in parts if p is not None), Decimal(0))

    @property
    def isk_per_slot_day(self) -> Decimal | None:
        """Profit per day of one job slot, over the whole chain."""
        days = self.slot_days
        return None if self.profit is None or not days else self.profit / days

    @property
    def days_held(self) -> Decimal | None:
        """Lead time plus days to sell (when history is known): how long the ISK is out."""
        if self.lead_days is None:
            return None
        return self.lead_days + (self.days_to_sell or Decimal(0))

    @property
    def roi_per_day(self) -> Decimal | None:
        """ROI per day the ISK is out: how fast the ISK spent comes back as profit."""
        days = self.days_held
        if self.roi is None or not days:
            return None
        return self.roi / days


@dataclass
class JobStatus:
    running: bool = False
    message: str = ""
    error: str | None = None
    finished_at: float | None = None
    done: int = 0
    total: int = 0


@dataclass(frozen=True)
class Sized:
    """An item planned at its weekly size: the real costs at that quantity."""

    units: int
    profit: Decimal  # per unit
    cash: Decimal  # per unit: purchases, order depth, job fees and hauling in


@dataclass
class Results:
    rows: list[Row] = field(default_factory=list)
    computed_at: float | None = None
    settings_version: int = -1
    prices_version: int = -1


class AppState:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.constants: GameConstants = load_game_constants()
        self.lock = threading.RLock()
        self.static: StaticData | None = None
        self.settings: Settings = self._settings_store().load()
        self.settings_version = 0
        self.prices: Prices | None = None
        self.prices_version = 0
        self.results = Results()
        self.jobs: dict[str, JobStatus] = {
            "evaluate": JobStatus(),
            "prices": JobStatus(),
            "history": JobStatus(),
            "sde": JobStatus(),
            "sizing": JobStatus(),
            "characters": JobStatus(),
        }
        # The weekly candidates costed at their weekly size (see web.weekly), and the
        # (results, settings) versions they were costed for.
        self.weekly_sizes: dict[int, Sized] = {}
        self.weekly_sizes_for: tuple[float | None, int] | None = None
        # EVE character login: logins in progress, and the client (made when first used).
        self.logins = LoginStarts()
        # Tests replace CCP's login server and ESI with these.
        self.sso_transport: httpx.BaseTransport | None = None
        self.esi_transport: httpx.BaseTransport | None = None
        self._sso: Sso | None = None
        self.sessions = Sessions(self.sso, self.character_store)
        # Kept between runs: CCP's limit is per minute, whichever run made the calls.
        self._history_limiter = RateLimiter(config.history.requests_per_minute)
        self._stop = threading.Event()
        self.load_static()
        self.load_prices()

    # -- storage ---------------------------------------------------------------

    @property
    def db_path(self) -> Path:
        return self.config.storage.database_path

    def _settings_store(self) -> SettingsStore:
        return SettingsStore(connect(self.db_path))

    def _market_store(self) -> MarketStore:
        return MarketStore(connect(self.db_path))

    def market_signals(self, settings: Settings, rows: Iterable[Row]) -> dict[int, MarketSignals]:
        """Market signals for the rows that have market history (see market.signals)."""
        ids = [r.type_id for r in rows if r.units_per_day]
        store = self._market_store()
        market = settings.market
        prices = self.prices
        return market_signals(
            ids,
            store.history(market.region_id),
            store.sell_levels(market, ids),
            prices.sell if prices is not None else {},
        )

    def character_store(self) -> CharacterStore:
        return CharacterStore(connect(self.db_path))

    def location_store(self) -> LocationStore:
        return LocationStore(connect(self.db_path))

    def snapshot_store(self) -> SnapshotStore:
        return SnapshotStore(connect(self.db_path))

    def current_snapshots(self) -> list[Snapshot]:
        """The reads that count: of logged-in characters, and of the corporations they're
        in now. One of a character removed or a corporation left doesn't."""
        characters = self.character_store().list()
        owners = {(CHARACTER, c.character_id) for c in characters}
        owners |= {(CORPORATION, c.corporation_id) for c in characters if c.corporation_id}
        return [s for s in self.snapshot_store().list() if (s.kind, s.owner_id) in owners]

    def drop_old_snapshots(self) -> None:
        """Delete the reads that don't count any more (see ``current_snapshots``)."""
        snapshots = self.snapshot_store()
        keep = {(s.kind, s.owner_id) for s in self.current_snapshots()}
        for kind, owner_id in {(s.kind, s.owner_id) for s in snapshots.list()} - keep:
            snapshots.delete_owner(kind, owner_id)

    def remove_character(self, character_id: int) -> None:
        """Forget a character's login and data, and what plans took from them. With no
        character left, the skill levels and slot counts stay as they last were."""
        self.character_store().delete(character_id)
        self.sessions.forget(character_id)
        self.drop_old_snapshots()
        self.sync_stock()
        self.apply_characters()

    def wallet_store(self) -> WalletStore:
        return WalletStore(connect(self.db_path))

    def record_wallets(self) -> int:
        """Add each character's last wallet reads to the stored history (see
        store.wallet_store); returns how many entries were new."""
        snapshots = self.snapshot_store()
        wallet = self.wallet_store()
        added = 0
        for s in snapshots.list():
            if s.kind != CHARACTER or s.fetched_at is None:
                continue
            if s.dataset == "transactions":
                data = snapshots.load(s.kind, s.owner_id, s.dataset)
                added += wallet.add_transactions(ledger.parse_transactions(s.owner_id, data))
            elif s.dataset == "journal":
                data = snapshots.load(s.kind, s.owner_id, s.dataset)
                added += wallet.add_journal(ledger.parse_journal(s.owner_id, data))
        return added

    def sso(self) -> Sso:
        """The EVE login client. Raises SsoError when no client ID is configured."""
        with self.lock:
            if self._sso is None:
                esi = self.config.esi
                self._sso = Sso(
                    self.config.sso,
                    f"{esi.app_name}/{__version__} ({esi.contact})",
                    transport=self.sso_transport,
                )
            return self._sso

    def loaded(self, kind: str, dataset: str) -> list[Any]:
        """The last good read of a dataset for every character or corporation."""
        snapshots = self.snapshot_store()
        return [
            snapshots.load(s.kind, s.owner_id, s.dataset) or []
            for s in self.current_snapshots()
            if s.kind == kind and s.dataset == dataset and s.fetched_at is not None
        ]

    def sell_orders(self) -> list[SellOrder]:
        """Your open sell orders (see market.sales)."""
        return sell_orders(
            self.loaded(CHARACTER, "orders"),
            self.loaded(CORPORATION, "orders"),
            {c.character_id for c in self.character_store().list()},
        )

    def cheapest_sells(self, settings: Settings) -> dict[int, Decimal]:
        return self._market_store().cheapest_sells(settings.market)

    def own_sales(self, settings: Settings, items: Collection[int]) -> dict[int, OwnSales] | None:
        """Your sales per item (see market.sales); None when no character is logged in.
        ``items`` are the standing plan's: corporation sales count for those only."""
        characters = self.character_store().list()
        if not characters:
            return None
        loaded = self.loaded
        return own_sales(
            character_orders=loaded(CHARACTER, "orders"),
            corporation_orders=loaded(CORPORATION, "orders"),
            character_ids={c.character_id for c in characters},
            character_transactions=loaded(CHARACTER, "transactions"),
            corporation_transactions=loaded(CORPORATION, "transactions"),
            corporation_items=items,
            hangars=self.hangars(),
            hub=settings.market.station_id,
            cheapest=self._market_store().cheapest_sells(settings.market),
            now=datetime.now(UTC),
        )

    def _stock_store(self) -> StockStore:
        return StockStore(connect(self.db_path))

    def sde_sync(self) -> SdeSync:
        return SdeSync(self.config)

    def load_static(self) -> None:
        path = self.config.storage.sde_dir / "sde.sqlite3"
        if not path.exists():
            return
        try:
            static = StaticData(path)
        except RuntimeError as exc:  # built by an older importer
            log.warning("%s", exc)
            return
        with self.lock:
            self.static = static
            self.settings_version += 1  # forces a re-evaluation

    def load_prices(self) -> None:
        store = self._market_store()
        prices = store.prices(self.settings.market)
        with self.lock:
            self.prices = prices if prices.as_of is not None else None
            self.prices_version += 1

    def save_settings(self, settings: Settings) -> None:
        with self.lock:
            market_changed = settings.market.model_dump() != self.settings.market.model_dump()
            self._settings_store().save(settings)
            self.settings = settings
            self.settings_version += 1
        if market_changed:
            self.load_prices()

    def catalog(
        self,
        *,
        assume_owned: bool = False,
        always_build: Collection[int] = (),
        always_buy: Collection[int] = (),
    ) -> Catalog | None:
        """A catalog on the current data.

        ``always_build`` and ``always_buy`` (a project's) win over the settings'
        Always buy and Always build; an item in both is built.
        """
        with self.lock:
            static, prices, settings = self.static, self.prices, self.settings
        if static is None or prices is None:
            return None
        if always_build or always_buy:
            build = set(always_build)
            buy = set(always_buy) - build
            settings = settings.model_copy(
                update={
                    "force_build": [
                        *(t for t in settings.force_build if t not in buy),
                        *sorted(build - set(settings.force_build)),
                    ],
                    "force_buy": [
                        *(t for t in settings.force_buy if t not in build),
                        *sorted(buy - set(settings.force_buy)),
                    ],
                }
            )
        return Catalog(static, settings, prices, self.constants, assume_owned=assume_owned)

    def decryptor_names(self) -> list[str]:
        """Names of the decryptors in the SDE (not "No decryptor")."""
        with self.lock:
            static = self.static
        if static is None:
            return []
        group = self.constants.invention.decryptor_group
        return sorted(
            t.item.name for t in static.types.values() if t.published and t.group_name == group
        )

    # -- background jobs ----------------------------------------------------------

    def _run(self, name: str, message: str, target: object) -> bool:
        job = self.jobs[name]
        with self.lock:
            if job.running:
                return False
            job.running, job.message, job.error = True, message, None
            job.done = job.total = 0

        def runner() -> None:
            try:
                target()  # type: ignore[operator]
            except Exception as exc:
                log.exception("%s failed", name)
                job.error = f"{type(exc).__name__}: {exc}"
            finally:
                job.running = False
                job.finished_at = time.time()

        threading.Thread(target=runner, name=name, daemon=True).start()
        return True

    def start_job(self, name: str, message: str, target: Callable[[], None]) -> bool:
        """Run ``target`` in the background as job ``name``; False if it's running."""
        return self._run(name, message, target)

    def start_character_check(self) -> bool:
        return self._run("characters", "Reading characters", self._update_characters)

    def _update_characters(self) -> None:
        """Check each character's corporation and roles, then read its data and its
        corporation's. A refused login is marked; a failed read keeps the last copy."""
        store = self.character_store()
        snapshots = self.snapshot_store()
        job = self.jobs["characters"]
        cache = HttpCache(self.db_path.with_name("http_cache.sqlite3"))
        esi = EsiClient(self.config.esi, cache, transport=self.esi_transport)
        try:
            characters = store.list()
            job.total = len(characters) * (1 + len(CHARACTER_DATASETS))
            for c in characters:
                login = self.sessions.login(c.character_id)
                try:
                    found = esi_characters.check(esi, login)
                    store.set_checked(
                        c.character_id, found.corporation_id, found.corporation_name, found.roles
                    )
                    job.done += 1
                    for dataset in CHARACTER_DATASETS:
                        if dataset.scope in c.scopes:
                            self._read(esi, snapshots, login, CHARACTER, c.character_id, dataset)
                        job.done += 1
                except LoginRefused:
                    self.sessions.forget(c.character_id)
                    store.set_problem(c.character_id, "EVE refused the login: log in again.")
                except esi_characters.NotLoggedIn:
                    pass  # removed while this ran
                except CircuitOpenError:
                    raise
                except Exception as e:
                    log.exception("checking %s failed", c.name)
                    store.set_problem(c.character_id, f"Check failed: {e}")

            for corp in corporation_reads(store.list()):
                for dataset in CORPORATION_DATASETS:
                    readers = corp.readers[dataset.scope]
                    if not readers:
                        continue
                    login = self.sessions.login(readers[0].character_id)
                    try:
                        self._read(esi, snapshots, login, CORPORATION, corp.corporation_id, dataset)
                    except LoginRefused:
                        self.sessions.forget(login.character_id)
                        store.set_problem(
                            login.character_id, "EVE refused the login: log in again."
                        )
                    except esi_characters.NotLoggedIn:
                        pass  # removed while this ran
            self._name_locations(esi, set(self.hangars()))
        finally:
            esi.close()
            cache.close()
        self.drop_old_snapshots()  # a character removed meanwhile, or a corporation left
        self.record_wallets()
        self.sync_stock()
        self.apply_characters()

    def _name_locations(self, esi: EsiClient, locations: set[int]) -> None:
        """Look up the names of stations and structures with assets. A failed lookup
        is tried again after a day (a character may get docking access), or after a
        newer login (it may bring the scope that reads structures)."""
        names = self.location_store()
        known = names.names()
        able = [
            c
            for c in self.character_store().list()
            if STRUCTURE_SCOPE in c.scopes and not c.problem
        ]
        retry_after = max([time.time() - 86400, *(c.updated_at for c in able)])
        readers = [self.sessions.login(c.character_id) for c in able]
        for location_id in sorted(locations):
            name, at = known.get(location_id, ("", 0.0))
            if name or at > retry_after:
                continue
            found = None
            for login in [None, *readers]:
                try:
                    found = character_data.location_name(esi, location_id, login)
                except (LoginRefused, EsiError, esi_characters.NotLoggedIn):
                    found = None
                if found:
                    break
            names.set_name(location_id, found or "")

    def hangars(self) -> dict[int, Counter[int]]:
        """Station or structure -> type -> units, over every character's and
        corporation's latest asset read. Blueprints are left out, as in pasted stock."""
        snapshots = self.snapshot_store()
        lists = [
            snapshots.load(s.kind, s.owner_id, s.dataset)
            for s in self.current_snapshots()
            if s.dataset == "assets" and s.fetched_at is not None
        ]
        hangars = hangar_stock(a for a in lists if a)
        static = self.static
        if static is not None:
            for units in hangars.values():
                for type_id in list(units):
                    info = static.types.get(type_id)
                    if info is None or info.item.category_id == BLUEPRINT_CATEGORY:
                        del units[type_id]
        return {loc: units for loc, units in hangars.items() if units}

    def industry_jobs(self) -> list[industry_jobs.Job]:
        """Your characters' jobs, from the last read (see stock.jobs)."""
        snapshots = self.snapshot_store()
        static = self.static
        current = self.current_snapshots()
        assets_at = {(s.kind, s.owner_id): s.modified_at for s in current if s.dataset == "assets"}

        def loaded(kind: str) -> list[list[dict[str, Any]]]:
            return [
                [
                    {**job, "assets_modified_at": assets_at.get((s.kind, s.owner_id))}
                    for job in snapshots.load(s.kind, s.owner_id, s.dataset) or []
                ]
                for s in current
                if s.kind == kind and s.dataset == "jobs" and s.fetched_at is not None
            ]

        def units_per_run(blueprint_type_id: int, activity: Activity) -> int | None:
            blueprint = static.blueprints.get(blueprint_type_id) if static else None
            spec = blueprint.activities.get(activity) if blueprint else None
            return spec.products[0].quantity if spec and spec.products else None

        return industry_jobs.parse_jobs(
            loaded(CHARACTER),
            loaded(CORPORATION),
            {c.character_id for c in self.character_store().list()},
            units_per_run,
        )

    def character_skills(self) -> list[dict[str, Any]]:
        """Each logged-in character's last skill read."""
        snapshots = self.snapshot_store()
        return [
            snapshots.load(s.kind, s.owner_id, s.dataset) or {}
            for s in self.current_snapshots()
            if s.kind == CHARACTER and s.dataset == "skills" and s.fetched_at is not None
        ]

    def character_skill_reads(self) -> list[tuple[int, str, dict[str, Any]]]:
        """(character id, name, last skill read) of each character whose skills were read."""
        snapshots = self.snapshot_store()
        read = {
            s.owner_id
            for s in snapshots.list()
            if s.kind == CHARACTER and s.dataset == "skills" and s.fetched_at is not None
        }
        return [
            (c.character_id, c.name, snapshots.load(CHARACTER, c.character_id, "skills") or {})
            for c in self.character_store().list()
            if c.character_id in read
        ]

    def assign_routine(self, planned: PlannedProject, routine: Routine) -> Assignment | None:
        """The routine's jobs given to the characters (engine.assign); None without
        static data or any character's skills."""
        reads = self.character_skill_reads()
        catalog = self.catalog(assume_owned=True)
        if not reads or catalog is None:
            return None
        characters = crew.characters(reads, catalog.static.type_id)
        jobs = crew.routine_jobs(routine, planned.plan, catalog)
        return assign(jobs, characters, routine.cycle_days * DAY)

    def with_characters(self, settings: Settings) -> Settings:
        """``settings`` with skills and slots from the characters, where it asks for
        them (see catalog.character_skills). Unchanged when no skills were read."""
        if not settings.blueprints_from_characters and settings.character_blueprints:
            settings = settings.model_copy(update={"character_blueprints": {}})
        if not (
            settings.skills.from_characters
            or settings.slots.from_characters
            or settings.blueprints_from_characters
        ):
            return settings
        settings = settings.model_copy(deep=True)
        if settings.blueprints_from_characters:
            settings.character_blueprints = {
                type_id: BlueprintOverride(me=me, te=te)
                for type_id, (me, te) in character_blueprints.originals(
                    self._blueprint_lists()
                ).items()
            }
        skills = self.character_skills()
        static = self.static
        if not skills or static is None:
            return settings
        if settings.skills.from_characters:
            settings.skills.default_level = 0
            settings.skills.levels = {
                static.types[skill_id].item.name: level
                for skill_id, level in sorted(character_skills.levels(skills).items())
                if skill_id in static.types and level > 0
            }
        if settings.slots.from_characters:
            counts = character_skills.slots(skills, static.type_id)
            settings.slots.manufacturing = counts[SlotKind.MANUFACTURING]
            settings.slots.reaction = counts[SlotKind.REACTION]
            settings.slots.science = counts[SlotKind.SCIENCE]
        return settings

    def _blueprint_lists(self, dataset: str = "blueprints") -> list[list[dict[str, Any]]]:
        """A dataset's lists as read from your characters and corporations."""
        snapshots = self.snapshot_store()
        return [
            snapshots.load(s.kind, s.owner_id, s.dataset) or []
            for s in self.current_snapshots()
            if s.dataset == dataset and s.fetched_at is not None
        ]

    def owned_originals(self) -> dict[int, int]:
        """Blueprint -> originals held: from the blueprint lists read from EVE, or seen
        in copy, research and reaction jobs where that's more; else 1 if listed as owned."""
        counts = character_blueprints.original_counts(self._blueprint_lists())
        in_jobs = character_blueprints.originals_in_jobs(self._blueprint_lists("jobs"))
        for bp_id, n in in_jobs.items():
            counts[bp_id] = max(n, counts.get(bp_id, 0))
        for bp_id in self.settings.owned_blueprints:
            counts.setdefault(bp_id, 1)
        return counts

    def apply_characters(self) -> None:
        """Save the characters' skills and slots into the settings, if they changed.

        Locked, so settings you save meanwhile wait and aren't overwritten by this copy.
        """
        with self.lock:
            settings = self.with_characters(self.settings)
            if settings.model_dump() != self.settings.model_dump():
                self.save_settings(settings)

    def sync_stock(self) -> None:
        """Replace each assigned build site's stock with its hangars' contents, plus
        what running jobs there will deliver."""
        sites = self.location_store().sites()
        if not sites:
            return
        hangars = self.hangars()
        coming = industry_jobs.on_the_way(self.industry_jobs())
        by_site: dict[str, Counter[int]] = {site: Counter() for site in sites.values()}
        for location_id, site in sites.items():
            by_site[site].update(hangars.get(location_id, Counter()))
            by_site[site].update(coming.get(location_id, Counter()))
        stock = self._stock_store()
        for site, units in by_site.items():
            stock.save(site, dict(units))

    def set_stock_locations(self, sites: dict[int, str]) -> None:
        """Assign hangars to build sites, then refresh those sites' stock. A site no
        hangar feeds any more loses the stock that came from EVE."""
        locations = self.location_store()
        before = set(locations.sites().values())
        locations.set_sites(sites)
        stock = self._stock_store()
        for site in before - {s for s in sites.values() if s}:
            stock.delete(site)
        self.sync_stock()

    @staticmethod
    def _read(
        esi: EsiClient,
        snapshots: SnapshotStore,
        login: CharacterLogin,
        kind: str,
        owner_id: int,
        dataset: Dataset,
    ) -> None:
        """Read one dataset into its snapshot; an ESI refusal is recorded on it."""
        try:
            data = character_data.read(esi, login, dataset, owner_id)
        except EsiError as e:
            snapshots.save_problem(
                kind, owner_id, dataset.name, f"ESI {e.status_code}", login.character_id
            )
            return
        snapshots.save(
            kind,
            owner_id,
            dataset.name,
            data,
            character_data.count(data),
            login.character_id,
            character_data.modified_at(esi, login, dataset, owner_id),
        )

    def start_evaluate(self) -> bool:
        return self._run("evaluate", "Costing every item", self._evaluate_all)

    def start_price_refresh(self) -> bool:
        return self._run("prices", "Fetching prices, cost indices and orders", self._refresh)

    def start_history_fetch(self) -> bool:
        return self._run("history", "Fetching market history", self._fetch_history)

    def start_sde_update(self) -> bool:
        return self._run("sde", "Checking for a new SDE release", self._sde_update)

    def needs_evaluation(self) -> bool:
        with self.lock:
            return (
                self.static is not None
                and self.prices is not None
                and (
                    self.results.settings_version != self.settings_version
                    or self.results.prices_version != self.prices_version
                )
            )

    def _refresh(self) -> None:
        cache = HttpCache(self.db_path.with_name("http_cache.sqlite3"))
        esi = EsiClient(self.config.esi, cache)
        try:
            self._market_store().refresh(esi, self.settings.market)
        finally:
            esi.close()
            cache.close()
        self.load_prices()
        self.start_evaluate()

    def _fetch_history(self) -> None:
        """Fetch history for the most promising items, then re-cost with it."""
        cfg = self.config.history
        region = self.settings.market.region_id
        store = self._market_store()
        with self.lock:
            rows = list(self.results.rows)
            favorites = set(self.settings.favorites)
            wanted = self.settings.weekly.wants
        queue = history_queue(
            rows,
            favorites,
            store.history_fetched_at(region),
            now=time.time(),
            max_age_seconds=cfg.max_age_hours * 3600,
            limit=cfg.types_per_run,
            wanted=wanted,
        )
        job = self.jobs["history"]
        job.total = len(queue)

        def progress(done: int, total: int) -> None:
            job.done = done

        cache = HttpCache(self.db_path.with_name("http_cache.sqlite3"))
        esi = EsiClient(self.config.esi, cache)
        try:
            fetch_history(
                esi,
                store,
                region,
                queue,
                self._history_limiter,
                today=lambda: published_before(datetime.now(UTC)),
                progress=progress,
            )
        finally:
            esi.close()
            cache.close()
        self.load_prices()  # carries the new units per day
        self.start_evaluate()

    def _sde_update(self) -> None:
        sync = self.sde_sync()
        try:
            result = sync.update()
        finally:
            sync.close()
        with self.lock:
            current = self.static.release.get("release") if self.static else None
        if result.live_release != current:
            self.load_static()
            self.start_evaluate()

    def _evaluate_all(self) -> None:
        with self.lock:
            settings_version, prices_version = self.settings_version, self.prices_version
        owned, assumed = self.catalog(), self.catalog(assume_owned=True)
        if owned is None or assumed is None:
            return
        entries = owned.entries()
        job = self.jobs["evaluate"]
        job.total = len(entries)
        rows: list[Row] = []
        for i, entry in enumerate(entries):
            row = _evaluate_row(entry, owned, assumed)
            if row is not None:
                rows.append(row)
            job.done = i + 1
        with self.lock:
            self.results = Results(rows, time.time(), settings_version, prices_version)

    def set_runs(self, type_id: int, runs: int) -> None:
        """Cost one item at ``runs`` runs, re-costing only its row of the table."""
        runs = max(1, min(runs, MAX_RUNS))
        with self.lock:
            settings = self.settings.model_copy(deep=True)
            if runs == 1:
                settings.runs.pop(type_id, None)
            else:
                settings.runs[type_id] = runs
            self._settings_store().save(settings)
            self.settings = settings
            current = self.results.settings_version == self.settings_version
            if not current or self.jobs["evaluate"].running:
                # A full run is due or under way with the old runs: let it start over.
                self.settings_version += 1
                return
        owned, assumed = self.catalog(), self.catalog(assume_owned=True)
        if owned is None or assumed is None:
            return
        entry = next((e for e in owned.entries() if e.info.item.type_id == type_id), None)
        row = None if entry is None else _evaluate_row(entry, owned, assumed)
        with self.lock:
            if self.results.settings_version != self.settings_version:
                return  # settings changed meanwhile; a full run will redo the table
            rows = [r for r in self.results.rows if r.type_id != type_id]
            if row is not None:
                index = next(
                    (i for i, r in enumerate(self.results.rows) if r.type_id == type_id),
                    len(rows),
                )
                rows.insert(index, row)
            self.results = Results(
                rows,
                self.results.computed_at,
                self.results.settings_version,
                self.results.prices_version,
            )

    def evaluate_one(self, type_id: int) -> tuple[ItemResult | None, Catalog | None]:
        owned = self.catalog()
        if owned is None:
            return None, None
        entry = next((e for e in owned.entries() if e.info.item.type_id == type_id), None)
        catalog = owned if entry is None or entry.obtainable else self.catalog(assume_owned=True)
        if catalog is None:
            return None, None
        runs = self.settings.runs.get(type_id, 1)
        return catalog.evaluate(type_id, runs, always_pool=True), catalog

    # -- stockpiles and build plans ---------------------------------------------------

    def stock_sites(self) -> list[str]:
        """Every facility in settings, then stockpiles of sites no longer in settings."""
        names = [f.name for f in self.settings.facilities]
        stored = self._stock_store().sites()
        return names + sorted(s for s in stored if s not in names)

    def stock(self) -> dict[str, dict[int, int]]:
        return self._stock_store().load_all()

    def save_stock(self, site: str, text: str, *, add: bool) -> ParsedStock:
        static = self.static
        if static is None:
            raise RuntimeError("static data is not loaded")
        parsed = parse_stock(
            text,
            static.find_type,
            skip=lambda t: static.types[t].item.category_id == BLUEPRINT_CATEGORY,
        )
        self._stock_store().save(site, parsed.quantities, add=add)
        return parsed

    def delete_stock(self, site: str) -> None:
        self._stock_store().delete(site)

    def projects(self) -> ProjectStore:
        return ProjectStore(connect(self.db_path))

    def plan(self, project: Project, use_stock: bool = True) -> PlannedProject | None:
        """Plan a project; every non-invented blueprint counts as owned.

        Inputs whose sell orders are too thin to buy the whole quantity near the
        cheapest price are built instead, when that makes the plan cheaper.
        ``use_stock`` False plans as if the hangars were empty: a cycle once the
        operation runs, when this cycle's stock is used up.
        """
        first = self.catalog(
            assume_owned=True,
            always_build=project.always_build,
            always_buy=project.always_buy,
        )
        if first is None:
            return None
        stock = self.stock()
        sites = self.stock_sites() if project.sites is None else project.sites
        chosen = {s: stock.get(s, {}) if use_stock else {} for s in sites}

        def plan_with(extra: frozenset[int]) -> PlannedProject:
            catalog = first
            if extra:
                more = self.catalog(
                    assume_owned=True,
                    always_build=[*project.always_build, *sorted(extra)],
                    always_buy=project.always_buy,
                )
                catalog = more if more is not None else first
            planned = plan_project(
                catalog,
                project.items,
                chosen,
                build_all=project.build_all or catalog.settings.build_all,
                confidence=project.confidence / 100,
                max_job_seconds=catalog.settings.max_job_days * 86400 or None,
                max_reaction_seconds=catalog.settings.slots.reaction_login_days * 86400 or None,
            )
            return self._with_depth(planned, catalog.settings)

        def can_build(type_id: int) -> bool:
            return first.recipe(type_id) is not None and first.force.get(type_id) != Decision.BUY

        def name(type_id: int) -> str:
            item = first.static.item(type_id)
            return item.name if item else str(type_id)

        return build_thin_purchases(plan_with, can_build, name)

    def _with_depth(self, planned: PlannedProject, settings: Settings) -> PlannedProject:
        """Walk the sell orders for the purchases, when inputs are bought from them."""
        market = settings.market
        if market.input_price != PriceSide.SELL:
            return planned  # buying through buy orders: you set the price, no book to walk
        custom = set(market.custom_prices) if market.use_custom_prices else set()
        wanted = {line.item.type_id for line in planned.plan.purchases} - custom
        levels = self._market_store().sell_levels(market, wanted)
        return with_depth(planned, levels, skip=custom)

    def row_quantity(self, type_id: int) -> int:
        """Units the item table shows for an item (its runs x units per run)."""
        with self.lock:
            row = next((r for r in self.results.rows if r.type_id == type_id), None)
        return row.quantity if row is not None and row.quantity > 0 else 1

    # -- periodic SDE check -------------------------------------------------------

    def start_scheduler(self) -> None:
        """Check for a new SDE release now, then N hours after each check finishes; read
        logged-in characters every ``sso.read_every_minutes``."""

        def loop() -> None:
            interval = self.config.sde.check_interval_hours * 3600
            while not self._stop.is_set():
                self.start_sde_update()
                while self.jobs["sde"].running and not self._stop.wait(5):
                    pass
                if self._stop.wait(interval):
                    return

        threading.Thread(target=loop, name="sde-scheduler", daemon=True).start()

        if self.config.sso.read_every_minutes and self.config.sso.client_id:
            threading.Thread(
                target=self._read_characters_regularly, name="character-reader", daemon=True
            ).start()

    def _read_characters_regularly(self) -> None:
        """A minute after startup, then every ``sso.read_every_minutes``, until stopped."""
        minutes = self.config.sso.read_every_minutes
        while not self._stop.wait(60):
            if self.character_store().list():
                self.start_character_check()
            if self._stop.wait(max(0.0, minutes * 60 - 60)):
                return

    def stop(self) -> None:
        self._stop.set()


def _evaluate_row(entry: CatalogEntry, owned: Catalog, assumed: Catalog) -> Row | None:
    catalog = owned if entry.obtainable else assumed
    type_id = entry.info.item.type_id
    result = catalog.evaluate(type_id, catalog.settings.runs.get(type_id, 1))
    if result is None:
        return None
    row = to_row(entry, result, catalog)
    if not result.variants:
        return row
    return replace(row, variants=tuple(to_row(entry, v, catalog) for v in result.variants))


def to_row(entry: CatalogEntry, result: ItemResult, catalog: Catalog) -> Row:
    ev = result.evaluation
    info = entry.info
    flags = tuple(str(f) for f in result.flags)
    if ev is None:
        return Row(
            info.item.type_id,
            info.item.name,
            info.group_name,
            info.category_name,
            entry.tech,
            entry.ship_class,
            entry.activity.value,
            entry.obtainable,
            0,
            0,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            flags or (str(Flag.NO_BLUEPRINT),),
        )
    slots = slot_use(ev, result.invention)
    sold_per_day = catalog.prices.units_per_day.get(info.item.type_id)
    fees = (
        (ev.sales_tax or Decimal(0)) + (ev.broker_fee or Decimal(0))
        if ev.sales_tax is not None
        else None
    )
    return Row(
        type_id=info.item.type_id,
        name=info.item.name,
        group=info.group_name,
        category=info.category_name,
        tech=entry.tech,
        ship_class=entry.ship_class,
        activity=entry.activity.value,
        obtainable=entry.obtainable,
        runs=ev.plan.runs,
        quantity=ev.quantity,
        seconds=ev.plan.seconds,
        cost=ev.cost,
        revenue=ev.revenue,
        fees=fees,
        shipping=ev.shipping,
        profit=ev.profit,
        roi=ev.roi,
        isk_per_hour=ev.isk_per_hour,
        isk_per_m3=ev.isk_per_m3,
        me=ev.plan.me,
        te=ev.plan.te,
        on_market=catalog.prices.sell_volume.get(info.item.type_id),
        decryptor=result.invention.decryptor.name if result.invention else None,
        flags=flags,
        average_price=info.item.type_id in catalog.sell_from_average,
        excess=ev.excess,
        custom_runs=catalog.settings.runs.get(info.item.type_id, 1) != 1,
        units_per_day=sold_per_day,
        days_to_sell=days_to_sell(ev.quantity, sold_per_day, catalog.settings.market.market_share),
        units_per_job=(
            result.invention.runs_per_success * (ev.quantity // ev.plan.runs)
            if result.invention and ev.plan.runs
            else None
        ),
        manufacturing_days=slots.manufacturing / DAY,
        reaction_days=slots.reaction / DAY,
        science_days=slots.science / DAY,
        lead_days=slots.lead / DAY,
    )


def history_queue(
    rows: Sequence[Row],
    favorites: Collection[int],
    fetched_at: Mapping[int, float],
    *,
    now: float,
    max_age_seconds: float,
    limit: int,
    wanted: Callable[[str, str, str], bool] = lambda category, tech, group: True,
) -> list[int]:
    """Items to fetch market history for, most useful first, at most ``limit``.

    Only items with sell orders at the hub (others have no market to ask
    about, and each refusal counts against ESI's error limit). Favorites
    come first, then profitable items by ISK per slot-day: first those the
    weekly plan can use (blueprint obtainable, nothing flagged, and ``wanted``
    by its category and tech level), then the rest.
    Items fetched less than ``max_age_seconds`` ago are skipped.
    """

    def fresh(type_id: int) -> bool:
        return now - fetched_at.get(type_id, float("-inf")) < max_age_seconds

    candidates = [r for r in rows if r.on_market and not fresh(r.type_id)]
    picked = [r for r in candidates if r.type_id in favorites]
    profitable = [r for r in candidates if r.type_id not in favorites and r.profit and r.profit > 0]
    profitable.sort(
        key=lambda r: (
            r.obtainable and not r.flags and wanted(r.category, r.tech, r.group),
            r.isk_per_slot_day or Decimal(0),
        ),
        reverse=True,
    )
    return [r.type_id for r in [*picked, *profitable][:limit]]
