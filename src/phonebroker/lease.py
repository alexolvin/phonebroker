"""Lease lifecycle: acquire, heartbeat check, revoke, complete."""

import sqlite3
import uuid
from datetime import UTC, datetime, timedelta

from phonebroker import adb, db, queue
from phonebroker.config import load_config
from phonebroker.exceptions import (
    LeaseNotActiveError,
    PhoneUnavailableError,
    PlatformUnavailableError,
)
from phonebroker.media import cleanup_media
from phonebroker.reset import reset_after_lease, reset_before_lease


def check_phone_available() -> None:
    """Raise 503 if phone is not in 'device' state."""
    state = adb.get_phone_state()
    if state != "device":
        raise PhoneUnavailableError(f"Phone state: {state}")


def _check_platform_available(conn: sqlite3.Connection, platform: str) -> None:
    """Raise PlatformUnavailableError if the platform's package is not installed.

    Dev pseudo-platform is skipped: install is the lease's goal, so the package
    may not be installed yet.
    """
    cfg = load_config()
    if cfg.is_dev_platform(platform):
        return
    pcfg = cfg.platforms.get(platform)
    if pcfg is None:
        return
    eff = db.get_effective_package(conn, platform=platform, manual_package=pcfg.package)
    if eff is None:
        # No binding at all — no package configured, allow (legacy behavior)
        return
    _, available = eff
    if not available:
        raise PlatformUnavailableError(
            f"Platform '{platform}': application not installed"
        )


def request_lease(
    conn: sqlite3.Connection,
    *,
    project: str,
    platform: str,
    operation: str,
    priority: str,
    max_duration_s: int,
) -> tuple[str, str]:
    """Request a lease. Returns (lease_id, status).

    Status is 'active' if acquired immediately, 'waiting' if queued.
    """
    # Validate
    cfg = load_config()
    if not cfg.is_dev_platform(platform) and platform not in cfg.platforms:
        raise ValueError(f"Unknown platform: {platform}")

    if priority not in ("interactive", "background"):
        raise ValueError("priority must be 'interactive' or 'background'")

    if max_duration_s < 1:
        raise ValueError("max_duration_s must be >= 1")
    if cfg.is_dev_platform(platform):
        cap = cfg.get_dev_max_lease_s(platform)
    else:
        cap = cfg.get_max_duration(platform, priority)
    if max_duration_s > cap:
        raise ValueError(f"{priority}: max_duration_s must be <= {cap}")

    # Check platform availability (package installed?)
    _check_platform_available(conn, platform)

    # Check phone
    check_phone_available()

    # Try to acquire immediately
    active = db.get_active_lease(conn)
    if active is None:
        # No active lease — acquire now
        lease_id = db.create_lease(
            conn,
            project=project,
            platform=platform,
            operation=operation,
            priority=priority,
            max_duration_s=max_duration_s,
        )
        db.activate_lease(conn, lease_id)
        db.log_action(
            conn,
            lease_id=lease_id,
            project=project,
            platform=platform,
            action="lease_start",
            result="ok",
        )
        # Perform phone reset
        reset_before_lease()
        conn.commit()
        return lease_id, "active"
    else:
        # Queue it
        queue_id = db.enqueue(
            conn,
            project=project,
            platform=platform,
            operation=operation,
            priority=priority,
            max_duration_s=max_duration_s,
        )
        conn.commit()
        return queue_id, "waiting"


def complete_lease(conn: sqlite3.Connection, lease_id: str, project: str) -> None:
    """Gracefully complete an active lease."""
    lease = db.get_lease(conn, lease_id)
    if lease is None:
        raise ValueError(f"Lease {lease_id} not found")
    if lease["status"] != "active":
        raise LeaseNotActiveError(f"Lease {lease_id} is {lease['status']}")
    if lease["project"] != project:
        raise PermissionError("Not your lease")

    db.end_lease(conn, lease_id, "completed")
    db.log_action(
        conn,
        lease_id=lease_id,
        project=project,
        platform=lease["platform"],
        action="lease_end",
        result="completed",
    )
    queue.update_starvation_counter(conn, lease["priority"])
    conn.commit()

    # Clean up pushed media (directory + media library entries)
    cleanup_media(lease_id)
    # Phone reset (after commit so the lease is no longer 'active' in DB)
    reset_after_lease(lease_id)


def revoke_lease(conn: sqlite3.Connection, lease_id: str, reason: str) -> None:
    """Revoke a lease (timeout, no heartbeat, maintenance)."""
    lease = db.get_lease(conn, lease_id)
    if lease is None or lease["status"] != "active":
        return

    db.end_lease(conn, lease_id, "revoked")
    db.log_action(
        conn,
        lease_id=lease_id,
        project=lease["project"],
        platform=lease["platform"],
        action="lease_revoke",
        result=reason,
    )
    queue.update_starvation_counter(conn, lease["priority"])
    conn.commit()

    # Clean up pushed media (directory + media library entries)
    cleanup_media(lease_id)
    reset_after_lease(lease_id)


def check_timeouts(conn: sqlite3.Connection) -> None:
    """Background task: check for expired leases and missed heartbeats."""
    now = datetime.now(UTC)
    active = db.get_active_lease(conn)
    if active is None:
        return

    # Check max duration
    if active["expires_at"]:
        expires = datetime.fromisoformat(active["expires_at"])
        if now > expires:
            revoke_lease(conn, active["id"], "max_duration_exceeded")
            return

    # Check heartbeat (skip if a long operation is in progress)
    if not active["op_running"] and active["last_heartbeat"]:
        last_hb = datetime.fromisoformat(active["last_heartbeat"])
        timeout_s = load_config().heartbeat_timeout_s
        if now - last_hb > timedelta(seconds=timeout_s):
            revoke_lease(conn, active["id"], "heartbeat_timeout")
