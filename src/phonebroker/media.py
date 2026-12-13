"""Media operations for the push_media lease operation.

Files are pushed to /sdcard/DCIM/Camera/phonebroker/<lease_id>/ and registered
in the media library (MediaStore). Registration methods are tried in order
(config: media.register_methods). The first working method is recorded in
the DB and journal for future use.

On lease end / revoke / maintenance: content delete by relative_path LIKE
+ directory deletion.
"""

import logging
import subprocess
import tempfile
import time
from pathlib import Path

from phonebroker import adb, db
from phonebroker.config import load_config
from phonebroker.exceptions import ADBError

logger = logging.getLogger("phonebroker.media")

# The only allowed location for pushed media
MEDIA_ROOT = "/sdcard/DCIM/Camera/phonebroker"

# Allowed image extensions
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}

# Limits
MAX_FILES = 20
MAX_FILE_SIZE = 15 * 1024 * 1024  # 15 MB

# Polling timeout for media registration check
REGISTER_CHECK_TIMEOUT_S = 15


def media_dir(lease_id: str, user_id: int = 0) -> str:
    """The media directory for a lease."""
    root = f"/storage/emulated/{user_id}/DCIM/Camera/phonebroker" if user_id else MEDIA_ROOT
    return f"{root}/{lease_id}"


def _rel_prefix(lease_id: str) -> str:
    """Relative path prefix for a lease's media directory."""
    return f"DCIM/Camera/phonebroker/{lease_id}/"


# ─── Registration methods ─────────────────────────────────────────────────


def _register_auto(lease_id: str, filenames: list[str]) -> str:
    """Auto-indexing: no command; wait for the phone to index the files itself."""
    return "auto-indexing (wait)"


def _register_b2(lease_id: str, filenames: list[str]) -> str:
    """am broadcast with explicit component (MediaReceiver)."""
    pkg = adb.find_media_provider_package()
    if not pkg:
        raise ADBError("find_media_provider_package", 1, "media provider package not found")
    for fn in filenames:
        path = f"{MEDIA_ROOT}/{lease_id}/{fn}"
        adb._adb_shell(
            load_config().adb.serial,
            [
                "am", "broadcast", "-n",
                f"{pkg}/com.android.providers.media.MediaReceiver",
                "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
                "-d", f"file://{path}",
            ],
            timeout_s=10,
        )
    return f"am broadcast -n {pkg}/MediaReceiver"


def _register_b1(lease_id: str, filenames: list[str], user_id: int = 0) -> str:
    """am broadcast MEDIA_SCANNER_SCAN_FILE (no explicit component)."""
    serial = load_config().adb.serial
    mdir = media_dir(lease_id, user_id=user_id)
    for fn in filenames:
        path = f"{mdir}/{fn}"
        argv = ["am", "broadcast"]
        if user_id:
            argv.extend(["--user", str(user_id)])
        argv.extend([
            "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
            "-d", f"file://{path}",
        ])
        adb._adb_shell(serial, argv, timeout_s=10)
    return "am broadcast MEDIA_SCANNER_SCAN_FILE"


# Registry of registration methods
_REGISTER_METHODS = {
    
    "b2": _register_b2,
    "b1": _register_b1,
}


def _check_registered(lease_id: str, filenames: list[str], timeout_s: int = REGISTER_CHECK_TIMEOUT_S, user_id: int = 0) -> bool:
    """Poll the media library until all filenames are found or timeout."""
    prefix = _rel_prefix(lease_id)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            found = adb.list_media_by_relative_path(prefix, user_id=user_id)
            if all(fn in found for fn in filenames):
                return True
        except (ADBError, subprocess.TimeoutExpired):
            pass
        time.sleep(1)
    return False


def push_files(
    lease_id: str,
    files: list[tuple[str, bytes]],
    register_methods: list[str] | None = None,
    conn: "object | None" = None,
    user_id: int = 0,
) -> tuple[list[str], str, list[str]]:
    """Push image files to the phone and register them in the media library."""
    cfg = load_config()
    if register_methods is None:
        register_methods = list(cfg.media.register_methods)

    # Try the last working method first (persisted in the DB).
    if conn is not None:
        last = db.get_setting(conn, "media_register_method")
        if last and last in register_methods:
            register_methods.remove(last)
            register_methods.insert(0, last)

    remote_dir = media_dir(lease_id, user_id=user_id)
    adb.mkdir(remote_dir)

    pushed: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, (filename, content) in enumerate(files):
            safe_name = Path(filename).name if filename else ""
            if not safe_name:
                ext = Path(filename).suffix.lower() if filename else ".jpg"
                safe_name = f"file_{i + 1}{ext}"
            local_path = Path(tmp) / safe_name
            local_path.write_bytes(content)
            adb.push_file(str(local_path), f"{remote_dir}/{safe_name}")
            pushed.append(safe_name)

    # Try registration methods in order
    attempt_log: list[str] = []
    for method_id in register_methods:
        method_fn = _REGISTER_METHODS.get(method_id)
        if not method_fn:
            attempt_log.append(f"{method_id}: unknown method")
            continue
        try:
            if method_fn == _register_b1:
                desc = method_fn(lease_id, pushed, user_id=user_id)
            else:
                desc = method_fn(lease_id, pushed)
        except (ADBError, subprocess.TimeoutExpired) as e:
            attempt_log.append(f"{method_id}: error: {e}")
            continue
        # Check if registration worked
        if _check_registered(lease_id, pushed, user_id=user_id):
            if conn is not None:
                db.set_setting(conn, "media_register_method", method_id)
            return pushed, method_id, attempt_log
        attempt_log.append(f"{method_id} ({desc}): not found after {REGISTER_CHECK_TIMEOUT_S}s")

    # No method worked
    raise ADBError(
        "media_registration", 1,
        "No registration method worked:\n" + "\n".join(attempt_log),
    )


def cleanup_media(lease_id: str) -> None:
    """Delete the media directory and remove its MediaStore entries.

    Uses content delete by relative_path LIKE + directory deletion.
    Degrades gracefully if the phone is offline.
    """
    rel = _rel_prefix(lease_id)
    try:
        adb.delete_media_by_relative_path(rel)
        adb.delete_dir(media_dir(lease_id))
        try:
            adb.delete_media_by_relative_path(rel, user_id=999)
            adb.delete_dir(media_dir(lease_id, user_id=999))
        except Exception:
            pass
    except (ADBError, subprocess.TimeoutExpired) as e:
        logger.warning("Media cleanup failed for %s: %s", lease_id, e)
