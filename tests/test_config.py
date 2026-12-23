from pathlib import Path

import pytest
from pydantic import ValidationError

from industrytool.config import load_config

EXAMPLE = Path(__file__).parent.parent / "config" / "config.example.yaml"


def test_example_config_is_valid() -> None:
    cfg = load_config(EXAMPLE)
    assert cfg.esi.base_url.startswith("https://")
    assert cfg.esi.error_budget_per_minute < 100  # CCP's hard limit


def test_contact_is_required(tmp_path: Path) -> None:
    bad = tmp_path / "c.yaml"
    bad.write_text("esi: {app_name: x}\n")
    with pytest.raises(ValidationError):
        load_config(bad)


def test_unknown_keys_are_rejected(tmp_path: Path) -> None:
    bad = tmp_path / "c.yaml"
    bad.write_text("esi: {contact: a@b.co, typo_key: 1}\n")
    with pytest.raises(ValidationError):
        load_config(bad)


def test_error_budget_cannot_approach_ccp_limit(tmp_path: Path) -> None:
    bad = tmp_path / "c.yaml"
    bad.write_text("esi: {contact: a@b.co, error_budget_per_minute: 100}\n")
    with pytest.raises(ValidationError):
        load_config(bad)
