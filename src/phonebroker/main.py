"""PhoneBroker FastAPI application entrypoint."""

import asyncio
import contextlib
import logging
import re
import sqlite3
import sys
import time
import traceback
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from loguru import logger as _loguru_logger

from phonebroker import adb, db, lease, maintenance
from phonebroker.api import diagnostics, dev, leases, maintenance as maint_api, ops
from phonebroker.api.auth import init_token_map, get_valid_projects
from phonebroker.config import load_config, get_data_dir
from phonebroker.health import get_health
from phonebroker.monitor import PhoneMonitor, send_telegram_notification

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger("phonebroker")

# androguard 4.x logs through loguru's default stderr sink at DEBUG level and
# floods the journal on every APK parse (~1000 lines per install). loguru has
# no other user inside the broker, so gating the sink at WARNING sets
# androguard's level without touching the stdlib logging above.
_loguru_logger.remove()
_loguru_logger.add(sys.stderr, level="WARNING")

app = FastAPI(title="PhoneBroker", version="0.1.0")

# Routers
app.include_router(leases.router)
app.include_router(ops.router)
app.include_router(dev.router)
app.include_router(maint_api.router)
app.include_router(diagnostics.router)

# Matches a lease id in the request path (/lease/<uuid>/...)
_LEASE_ID_RE = re.compile(r"/lease/([0-9a-fA-F-]{36})")


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Catch-all for unhandled (non-HTTP) exceptions.

    Returns an anonymous-but-traceable 500: ``{"detail":"internal_error",
    "error_id": "<uuid>"}`` and writes the full traceback — tagged with the same
    ``error_id`` — to the log (journalctl) and, when the request targets a
    lease, to that lease's journal (visible in ``/lease/{id}/history``).

    This is diagnosis, not masking: a 500 is still a defect; the handler only
    makes it identifiable. HTTPException keeps its own handler/status.
    """
    error_id = str(uuid.uuid4())
    tb = traceback.format_exc()
    logger.error(
        "Unhandled exception error_id=%s path=%s %s: %s",
        error_id, request.url.path, type(exc).__name__, exc,
    )
    logger.error("error_id=%s traceback:\n%s", error_id, tb)

    # Best-effort: record in the lease journal so it appears in /history.
    try:
        conn = getattr(request.app.state, "db", None)
        m = _LEASE_ID_RE.search(request.url.path)
        if conn is not None and m:
            lease_id = m.group(1)
            row = db.get_lease(conn, lease_id)
            project = row["project"] if row is not None else "unknown"
            platform = row["platform"] if row is not None else "unknown"
            db.log_action(
                conn, lease_id=lease_id, project=project, platform=platform,
                action="internal_error",
                result=f"error_id={error_id} {type(exc).__name__}: {exc}",
            )
            conn.commit()
    except Exception:  # never let journaling mask the original error
        logger.debug("Failed to record internal_error in lease journal", exc_info=True)

    return JSONResponse(
        status_code=500,
        content={"detail": "internal_error", "error_id": error_id},
    )


@app.on_event("startup")
async def startup():
    """Initialize DB, token map, and background tasks.

    Package sync (versionName via adb) runs in the background — startup
    does NOT wait for adb. Until sync completes, version_name is null.
    """
    init_token_map()
    conn = db.get_connection(get_data_dir() / "phonebroker.db")
    db.init_db(conn)
    # Prune dev_packages for clients whose token is no longer in the env
    # (client removed from configuration — ownership records are orphaned).
    pruned = db.prune_orphaned_dev_packages(conn, get_valid_projects())
    if pruned:
        logger.info("Startup: pruned %d orphaned dev_packages row(s) for removed clients", pruned)
    # Reset op_running flag (stale from a crash or unclean shutdown)
    conn.execute("UPDATE leases SET op_running=0 WHERE status='active'")
    conn.commit()
    app.state.db = conn
    maintenance.on_startup(conn)
    # Background: package sync (versionName via adb, 10 s timeout per package).
    app.state.sync_task = asyncio.create_task(_startup_sync(conn))
    app.state.bg_task = asyncio.create_task(_background_loop())
    logger.info("PhoneBroker started")


async def _startup_sync(conn: sqlite3.Connection):
    """Background task: sync packages on startup (does not block startup)."""
    from phonebroker.packages import sync_packages

    def _sync() -> None:
        # Fresh connection: the app connection is bound to the event-loop
        # thread and cannot be used from this worker thread.
        sync_conn = db.get_connection(get_data_dir() / "phonebroker.db")
        try:
            sync_packages(sync_conn)
        finally:
            sync_conn.close()

    try:
        await asyncio.to_thread(_sync)
    except Exception:
        logger.exception("Startup package sync failed")


@app.on_event("shutdown")
async def shutdown():
    for attr in ("sync_task", "bg_task"):
        task = getattr(app.state, attr, None)
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    if hasattr(app.state, "db"):
        app.state.db.close()


@app.get("/health")
async def health(request: Request):
    return get_health(request.app.state.db)


async def _background_loop():
    """Periodic task: check timeouts, process queue, check maintenance timeout, monitor phone health."""
    cfg = load_config()
    interval = cfg.check_interval_s
    monitor = PhoneMonitor(offline_threshold_s=60.0)
    while True:
        await asyncio.sleep(interval)
        conn = app.state.db
        try:
            # Check lease timeouts
            lease.check_timeouts(conn)

            # Check maintenance timeout
            maintenance.check_timeout(conn)

            # Try to acquire next from queue
            if not maintenance.is_active(conn):
                active = db.get_active_lease(conn)
                if active is None:
                    await _try_acquire_from_queue(conn)

            # Check phone connection state and USB mode transitions
            try:
                phone_state = adb.get_phone_state()
                usb_mode = adb.get_usb_mode() if phone_state == "device" else None
                alert_msg = monitor.update(phone_state, usb_mode, time.monotonic())
                if alert_msg:
                    await send_telegram_notification(alert_msg)
            except Exception:
                logger.exception("Phone health monitor check error")
        except Exception:
            logger.exception("Background loop error")


async def _try_acquire_from_queue(conn: sqlite3.Connection):
    """Try to acquire the next lease from the queue."""
    from phonebroker import queue
    from phonebroker.reset import reset_before_lease

    # Must be in a transaction
    conn.execute("BEGIN IMMEDIATE")
    try:
        queue_id = queue.try_acquire_next(conn)
        if queue_id is None:
            conn.rollback()
            return

        row = conn.execute("SELECT * FROM queue WHERE id=?", (queue_id,)).fetchone()
        if row is None:
            conn.rollback()
            return

        # Check phone
        from phonebroker import adb
        state = adb.get_phone_state()
        if state != "device":
            logger.info("Queue skip: phone state %r (waiting for device)", state)
            conn.rollback()
            return

        # Create and activate the lease with the queue entry's id, so the
        # client can poll the same id through waiting → active.
        lease_id = db.create_lease(
            conn,
            lease_id=queue_id,
            project=row["project"],
            platform=row["platform"],
            operation=row["operation"],
            priority=row["priority"],
            max_duration_s=row["max_duration_s"],
        )
        db.activate_lease(conn, lease_id)
        db.mark_queued_active(conn, queue_id)
        db.log_action(
            conn,
            lease_id=lease_id,
            project=row["project"],
            platform=row["platform"],
            action="lease_start",
            result="ok",
        )
        conn.commit()

        # Phone reset (outside transaction)
        reset_before_lease()
        logger.info("Acquired lease %s for %s (%s)", lease_id, row["project"], row["platform"])

    except Exception:
        conn.rollback()
        raise


def entrypoint() -> None:
    import uvicorn

    cfg = load_config()
    uvicorn.run("phonebroker.main:app", host="127.0.0.1", port=cfg.port, workers=1)


if __name__ == "__main__":
    entrypoint()
