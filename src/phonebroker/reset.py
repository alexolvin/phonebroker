"""Phone state reset — before/after each lease and on revoke.

Sequence:
  Start: force-stop platform packages → HOME → WAKEUP → swipe → IME to ADBKeyBoard
  End:   force-stop platform packages → HOME → SLEEP → IME to system default

All ADB calls are wrapped: if the phone is offline, reset degrades gracefully
(logs the error) instead of blocking.
"""

import logging
import subprocess

from phonebroker import adb, db
from phonebroker.config import load_config
from phonebroker.exceptions import ADBError

logger = logging.getLogger(__name__)


def _platform_packages() -> list[str]:
    """Get all effective platform packages (manual from config + auto from
    SQLite). Manual binding takes priority over the auto-binding."""
    cfg = load_config()
    pkgs: list[str] = []
    try:
        conn = db.get_connection()
    except Exception as e:  # DB unavailable (first run / phone offline)
        logger.warning("reset: cannot open DB for platform packages: %s", e)
        return [pf.package for pf in cfg.platforms.values() if pf.package]
    try:
        for platform, pcfg in cfg.platforms.items():
            eff = db.get_effective_package(
                conn, platform=platform, manual_package=pcfg.package
            )
            if eff and eff[0]:
                pkgs.append(eff[0])
    finally:
        conn.close()
    return pkgs


def _safe(fn, *args, **kwargs):
    """Run an ADB operation, log and continue on failure (phone may be offline)."""
    try:
        fn(*args, **kwargs)
    except (ADBError, subprocess.TimeoutExpired) as e:
        logger.warning("reset: %s failed (phone offline?): %s", fn.__name__, e)


def _safe_unlock(cfg) -> None:
    """Dismiss the keyguard: wait for it to appear, swipe, verify (dumpsys).

    The keyguard is drawn with a delay after WAKEUP; an immediate swipe is a
    no-op, so unlock_keyguard polls for it before swiping.
    """
    try:
        if not adb.unlock_keyguard(cfg.unlock_swipe):
            logger.warning("reset: keyguard still shown after unlock attempts")
    except (ADBError, subprocess.TimeoutExpired) as e:
        logger.warning("reset: keyguard check failed (phone offline?): %s", e)


SYSTEM_PACKAGES_TO_RESET = [
    "com.google.android.documentsui",
]


def reset_before_lease() -> None:
    """Prepare phone for a new lease: clean state + unlocked + ADBKeyBoard active."""
    cfg = load_config()
    # 1. Force-stop all platform packages and system picker/dialog packages
    for pkg in _platform_packages() + SYSTEM_PACKAGES_TO_RESET:
        _safe(adb.force_stop, pkg)

    # 2. HOME
    _safe(adb.keyevent, 3)

    # 3. WAKEUP
    _safe(adb.keyevent, 224)

    # 4. Dismiss keyguard (wait for it, swipe, verify via dumpsys)
    _safe_unlock(cfg)

    # 5. Activate ADBKeyBoard
    _safe(adb.set_ime, cfg.ime.adbkeyboard)


def reset_after_lease(lease_id: str | None = None) -> None:
    """Clean up after lease ends: stop apps, home, sleep, restore IME + dev state."""
    cfg = load_config()

    # 1. Force-stop all platform packages and system picker/dialog packages
    for pkg in _platform_packages() + SYSTEM_PACKAGES_TO_RESET:
        _safe(adb.force_stop, pkg)

    # 1b. Force-stop dev packages owned by this lease's client (PB-U)
    if lease_id:
        _force_stop_dev_packages(lease_id)

    # 2. HOME
    _safe(adb.keyevent, 3)

    # 3. SLEEP
    _safe(adb.keyevent, 223)

    # 4. Restore system IME
    if cfg.ime.system_default:
        _safe(adb.set_ime, cfg.ime.system_default)

    # 5. Restore dev state (screen_timeout, media_volume, app_locale)
    if lease_id:
        _restore_dev_state(lease_id)


def _force_stop_dev_packages(lease_id: str) -> None:
    """Force-stop all dev packages owned by the lease's client."""
    try:
        conn = db.get_connection()
    except Exception:
        return
    try:
        row = db.get_lease(conn, lease_id)
        if row is None:
            return
        client = row["project"]
        packages = db.get_client_dev_packages(conn, client)
        for pkg in packages:
            _safe(adb.force_stop, pkg)
    finally:
        conn.close()


def _restore_dev_state(lease_id: str) -> None:
    """Restore device state values saved during the lease (PB2-4)."""
    conn = db.get_connection()
    try:
        serial = load_config().adb.serial
        ts = load_config().get_op_timeout()

        # Restore screen_off_timeout
        screen_timeout = db.get_lease_state(conn, lease_id, "screen_off_timeout")
        if screen_timeout:
            _safe(adb._adb_shell, serial,
                  ["settings", "put", "system", "screen_off_timeout", screen_timeout],
                  timeout_s=ts)

        # Restore media_volume (via volume keyevents — see adb.set_media_volume;
        # `cmd media_session volume --set` is a no-op on this HyperOS build).
        media_volume = db.get_lease_state(conn, lease_id, "media_volume")
        if media_volume:
            try:
                _safe(adb.set_media_volume, serial, int(media_volume), timeout_s=ts)
            except (ValueError, TypeError):
                pass

        # Restore app_locale
        app_locale = db.get_lease_state(conn, lease_id, "app_locale")
        app_locale_pkg = db.get_lease_state(conn, lease_id, "app_locale_pkg")
        # Restore by re-issuing set-app-locales with the saved codes. An empty
        # saved value (app had no override, "[]") must still be restored: an
        # empty list clears the override back to [] on this HyperOS build
        # (there is no clear-app-locales subcommand) — so key on the package,
        # not on whether the saved codes are non-empty.
        if app_locale_pkg:
            _safe(adb._adb_shell, serial,
                  ["cmd", "locale", "set-app-locales", app_locale_pkg,
                   "--locales", app_locale or ""],
                  timeout_s=ts)

        # Restore stay_on_while_plugged_in. Key on `is not None` (not truthy)
        # so a saved original of "0" is still restored.
        stay_on = db.get_lease_state(conn, lease_id, "stay_on_while_plugged_in")
        if stay_on is not None:
            _safe(adb._adb_shell, serial,
                  ["settings", "put", "global", "stay_on_while_plugged_in", stay_on],
                  timeout_s=ts)

        # Clear state entries
        db.clear_lease_state(conn, lease_id)
        conn.commit()
    finally:
        conn.close()
