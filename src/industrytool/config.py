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


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    esi: EsiConfig
    storage: StorageConfig = StorageConfig()
    sde: SdeConfig = SdeConfig()


def load_config(path: Path) -> Config:
    """Load and validate a YAML config file. Raises on bad or missing values."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return Config.model_validate(raw)


GAME_CONSTANTS_PATH = Path(__file__).resolve().parents[2] / "config" / "game.yaml"


def load_game_constants(path: Path = GAME_CONSTANTS_PATH) -> GameConstants:
    """Load game constants (taxes, SCC surcharge, invention terms) from YAML."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return GameConstants.model_validate(raw)
