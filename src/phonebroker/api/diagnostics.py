"""Diagnostics endpoints (owner/diag)."""

import re

from fastapi import APIRouter, HTTPException, Request

from phonebroker import adb
from phonebroker.api.auth import require_diag_or_owner, require_owner
from phonebroker.config import load_config
from phonebroker.media import MEDIA_ROOT

router = APIRouter()


@router.get("/diagnostics/media")
async def diag_media(request: Request, path: str | None = None):
    """List MediaStore image entries under a directory (owner-only).

    The path must be /sdcard/DCIM/Camera/phonebroker or a subdirectory of it.
    Uses content query by relative_path (not _data).
    Used by acceptance tests to verify media library state.
    """
    require_owner(request)
    target = path or MEDIA_ROOT
    if target != MEDIA_ROOT and not target.startswith(MEDIA_ROOT + "/"):
        raise HTTPException(
            status_code=400,
            detail="Path must be under /sdcard/DCIM/Camera/phonebroker/",
        )
    # Convert file path to relative path prefix
    # /sdcard/DCIM/Camera/phonebroker/<lease_id>/ → Pictures/phonebroker/<lease_id>/
    rel = target.removeprefix("/sdcard/").rstrip("/")
    try:
        names = adb.list_media_by_relative_path(rel)
    except adb.ADBError as e:
        raise HTTPException(status_code=500, detail=str(e))
    return {"path": target, "entries": [{"_display_name": n} for n in names]}


@router.get("/diagnostics/device")
async def diag_device(request: Request, cmd: str, pkg: str | None = None):
    """Raw dumpsys output for diagnostics (diag or owner token).

    No lease required; the phone is not driven (read-only dumpsys).
      cmd=activity → dumpsys activity activities
      cmd=window   → dumpsys window
      cmd=package  → dumpsys package <pkg>
    """
    require_diag_or_owner(request)
    if cmd == "activity":
        command = "dumpsys activity activities"
    elif cmd == "window":
        command = "dumpsys window"
    elif cmd == "package":
        if not pkg or not re.fullmatch(r"[\w.]+", pkg):
            raise HTTPException(status_code=400, detail="pkg (package name) is required for cmd=package")
        command = f"dumpsys package {pkg}"
    else:
        raise HTTPException(status_code=400, detail="cmd must be activity, window or package")
    cfg = load_config()
    try:
        output = adb._adb_shell(cfg.adb.serial, command, timeout=30)
    except adb.ADBError as e:
        raise HTTPException(status_code=500, detail=str(e))
    return {"cmd": cmd, "output": output}
