"""PhoneBroker configuration.

The single source of configuration is /etc/phonebroker/broker.yaml (runtime).
In development/tests, the repo's config/broker.yaml is used as fallback.

All tunables live in YAML, validated by Pydantic models. No hardcoded values
in source code (checked by check_hardcode.py).
"""

import os
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

# Runtime config path (production)
_RUNTIME_CONFIG = Path("/etc/phonebroker/broker.yaml")
# Repo defaults (development/tests)
# This file: <root>/src/phonebroker/config.py → root is 3 levels up
_REPO_CONFIG = Path(__file__).resolve().parent.parent.parent / "config" / "broker.yaml"


class DevSection(BaseModel):
    """Top-level dev configuration (PB-U: universal dev mode).

    Replaces per-platform dev blocks. The dev lease uses a pseudo-platform
    name (`lease_platform`); any client in `allowed_clients` may lease it.
    All tunables are config-driven (no literals in code).
    """
    model_config = ConfigDict(extra="forbid")
    lease_platform: str = "device"
    allowed_clients: list[str] = Field(default_factory=list)
    # Per-priority max lease duration for the dev pseudo-platform (seconds).
    # Empty = fall back to `defaults` (previous behavior).
    max_duration_s: dict[str, int] = Field(default_factory=dict)
    max_lease_s: int
    max_upload_mb: int
    max_artifact_inline_kb: int
    artifact_retention_days: int
    op_timeouts_s: dict[str, int]
    dumpsys_allow: list[str]
    locales_allow: list[str]
    app_file_path_re: str
    instrument_class_re: str
    fixture_name_re: str
    fixtures_dirs: dict[str, str]
    screen_timeout_ms_range: list[int]
    screenrecord_max_s: int
    logcat_max_lines: int
    # AppOps the broker sets to `allow` after every successful dev install of a
    # kind=app package (PB-U4 §2.2). On Xiaomi/MIUI/HyperOS the app must be
    # allowed to start activities from the background + autostart, otherwise
    # `am instrument` (a background process) hangs waiting for the activity.
    # The permission is bound to the package install and lost on uninstall, so
    # the broker re-applies it on each install. List of op names/codes lives
    # here (config), not in code. Empty list = no post-install appops.
    post_install_appops: list[str] = Field(default_factory=list)


class RemoteConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tailscale_serve_https_port: int | None = None


class PlatformConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    package: str = ""
    user_id: int = 0
    keywords: list[str] = Field(default_factory=list)
    max_duration_s: dict[str, int] = Field(default_factory=dict)


class ADBConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    serial: str


class UnlockSwipe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x1: int
    y1: int
    x2: int
    y2: int


class IMEConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    system_default: str = ""
    adbkeyboard: str = "com.android.adbkeyboard/.AdbIME"


class ADBKeyBoardConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = ""
    sha256: str = ""


class TelegramConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_base_url: str = ""


class ClientConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    env_file: str = ""


class MediaConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    register_methods: list[str] = Field(default_factory=lambda: ["b1", "b2"])


class BrokerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    port: int
    heartbeat_timeout_s: int
    check_interval_s: int
    starvation_threshold: int
    journal_retention_days: int
    # Seconds to poll /health for HTTP 200 after a broker restart before a
    # config-changing command declares failure. Config-driven (check_hardcode
    # Rule 5 forbids a bare numeric literal in a field default, hence Field()).
    restart_readiness_timeout_s: int = Field(default=30)

    adb: ADBConfig
    unlock_swipe: UnlockSwipe
    ime: IMEConfig = Field(default_factory=IMEConfig)
    adbkeyboard: ADBKeyBoardConfig = Field(default_factory=ADBKeyBoardConfig)
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)
    platforms: dict[str, PlatformConfig] = Field(default_factory=dict)
    defaults: dict[str, int] = Field(default_factory=dict)
    clients: dict[str, ClientConfig] = Field(default_factory=dict)
    data_dir: str = "/var/lib/phonebroker"
    media: MediaConfig = Field(default_factory=MediaConfig)
    dev: DevSection
    remote: RemoteConfig = Field(default_factory=RemoteConfig)

    def get_max_duration(self, platform: str, priority: str) -> int:
        """Get effective max lease duration (seconds) for a platform+priority."""
        if platform == self.dev.lease_platform:
            if priority in self.dev.max_duration_s:
                return self.dev.max_duration_s[priority]
            return self.defaults.get(priority, 3600)
        pf = self.platforms.get(platform)
        if pf and priority in pf.max_duration_s:
            return pf.max_duration_s[priority]
        return self.defaults.get(priority, 3600)

    def is_dev_platform(self, platform: str) -> bool:
        """True if the platform is the dev pseudo-platform."""
        return platform == self.dev.lease_platform

    def is_dev_client(self, project: str) -> bool:
        """True if the client is allowed to use the dev lease."""
        return project in self.dev.allowed_clients

    def get_dev_max_lease_s(self, platform: str = "") -> int:
        """Effective max lease seconds for a dev platform."""
        return self.dev.max_lease_s

    def get_op_timeout(self, op_name: str = "default") -> int:
        """Timeout (seconds) for a named operation from dev.op_timeouts_s."""
        timeouts = self.dev.op_timeouts_s
        if op_name in timeouts:
            return timeouts[op_name]
        if "default" not in timeouts:
            raise ValueError(
                f"op_timeouts_s has no 'default' key and no '{op_name}' entry"
            )
        return timeouts["default"]


def _find_config() -> Path:
    if _RUNTIME_CONFIG.is_file() and os.access(_RUNTIME_CONFIG, os.R_OK):
        return _RUNTIME_CONFIG
    if _REPO_CONFIG.is_file():
        return _REPO_CONFIG
    raise FileNotFoundError(
        f"No broker.yaml found: checked {_RUNTIME_CONFIG} and {_REPO_CONFIG}"
    )


_config_instance: BrokerConfig | None = None


def load_config() -> BrokerConfig:
    """Load and validate broker configuration. Cached after first call."""
    global _config_instance
    if _config_instance is not None:
        return _config_instance

    path = _find_config()
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    _config_instance = BrokerConfig.model_validate(raw)
    return _config_instance


def get_data_dir() -> Path:
    """The single source of the data directory path."""
    return Path(load_config().data_dir)


def reset_config() -> None:
    """Reset cached config (for tests)."""
    global _config_instance
    _config_instance = None


def validate_config_file(path: str | Path) -> BrokerConfig:
    """Load and validate one config file with the broker's own models.

    Used by the config-deploy scripts (scripts/broker_ops.sh) so that a command
    which rewrites /etc/phonebroker/broker.yaml verifies the result with the
    SAME Pydantic model the service loads, *before* restarting. A file that
    fails validation never takes the broker down: the caller rolls back and
    exits non-zero while the service keeps running on its previous config.

    Returns the validated BrokerConfig on success; raises ValidationError,
    yaml.YAMLError, or FileNotFoundError on failure.
    """
    p = Path(path)
    with open(p, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    return BrokerConfig.model_validate(raw)


def _main(argv: list[str]) -> int:
    """CLI: ``python -m phonebroker.config --check [PATH]``.

    Validates a broker config file and exits 0 (valid) / 1 (invalid) / 2 (usage).
    With no PATH it validates the auto-detected config (runtime, else repo).
    """
    import sys

    args = argv if argv is not None else []
    if not (len(args) >= 1 and args[0] == "--check"):
        print("usage: python -m phonebroker.config --check [PATH]", file=sys.stderr)
        return 2
    path = args[1] if len(args) > 1 else None
    try:
        if path is None:
            path = _find_config()
        validate_config_file(path)
    except FileNotFoundError as e:
        print(f"CONFIG INVALID: {e}", file=sys.stderr)
        return 1
    except yaml.YAMLError as e:
        print(f"CONFIG INVALID: YAML parse error: {e}", file=sys.stderr)
        return 1
    except ValidationError as e:
        print(f"CONFIG INVALID ({e.error_count()} error(s)):", file=sys.stderr)
        for err in e.errors():
            loc = ".".join(str(x) for x in err["loc"])
            print(f"  {loc}: {err['msg']}", file=sys.stderr)
        return 1
    print(f"CONFIG OK: {path}")
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(_main(sys.argv[1:]))
