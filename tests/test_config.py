"""Tests for config loading and validation."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from pydantic import ValidationError

from phonebroker.config import (
    ADBConfig,
    BrokerConfig,
    DevSection,
    UnlockSwipe,
    load_config,
    reset_config,
    validate_config_file,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _reset():
    reset_config()
    yield
    reset_config()


def test_load_config_from_repo():
    cfg = load_config()
    assert cfg.port == 8090
    assert cfg.adb.serial
    assert "vinted" in cfg.platforms
    assert "facebook_marketplace" in cfg.platforms
    assert "sbazar_cz" in cfg.platforms
    assert "kleinanzeigen_de" in cfg.platforms
    assert "willhaben_at" in cfg.platforms
    assert "olx_pl" in cfg.platforms
    assert "sreality_cz" in cfg.platforms


def test_get_max_duration_default():
    cfg = load_config()
    assert cfg.get_max_duration("vinted", "background") == 900
    assert cfg.get_max_duration("kleinanzeigen_de", "background") == 300
    assert cfg.get_max_duration("sbazar_cz", "interactive") == 600


def test_get_max_duration_interactive():
    cfg = load_config()
    assert cfg.get_max_duration("vinted", "interactive") == 600


def _dev_cfg(dev_max_duration=None) -> BrokerConfig:
    """A minimal config whose dev pseudo-platform can carry a max_duration override."""
    return BrokerConfig(
        port=8090,
        heartbeat_timeout_s=60,
        check_interval_s=2,
        starvation_threshold=5,
        journal_retention_days=90,
        adb=ADBConfig(serial="test-serial"),
        unlock_swipe=UnlockSwipe(x1=1, y1=2, x2=3, y2=4),
        dev=DevSection(
            lease_platform="device",
            allowed_clients=["client_b"],
            max_duration_s=dev_max_duration or {},
            max_lease_s=3600,
            max_upload_mb=200,
            max_artifact_inline_kb=512,
            artifact_retention_days=30,
            op_timeouts_s={"default": 30},
            dumpsys_allow=[],
            locales_allow=[],
            app_file_path_re="^x$",
            instrument_class_re="^x$",
            fixture_name_re="^x$",
            fixtures_dirs={},
            screen_timeout_ms_range=[1, 2],
            screenrecord_max_s=30,
            logcat_max_lines=100,
        ),
        defaults={"background": 300, "interactive": 600},
    )


def test_dev_platform_uses_dev_max_duration_override():
    """Dev pseudo-platform honors dev.max_duration_s; the shared marketplace defaults stay untouched."""
    cfg = _dev_cfg(dev_max_duration={"interactive": 600})
    assert cfg.get_max_duration("device", "interactive") == 600
    # Priority not overridden falls back to the shared defaults.
    assert cfg.get_max_duration("device", "background") == 300


def test_dev_platform_falls_back_to_defaults_without_max_duration():
    cfg = _dev_cfg(dev_max_duration=None)
    assert cfg.get_max_duration("device", "interactive") == 600
    assert cfg.get_max_duration("device", "background") == 300


def test_health_no_limits_fields():
    """GET /health no longer reports limits_profile or limits_background."""
    from phonebroker.health import get_health

    with patch("phonebroker.health.adb.get_phone_state", return_value="device"), \
         patch("phonebroker.health.adb.get_usb_mode", return_value="ufp"):
        h = get_health()
    assert "limits_profile" not in h
    assert "limits_background" not in h


def test_unlock_swipe():
    cfg = load_config()
    assert cfg.unlock_swipe.x1 == 540
    assert cfg.unlock_swipe.y1 == 2000
    assert cfg.unlock_swipe.x2 == 540
    assert cfg.unlock_swipe.y2 == 500


def test_restart_readiness_timeout_default():
    """The readiness-timeout field has a sane default so configs without it still load."""
    cfg = _dev_cfg()
    assert cfg.restart_readiness_timeout_s == 30


def test_restart_readiness_timeout_override():
    cfg = _dev_cfg()
    cfg2 = cfg.model_copy(update={"restart_readiness_timeout_s": 45})
    assert cfg2.restart_readiness_timeout_s == 45


def test_validate_config_file_accepts_repo_config():
    cfg = validate_config_file(_REPO_ROOT / "config" / "broker.yaml")
    assert isinstance(cfg, BrokerConfig)
    assert cfg.restart_readiness_timeout_s >= 1


def test_validate_config_file_rejects_removed_limits_key(tmp_path):
    """PB-NL4 incident: a config generator wrote platforms[X].limits = {}.

    PlatformConfig is extra='forbid', so the broker's own model must reject it —
    this is exactly what took the broker down after `make platform` on 2026-12-03.
    """
    raw = yaml.safe_load((_REPO_ROOT / "config" / "broker.yaml").read_text())
    raw.setdefault("platforms", {})["bad_platform"] = {
        "package": "",
        "limits": {},
    }
    bad = tmp_path / "broker.yaml"
    bad.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValidationError):
        validate_config_file(bad)


def test_validate_config_file_rejects_nested_platform_dev(tmp_path):
    """A stray per-platform `dev` block (old PB2 shape) is also extra_forbidden."""
    raw = yaml.safe_load((_REPO_ROOT / "config" / "broker.yaml").read_text())
    raw.setdefault("platforms", {})["bad_platform"] = {
        "package": "",
        "dev": {"allowed_clients": ["x"]},
    }
    bad = tmp_path / "broker.yaml"
    bad.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValidationError):
        validate_config_file(bad)


def test_config_check_cli_exit_codes(tmp_path, capsys):
    """python -m phonebroker.config --check: 0 valid, 1 invalid, 2 usage."""
    from phonebroker.config import _main

    assert _main(["--check", str(_REPO_ROOT / "config" / "broker.yaml")]) == 0

    raw = yaml.safe_load((_REPO_ROOT / "config" / "broker.yaml").read_text())
    raw.setdefault("platforms", {})["bad_platform"] = {
        "package": "",
        "limits": {},
    }
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(raw))
    assert _main(["--check", str(bad)]) == 1
    out = capsys.readouterr().err
    assert "bad_platform" in out

    assert _main([]) == 2
