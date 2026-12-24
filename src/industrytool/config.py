"""Validated application configuration, loaded from YAML."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from industrytool.engine.constants import GameConstants


class EsiConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contact: str = Field(min_length=3, description="Email or other contact, sent in User-Agent")
    app_name: str = "industrytool"
    base_url: str = "https://esi.evetech.net"
    compatibility_date: str = "2025-09-30"
    timeout_seconds: float = Field(default=30, gt=0)
    max_retries: int = Field(default=3, ge=0, le=10)
    error_budget_per_minute: int = Field(default=50, ge=1, le=90)
    # Pause until reset when CCP's X-ESI-Error-Limit-Remain falls to this value or lower.
    error_limit_remain_floor: int = Field(default=20, ge=0, le=99)
    low_tokens_threshold: int = Field(default=10, ge=0)
    low_tokens_pause_seconds: float = Field(default=5, ge=0)
    # Pages of one paginated list fetched at once. The Forge's orders are ~425
    # pages; one at a time takes longer than ESI's 5-minute snapshot, so the
    # pages would never all come from the same snapshot.
    parallel_pages: int = Field(default=8, ge=1, le=20)


class StorageConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    database_path: Path = Path("data/industrytool.sqlite3")
    # Built SDE databases and downloaded SDE table files live here.
    sde_dir: Path = Path("data/sde")


class SdeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str = "https://sde.evetech.net"
    tenant: str = "tranquility"
    # How often to look for a new SDE release while the app runs.
    check_interval_hours: float = Field(default=6, gt=0)
    timeout_seconds: float = Field(default=120, gt=0)


class HistoryConfig(BaseModel):
    """Fetching market history (units sold per day). See market/history.py."""

    model_config = ConfigDict(extra="forbid")

    # CCP's limit is 100 requests per minute per IP, shared with anything else on it.
    requests_per_minute: int = Field(default=80, ge=1, le=100)
    # Items fetched per run, most promising first; 300 takes about 4 minutes.
    types_per_run: int = Field(default=300, ge=1)
    # ESI updates history once a day; an item fetched more recently is skipped.
    max_age_hours: float = Field(default=20, gt=0)


class SsoConfig(BaseModel):
    """EVE character login (EVE SSO). See esi/sso.py.

    The app logs in with PKCE, so it needs only the client ID, never the secret.
    """

    model_config = ConfigDict(extra="forbid")

    # From the app registered at developers.eveonline.com. Empty: login is off.
    client_id: str = ""
    # Must match the registered Callback URL exactly.
    callback_url: str = "http://127.0.0.1:8000/sso/callback"
    login_url: str = "https://login.eveonline.com"
    timeout_seconds: float = Field(default=30, gt=0)
    # Read logged-in characters' data this often while the app runs; 0 = only on
    # demand. ESI caches most of it for 5 to 60 minutes, so reading sooner gains nothing.
    read_every_minutes: float = Field(default=60, ge=0)


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    esi: EsiConfig
    storage: StorageConfig = StorageConfig()
    sde: SdeConfig = SdeConfig()
    history: HistoryConfig = HistoryConfig()
    sso: SsoConfig = SsoConfig()


def load_config(path: Path) -> Config:
    """Load and validate a YAML config file. Raises on bad or missing values."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return Config.model_validate(raw)


GAME_CONSTANTS_PATH = Path(__file__).resolve().parents[2] / "config" / "game.yaml"


def load_game_constants(path: Path = GAME_CONSTANTS_PATH) -> GameConstants:
    """Load game constants (taxes, SCC surcharge, invention terms) from YAML."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return GameConstants.model_validate(raw)
