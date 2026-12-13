"""Operation endpoints — execute within an active lease.

All blocking adb calls are wrapped in `run_in_threadpool` so the event loop
stays responsive during long operations. SQLite access stays in the event loop.
The `_run_adb_op` helper is the single mechanism for all operations: it marks
the lease as `op_running`, updates the heartbeat, runs the adb call in a
threadpool, updates the heartbeat again, and clears `op_running`.
"""

import base64
import sqlite3
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from phonebroker import adb, db, media
from phonebroker.api.auth import require_project
from phonebroker import maintenance
from phonebroker.config import load_config

router = APIRouter()


class TapBody(BaseModel):
    x: int
    y: int


class TapSelectorBody(BaseModel):
    selector: str


class SwipeBody(BaseModel):
    x1: int
    y1: int
    x2: int
    y2: int
    duration_ms: int = 300


class TextBody(BaseModel):
    text: str


class KeyEventBody(BaseModel):
    keycode: int


class WaitForBody(BaseModel):
    selector: str
    timeout_s: int = 30


async def _run_adb_op(
    db_conn: sqlite3.Connection,
    lease_id: str,
    op: Callable[..., Any],
    *args: Any,
    **kwargs: Any,
) -> Any:
    """Run an adb operation in a threadpool with op_running bookkeeping.

    One mechanism for all operations:
    1. Marks the lease as op_running (heartbeat-timeout check skips it).
    2. Updates the heartbeat.
    3. Runs the adb call in a threadpool (event loop stays responsive).
    4. Updates the heartbeat again.
    5. Clears op_running.
    """
    db.set_op_running(db_conn, lease_id, True)
    db.heartbeat_lease(db_conn, lease_id)
    db_conn.commit()
    try:
        result = await run_in_threadpool(op, *args, **kwargs)
        return result
    finally:
        db.set_op_running(db_conn, lease_id, False)
        db.heartbeat_lease(db_conn, lease_id)
        db_conn.commit()


def _require_active_lease(request: Request, lease_id: str, project: str):
    """Validate lease is active and belongs to project."""
    if maintenance.is_active(request.app.state.db):
        raise HTTPException(status_code=423, detail="maintenance")
    conn = request.app.state.db
    row = db.get_lease(conn, lease_id)
    if row is None or row["project"] != project:
        raise HTTPException(status_code=404, detail="Lease not found")
    if row["status"] != "active":
        raise HTTPException(status_code=409, detail=f"Lease is {row['status']}")
    return row


def _require_package_ownership(conn: sqlite3.Connection, lease_row: Any, package: str) -> None:
    """Check that the package is owned by the lease's client. Raises 403.

    Ownership is per *client* (stored in ``dev_packages`` keyed by package),
    not per lease: a package this client installed in an earlier lease is still
    owned — and thus still manageable — here until it is uninstalled.
    """
    row = db.get_dev_package(conn, package)
    if row is None:
        raise HTTPException(
            status_code=403,
            detail=f"Package '{package}' is not owned by this client (not installed via broker)",
        )
    if row["client"] != lease_row["project"]:
        raise HTTPException(
            status_code=403,
            detail=f"Package '{package}' is owned by client '{row['client']}', not '{lease_row['project']}'",
        )


class LaunchBody(BaseModel):
    package: str | None = None


@router.post("/lease/{lease_id}/ops/launch")
async def op_launch(lease_id: str, request: Request):
    """Launch the app for this lease.

    The single launch endpoint for both lease kinds (Rule 1: one mechanism):
    - marketplace lease: launches the platform's package (no body needed, as before);
    - dev lease: launches the ``package`` given in the JSON body, which must be
      owned by the client. Ownership is per client, so a package installed in a
      previous lease by the same client can be launched from any of the client's
      dev leases until it is uninstalled.
    """
    project = require_project(request)
    lease_row = _require_active_lease(request, lease_id, project)

    conn = request.app.state.db
    cfg = load_config()
    platform = lease_row["platform"]

    # Optional JSON body {"package"} — required for a dev lease; ignored for a
    # marketplace lease (which launches the platform package, unchanged).
    body = await request.body()
    package = None
    if body:
        try:
            package = LaunchBody.model_validate_json(body).package
        except Exception:
            raise HTTPException(
                status_code=422,
                detail="Invalid launch body; expected a JSON object with 'package'",
            )

    if cfg.is_dev_platform(platform):
        if not package:
            raise HTTPException(
                status_code=422,
                detail="Dev lease launch requires a 'package' parameter",
            )
        _require_package_ownership(conn, lease_row, package)
        try:
            activity = await _run_adb_op(conn, lease_id, adb.launch_package, package, user_id=0)
        except adb.ADBError as e:
            raise HTTPException(status_code=500, detail=str(e))
        # Track the launched package for reset (SQLite stays in event loop)
        db.set_lease_package(conn, lease_id, package)
        conn.commit()
        return {"launched": package, "activity": activity}

    platform_cfg = cfg.platforms.get(platform)
    if platform_cfg is None:
        raise HTTPException(
            status_code=500,
            detail=f"Unknown platform '{platform}'",
        )

    eff = db.get_effective_package(conn, platform=platform, manual_package=platform_cfg.package)
    if eff is None:
        raise HTTPException(
            status_code=500,
            detail=f"No package configured for platform '{platform}'",
        )
    mkt_package, available = eff
    if not available:
        raise HTTPException(
            status_code=409,
            detail=f"Platform '{platform}': application not installed",
        )

    user_id = getattr(platform_cfg, "user_id", 0)
    try:
        activity = await _run_adb_op(conn, lease_id, adb.launch_package, mkt_package, user_id=user_id)
    except adb.ADBError as e:
        raise HTTPException(status_code=500, detail=str(e))

    # Track the launched package for reset (SQLite stays in event loop)
    db.set_lease_package(conn, lease_id, mkt_package)
    conn.commit()

    return {"launched": mkt_package, "activity": activity}


@router.post("/lease/{lease_id}/ops/tap")
async def op_tap(lease_id: str, body: TapBody, request: Request):
    project = require_project(request)
    _require_active_lease(request, lease_id, project)
    conn = request.app.state.db
    await _run_adb_op(conn, lease_id, adb.tap, body.x, body.y)
    return {"ok": True}


@router.post("/lease/{lease_id}/ops/tap_selector")
async def op_tap_selector(lease_id: str, body: TapSelectorBody, request: Request):
    project = require_project(request)
    _require_active_lease(request, lease_id, project)
    conn = request.app.state.db

    # find_element does a ui_dump (adb) + XML parse (CPU) — run in threadpool
    pos = await _run_adb_op(conn, lease_id, adb.find_element, body.selector)
    if pos is None:
        raise HTTPException(status_code=404, detail="Element not found")
    await _run_adb_op(conn, lease_id, adb.tap, pos[0], pos[1])
    return {"ok": True, "tapped": list(pos)}


@router.post("/lease/{lease_id}/ops/swipe")
async def op_swipe(lease_id: str, body: SwipeBody, request: Request):
    project = require_project(request)
    _require_active_lease(request, lease_id, project)
    conn = request.app.state.db
    await _run_adb_op(
        conn, lease_id, adb.swipe,
        body.x1, body.y1, body.x2, body.y2, body.duration_ms,
    )
    return {"ok": True}


@router.post("/lease/{lease_id}/ops/text")
async def op_text(lease_id: str, body: TextBody, request: Request):
    project = require_project(request)
    _require_active_lease(request, lease_id, project)
    conn = request.app.state.db
    await _run_adb_op(conn, lease_id, adb.type_text, body.text)
    return {"ok": True}


@router.post("/lease/{lease_id}/ops/clear_text")
async def op_clear_text(lease_id: str, request: Request):
    """Clear the focused text field (ADBKeyBoard ADB_CLEAR_TEXT)."""
    project = require_project(request)
    _require_active_lease(request, lease_id, project)
    conn = request.app.state.db
    await _run_adb_op(conn, lease_id, adb.clear_text)
    return {"ok": True}


@router.post("/lease/{lease_id}/ops/keyevent")
async def op_keyevent(lease_id: str, body: KeyEventBody, request: Request):
    project = require_project(request)
    _require_active_lease(request, lease_id, project)
    conn = request.app.state.db
    await _run_adb_op(conn, lease_id, adb.keyevent, body.keycode)
    return {"ok": True}


@router.post("/lease/{lease_id}/ops/screenshot")
async def op_screenshot(lease_id: str, request: Request):
    project = require_project(request)
    _require_active_lease(request, lease_id, project)
    conn = request.app.state.db

    png_data = await _run_adb_op(conn, lease_id, adb.screenshot)

    # Save to data dir (SQLite/filesystem in event loop)
    cfg = load_config()
    shot_dir = Path(cfg.data_dir) / "screenshots"
    shot_dir.mkdir(parents=True, exist_ok=True)
    shot_path = shot_dir / f"{lease_id}.png"
    shot_path.write_bytes(png_data)

    b64 = base64.b64encode(png_data).decode("ascii")
    return {"image": b64, "path": str(shot_path)}


@router.post("/lease/{lease_id}/ops/ui_dump")
async def op_ui_dump(lease_id: str, request: Request):
    project = require_project(request)
    _require_active_lease(request, lease_id, project)
    conn = request.app.state.db
    xml = await _run_adb_op(conn, lease_id, adb.ui_dump)
    return {"xml": xml}


@router.post("/lease/{lease_id}/ops/wait_for")
async def op_wait_for(lease_id: str, body: WaitForBody, request: Request):
    project = require_project(request)
    _require_active_lease(request, lease_id, project)
    conn = request.app.state.db
    found = await _run_adb_op(conn, lease_id, adb.wait_for, body.selector, body.timeout_s)
    if not found:
        raise HTTPException(status_code=408, detail="Timeout waiting for element")
    return {"ok": True}


@router.post("/lease/{lease_id}/ops/push_media")
async def op_push_media(lease_id: str, request: Request):
    """Upload images into the lease media directory and register them in the
    media library. Multipart field name: 'files'. No path is accepted — files
    are always placed in /sdcard/Pictures/phonebroker/<lease_id>/."""
    project = require_project(request)
    lease_row = _require_active_lease(request, lease_id, project)
    conn = request.app.state.db

    form = await request.form()
    uploads = form.getlist("files")
    if not uploads:
        raise HTTPException(status_code=400, detail="No files provided (field 'files')")
    if len(uploads) > media.MAX_FILES:
        raise HTTPException(status_code=400, detail=f"Too many files (max {media.MAX_FILES})")

    media_files: list[tuple[str, bytes]] = []
    for upload in uploads:
        filename = getattr(upload, "filename", None) or ""
        ext = Path(filename).suffix.lower()
        if ext not in media.ALLOWED_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid file type {ext or '(none)'}; allowed: jpg, png, webp",
            )
        content = await upload.read()
        if len(content) > media.MAX_FILE_SIZE:
            raise HTTPException(status_code=400, detail="File too large (max 15 MB)")
        media_files.append((filename, content))

    user_id = 0
    if lease_row and lease_row["platform"]:
        cfg = load_config()
        pcfg = cfg.platforms.get(lease_row["platform"])
        if pcfg:
            user_id = getattr(pcfg, "user_id", 0)

    try:
        # Read the last working registration method in the event loop thread
        # before entering the threadpool (SQLite is not thread-safe).
        cfg_media = load_config().media
        methods = list(cfg_media.register_methods)
        last = db.get_setting(conn, "media_register_method")
        if last and last in methods:
            methods.remove(last)
            methods.insert(0, last)

        result = await _run_adb_op(
            conn, lease_id,
            media.push_files, lease_id, media_files,
            register_methods=methods, user_id=user_id,
        )
        pushed, method, attempts = result
    except adb.ADBError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        import logging
        logging.getLogger("phonebroker.ops").exception("push_media failed")
        raise HTTPException(status_code=500, detail=f"push_media: {type(e).__name__}: {e}")

    # Record the working method in the journal (SQLite in event loop)
    db.log_action(
        conn,
        lease_id=lease_id,
        project=project,
        platform=lease_row["platform"],
        action="push_media",
        result=f"method={method}",
    )
    conn.commit()

    return {"pushed": pushed, "method": method, "directory": media.media_dir(lease_id)}
