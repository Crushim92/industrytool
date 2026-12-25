"""User build settings: facilities, skills, blueprints, market and fees.

Things in the game are referred to by name (structure, rig, system, skill) so
settings stay readable; names are resolved against the SDE when used.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from industrytool.engine.schedule import SlotKind
from industrytool.engine.types import Activity

DAY = Decimal(86400)
# Most ISK any amount entered may be (far above any real wallet), so a forged number
# like 1e999999 can't make the pages build giant integers.
MAX_ISK = Decimal(10) ** 15

# Most runs one item can be costed at, from the table or its settings, so a mistyped
# or forged number can't stall every recompute.
MAX_RUNS = 10_000


class ShipClass(StrEnum):
    STANDARD = "standard"
    CAPITAL = "capital"
    SUPERCAPITAL = "supercapital"


class PriceSide(StrEnum):
    SELL = "sell"  # lowest sell order
    BUY = "buy"  # highest buy order


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FacilitySettings(_Model):
    name: str
    structure: str | None = None  # structure type name; None = NPC station
    rigs: list[str] = Field(default_factory=list)
    system: str
    # Facility tax as a fraction (0.01 = 1%). None = NPC station rate.
    tax: Decimal | None = None
    activities: list[Activity]
    ship_classes: list[ShipClass] = Field(default_factory=lambda: [ShipClass.STANDARD])


class SkillSettings(_Model):
    # Take levels from logged-in characters on every read (catalog.character_skills):
    # their skills at the best level any has, untrained ones at 0.
    from_characters: bool = False
    default_level: int = Field(default=5, ge=0, le=5)
    levels: dict[str, int] = Field(default_factory=dict)  # skill name -> level
    # e.g. {"manufacturing": "0.96"} for a 4% manufacturing time implant
    implant_time_multipliers: dict[Activity, Decimal] = Field(default_factory=dict)


class SlotSettings(_Model):
    """Job slots across all characters, per kind of slot; the weekly cycle's length.

    Science slots run copying and invention (and research). Until characters
    come from ESI, these are totals entered by hand. A character with every
    slot skill at V has 11 of each kind.
    """

    # Count slots from logged-in characters' skills on every read.
    from_characters: bool = False
    manufacturing: int = Field(default=11, ge=0, le=1000)
    reaction: int = Field(default=11, ge=0, le=1000)
    science: int = Field(default=11, ge=0, le=1000)
    cycle_days: Decimal = Field(default=Decimal(7), gt=0, le=90)
    # Days between logins that start jobs, per kind: a job starts only at one.
    # 0: whenever a slot frees up.
    manufacturing_login_days: Decimal = Field(default=Decimal(1), ge=0, le=90)
    reaction_login_days: Decimal = Field(default=Decimal(7), ge=0, le=90)
    science_login_days: Decimal = Field(default=Decimal(7), ge=0, le=90)

    def counts(self) -> dict[SlotKind, int]:
        return {
            SlotKind.MANUFACTURING: self.manufacturing,
            SlotKind.REACTION: self.reaction,
            SlotKind.SCIENCE: self.science,
        }

    def logins(self) -> dict[SlotKind, Decimal]:
        """Seconds between logins per kind; kinds started whenever a slot frees are left out."""
        days = {
            SlotKind.MANUFACTURING: self.manufacturing_login_days,
            SlotKind.REACTION: self.reaction_login_days,
            SlotKind.SCIENCE: self.science_login_days,
        }
        return {kind: d * DAY for kind, d in days.items() if d}


class WeeklySettings(_Model):
    """The weekly allocator's limits, and the standing plan it suggests changes to."""

    capital: Decimal = Field(default=Decimal(20_000_000_000), ge=0, le=MAX_ISK)  # ISK tied up
    max_item_share: Decimal = Field(default=Decimal("0.25"), gt=0, le=1)  # of the capital
    max_changes: int = Field(default=3, ge=0, le=100)  # items changed per cycle
    standing_project: int | None = None  # project id of the running weekly plan
    # Build only these (item table labels); empty means any. Components are planned as usual.
    categories: list[str] = []
    techs: list[str] = []
    skip_rigs: bool = True  # rigs: many cheap jobs for their profit
    # The market screen: candidates whose market looks unsafe to sell into week after
    # week are left out. 0 turns a check off.
    max_price_premium: Decimal = Field(default=Decimal("1.1"), ge=0, le=100)
    max_days_listed: Decimal = Field(default=Decimal(12), ge=0, le=365)
    min_days_traded: int = Field(default=20, ge=0, le=30)
    min_trend: Decimal = Field(default=Decimal("0.6"), ge=0, le=100)
    # Profit from one manufacturing job of an invented item (one copy's runs): keeps
    # out items that need many installs for little profit.
    min_profit_per_job: Decimal = Field(default=Decimal(4_000_000), ge=0, le=MAX_ISK)
    # Profit a week an item must make to be in the plan at all: below it, its jobs
    # aren't worth a line on the to-do list.
    min_profit_per_week: Decimal = Field(default=Decimal(100_000_000), ge=0, le=MAX_ISK)
    # Build the plan's components and composites, buy the reaction products below them:
    # far fewer reactions to run for a little less profit.
    buy_intermediates: bool = True
    # Rotation: an item rotated out of the standing plan is left out of suggestions
    # until the date stored here (type id -> date), then may come back.
    bench_weeks: int = Field(default=4, ge=1, le=52)
    benched: dict[int, date] = {}
    # When "Week done" was pressed, oldest first (the Week page; the last few kept).
    week_marks: list[datetime] = []
    # Unsold output that's normal, in weeks of an item's output: last week's batch still
    # selling. Only stock above this is built less next cycle.
    normal_unsold_weeks: Decimal = Field(default=Decimal(1), ge=0, le=52)
    # Standing plan items built less this cycle for unsold stock: type id -> usual units
    # per cycle, which they go back to once the stock sells.
    usual_units: dict[int, int] = {}

    def is_benched(self, type_id: int, today: date) -> bool:
        until = self.benched.get(type_id)
        return until is not None and today < until

    def wants(self, category: str, tech: str, group: str = "") -> bool:
        """Whether the weekly plan may sell an item of this category, tech level and group."""
        if self.skip_rigs and "Rig" in group.split():
            return False
        return (not self.categories or category in self.categories) and (
            not self.techs or tech in self.techs
        )


class BlueprintOverride(_Model):
    me: int = Field(ge=0, le=10)
    te: int = Field(ge=0, le=20)


class MarketSettingsModel(_Model):
    region_id: int = 10000002  # The Forge
    station_id: int | None = 60003760  # Jita IV - Moon 4 - Caldari Navy Assembly Plant
    input_price: PriceSide = PriceSide.SELL
    output_price: PriceSide = PriceSide.SELL
    # Ignored: derived from output_price (selling into buy orders pays no broker
    # fee). Kept so older settings files still load.
    sell_with_order: bool = True
    accounting_level: int = Field(default=5, ge=0, le=5)
    broker_relations_level: int = Field(default=5, ge=0, le=5)
    advanced_broker_relations_level: int = Field(default=5, ge=0, le=5)
    # Times a sell order's price is lowered before it sells, to stay on top of the
    # undercutting; each costs part of the broker fee again.
    relists_per_sale: Decimal = Field(default=Decimal(2), ge=0, le=100)
    faction_standing: Decimal = Decimal(0)
    corp_standing: Decimal = Decimal(0)
    shipping_per_m3: Decimal = Decimal(0)
    shipping_collateral_rate: Decimal = Decimal(0)
    shipping_in_per_m3: Decimal = Decimal(0)  # bought materials to the build site
    custom_prices: dict[int, Decimal] = Field(default_factory=dict)
    use_custom_prices: bool = True
    # Share of an item's daily sales (market history) we expect to take with our
    # sell orders: sets the days to sell. 0.05 = 5%: about a third of a day's
    # volume each week, a share a steady seller can hold without a price war.
    market_share: Decimal = Field(default=Decimal("0.05"), gt=0, le=1)


class InventionSettings(_Model):
    decryptor: str = "optimal"  # "optimal", "none", or a decryptor name
    relic: str = "Intact"  # Intact, Malfunctioning or Wrecked


class Settings(_Model):
    facilities: list[FacilitySettings] = Field(
        default_factory=lambda: [
            FacilitySettings(
                name="Jita NPC station",
                system="Jita",
                # NPC stations cannot run reactions; add a refinery for those.
                activities=[a for a in Activity if a != Activity.REACTION],
                ship_classes=[ShipClass.STANDARD],
            )
        ]
    )
    skills: SkillSettings = SkillSettings()
    slots: SlotSettings = SlotSettings()
    weekly: WeeklySettings = WeeklySettings()
    market: MarketSettingsModel = MarketSettingsModel()
    invention: InventionSettings = InventionSettings()
    default_me: int = Field(default=10, ge=0, le=10)
    default_te: int = Field(default=20, ge=0, le=20)
    blueprints: dict[int, BlueprintOverride] = Field(default_factory=dict)
    # Blueprints not sold by NPCs that you have anyway (faction, LP store, ...).
    owned_blueprints: list[int] = Field(default_factory=list)
    # Take the originals your logged-in characters and corporations hold, with
    # their ME/TE, into character_blueprints on every read. ME/TE set by hand above
    # still win.
    blueprints_from_characters: bool = False
    character_blueprints: dict[int, BlueprintOverride] = Field(default_factory=dict)
    # Blueprints you can't get though the static data suggests you can (LP store
    # copies, say): neither NPC-sold nor invented. Owning one still counts.
    not_npc_seeded: list[int] = Field(default_factory=list)
    build_components: bool = True  # build an input when cheaper than buying it
    build_all: bool = False  # build every input that can be built, even when dearer
    force_buy: list[int] = Field(default_factory=list)
    force_build: list[int] = Field(default_factory=list)
    alpha_clone: bool = False
    # Longest job the planner schedules; longer ones are split. 0 = no limit.
    max_job_days: Decimal = Field(default=Decimal(30), ge=0)
    runs: dict[int, int] = Field(default_factory=dict)  # product type -> runs to cost
    favorites: list[int] = Field(default_factory=list)
    blacklist: list[int] = Field(default_factory=list)

    @field_validator("runs")
    @classmethod
    def _clamp_runs(cls, runs: dict[int, int]) -> dict[int, int]:
        """Keep runs from 1 to MAX_RUNS; clamped, not refused, so old files still load."""
        return {t: max(1, min(r, MAX_RUNS)) for t, r in runs.items()}

    def owns(self, bp_id: int) -> bool:
        """A blueprint listed as owned, or an original your characters hold."""
        return bp_id in self.owned_blueprints or bp_id in self.character_blueprints

    def me_te(self, bp_id: int) -> tuple[BlueprintOverride, str] | None:
        """An owned blueprint's ME/TE: set by hand, else your characters' original."""
        if bp_id in self.blueprints:
            return self.blueprints[bp_id], "owned (set ME/TE)"
        if bp_id in self.character_blueprints:
            return self.character_blueprints[bp_id], "owned (your original)"
        return None


INPUT_MODES = {
    "cheapest": "Cheapest: build or buy each input",
    "build": "Build everything",
    "buy": "Buy all inputs",
}


def input_mode(settings: Settings) -> str:
    """The build-or-buy choice as one of INPUT_MODES' keys."""
    if settings.build_all:
        return "build"
    return "cheapest" if settings.build_components else "buy"


def set_input_mode(settings: Settings, mode: str) -> None:
    if mode not in INPUT_MODES:
        raise ValueError(f"unknown input mode {mode!r}")
    settings.build_all = mode == "build"
    settings.build_components = mode != "buy"
