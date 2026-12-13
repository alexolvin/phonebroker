"""SQLite database layer for PhoneBroker.

WAL mode for concurrency. All writes use BEGIN IMMEDIATE to prevent
race conditions on the single active lease constraint.
"""

import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from phonebroker.config import get_data_dir

_SCHEMA = """
CREATE TABLE IF NOT EXISTS leases (
    id TEXT PRIMARY KEY,
    project TEXT NOT NULL,
    platform TEXT NOT NULL,
    operation TEXT NOT NULL,
    priority TEXT NOT NULL,
    max_duration_s INTEGER NOT NULL,
    acquired_at TEXT,
    last_heartbeat TEXT,
    expires_at TEXT,
    ended_at TEXT,
    status TEXT NOT NULL,
    last_package TEXT,
    op_running INTEGER NOT NULL DEFAULT 0
);

CREATE UNIQUE INDEX IF NOT EXISTS one_active_lease
    ON leases(status) WHERE status = 'active';

CREATE INDEX IF NOT EXISTS idx_leases_project ON leases(project, status);

CREATE TABLE IF NOT EXISTS queue (
    id TEXT PRIMARY KEY,
    project TEXT NOT NULL,
    platform TEXT NOT NULL,
    operation TEXT NOT NULL,
    priority TEXT NOT NULL,
    max_duration_s INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting'
);

CREATE TABLE IF NOT EXISTS journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lease_id TEXT,
    project TEXT NOT NULL,
    platform TEXT NOT NULL,
    action TEXT NOT NULL,
    duration_ms INTEGER,
    result TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_journal_lease ON journal(lease_id);
CREATE INDEX IF NOT EXISTS idx_journal_date ON journal(created_at);

CREATE TABLE IF NOT EXISTS counters (
    name TEXT PRIMARY KEY,
    value INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS platform_packages (
    platform TEXT PRIMARY KEY,
    package TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'auto',
    available INTEGER NOT NULL DEFAULT 1,
    version_name TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS unassigned_packages (
    package TEXT PRIMARY KEY,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS maintenance (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    active INTEGER NOT NULL DEFAULT 0,
    started_at TEXT,
    renew_deadline TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dev_packages (
    package TEXT PRIMARY KEY,
    client TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('app', 'test')),
    target_package TEXT,
    instrumentation TEXT,
    apk_sha256 TEXT,
    cert_sha256 TEXT,
    version_code INTEGER,
    installed_at TEXT NOT NULL,
    lease_id TEXT
);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    """Open a SQLite connection with WAL mode."""
    if db_path is None:
        db_path = get_data_dir() / "phonebroker.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.row_factory = sqlite3.Row
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """Create tables and indexes if they don't exist."""
    conn.executescript(_SCHEMA)
    _migrate(conn)
    conn.commit()


def _migrate(conn: sqlite3.Connection) -> None:
    """Apply additive column migrations to existing databases."""
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(platform_packages)")]
    if "version_name" not in cols:
        conn.execute("ALTER TABLE platform_packages ADD COLUMN version_name TEXT")
    lease_cols = [r["name"] for r in conn.execute("PRAGMA table_info(leases)")]
    if "op_running" not in lease_cols:
        conn.execute("ALTER TABLE leases ADD COLUMN op_running INTEGER NOT NULL DEFAULT 0")
    dev_pkg_cols = [r["name"] for r in conn.execute("PRAGMA table_info(dev_packages)")]
    if "instrumentation" not in dev_pkg_cols:
        conn.execute("ALTER TABLE dev_packages ADD COLUMN instrumentation TEXT")
    # lease_state table for dev-ops state restoration
    conn.execute(
        "CREATE TABLE IF NOT EXISTS lease_state ("
        "lease_id TEXT NOT NULL,"
        "key TEXT NOT NULL,"
        "value TEXT NOT NULL,"
        "PRIMARY KEY (lease_id, key)"
        ")"
    )
    # PB-NL: drop the old site_leases table (rate limits removed)
    conn.execute("DROP TABLE IF EXISTS site_leases")
    conn.execute("DROP INDEX IF EXISTS idx_site_platform")


# ─── Leases ───────────────────────────────────────────────────────────────


def create_lease(
    conn: sqlite3.Connection,
    *,
    project: str,
    platform: str,
    operation: str,
    priority: str,
    max_duration_s: int,
    lease_id: str | None = None,
) -> str:
    """Create a lease record. Caller must be inside BEGIN IMMEDIATE.

    If lease_id is given (queue promotion), the lease reuses the queue
    entry's id so the client can poll the same id through waiting → active.
    """
    if lease_id is None:
        lease_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO leases (id, project, platform, operation, priority, "
        "max_duration_s, status) VALUES (?, ?, ?, ?, ?, ?, 'waiting')",
        (lease_id, project, platform, operation, priority, max_duration_s),
    )
    return lease_id


def activate_lease(conn: sqlite3.Connection, lease_id: str) -> None:
    """Activate a lease.

    Raises ValueError if the lease does not exist, sqlite3.IntegrityError
    if another lease is active.
    """
    row = conn.execute(
        "SELECT max_duration_s FROM leases WHERE id=?", (lease_id,)
    ).fetchone()
    if row is None:
        raise ValueError(f"Lease {lease_id} not found")
    now = _now()
    expires = datetime.fromisoformat(now) + timedelta(seconds=row["max_duration_s"])
    conn.execute(
        "UPDATE leases SET status='active', acquired_at=?, last_heartbeat=?, "
        "expires_at=? WHERE id=?",
        (now, now, expires.isoformat(), lease_id),
    )


def get_active_lease(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM leases WHERE status='active'"
    ).fetchone()


def get_lease(conn: sqlite3.Connection, lease_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM leases WHERE id=?", (lease_id,)).fetchone()


def get_lease_by_project(conn: sqlite3.Connection, project: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM leases WHERE project=? AND status IN ('active','waiting') "
        "ORDER BY acquired_at DESC, created_at DESC LIMIT 1",
        (project,),
    ).fetchone()


def heartbeat_lease(conn: sqlite3.Connection, lease_id: str) -> None:
    conn.execute(
        "UPDATE leases SET last_heartbeat=? WHERE id=? AND status='active'",
        (_now(), lease_id),
    )


def set_op_running(conn: sqlite3.Connection, lease_id: str, running: bool) -> None:
    """Set or clear the op_running flag on a lease."""
    conn.execute(
        "UPDATE leases SET op_running=? WHERE id=? AND status='active'",
        (int(running), lease_id),
    )


def end_lease(conn: sqlite3.Connection, lease_id: str, status: str) -> None:
    conn.execute(
        "UPDATE leases SET status=?, ended_at=? WHERE id=?",
        (status, _now(), lease_id),
    )


def set_lease_package(conn: sqlite3.Connection, lease_id: str, package: str) -> None:
    conn.execute(
        "UPDATE leases SET last_package=? WHERE id=?", (package, lease_id)
    )


def get_project_leases(conn: sqlite3.Connection, project: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM leases WHERE project=? ORDER BY acquired_at DESC LIMIT 50",
        (project,),
    ).fetchall()


# ─── Queue ────────────────────────────────────────────────────────────────


def enqueue(
    conn: sqlite3.Connection,
    *,
    project: str,
    platform: str,
    operation: str,
    priority: str,
    max_duration_s: int,
) -> str:
    """Add a request to the queue. Returns the queue entry id."""
    entry_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO queue (id, project, platform, operation, priority, "
        "max_duration_s, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (entry_id, project, platform, operation, priority, max_duration_s, _now()),
    )
    return entry_id


def dequeue_next(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """Select the next queue entry respecting priority and FIFO.

    Must be called inside BEGIN IMMEDIATE.
    """
    row = conn.execute(
        "SELECT * FROM queue WHERE status='waiting' "
        "ORDER BY CASE priority WHEN 'interactive' THEN 0 ELSE 1 END, "
        "created_at ASC LIMIT 1"
    ).fetchone()
    return row


def mark_queued_active(conn: sqlite3.Connection, queue_id: str) -> None:
    conn.execute("UPDATE queue SET status='active' WHERE id=?", (queue_id,))


def remove_from_queue(conn: sqlite3.Connection, queue_id: str) -> None:
    conn.execute("DELETE FROM queue WHERE id=?", (queue_id,))


def get_queue_size(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT COUNT(*) as n FROM queue WHERE status='waiting'"
    ).fetchone()
    return row["n"] if row else 0


def has_background_in_queue(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM queue WHERE status='waiting' AND priority='background' LIMIT 1"
    ).fetchone()
    return row is not None


# ─── Counters (starvation protection) ────────────────────────────────────


def get_counter(conn: sqlite3.Connection, name: str) -> int:
    row = conn.execute(
        "SELECT value FROM counters WHERE name=?", (name,)
    ).fetchone()
    return row["value"] if row else 0


def set_counter(conn: sqlite3.Connection, name: str, value: int) -> None:
    conn.execute(
        "INSERT INTO counters (name, value) VALUES (?, ?) "
        "ON CONFLICT(name) DO UPDATE SET value=excluded.value",
        (name, value),
    )


# ─── Journal ─────────────────────────────────────────────────────────────


def log_action(
    conn: sqlite3.Connection,
    *,
    lease_id: str | None,
    project: str,
    platform: str,
    action: str,
    duration_ms: int | None = None,
    result: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO journal (lease_id, project, platform, action, duration_ms, "
        "result, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (lease_id, project, platform, action, duration_ms, result, _now()),
    )


def get_lease_journal(conn: sqlite3.Connection, lease_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM journal WHERE lease_id=? ORDER BY created_at", (lease_id,)
    ).fetchall()


def prune_journal(conn: sqlite3.Connection, older_than: str) -> int:
    """Delete journal entries older than the given ISO timestamp. Returns count."""
    cur = conn.execute("DELETE FROM journal WHERE created_at < ?", (older_than,))
    return cur.rowcount


# ─── Settings ─────────────────────────────────────────────────────────────


def get_setting(conn: sqlite3.Connection, name: str) -> str | None:
    """Return a setting value, or None if not set."""
    row = conn.execute("SELECT value FROM settings WHERE name=?", (name,)).fetchone()
    return row["value"] if row else None


def set_setting(conn: sqlite3.Connection, name: str, value: str) -> None:
    """Upsert a setting value."""
    conn.execute(
        "INSERT INTO settings (name, value) VALUES (?, ?) "
        "ON CONFLICT(name) DO UPDATE SET value=excluded.value",
        (name, value),
    )


# ─── Lease state (dev-ops state for restoration) ───────────────────────


def set_lease_state(conn: sqlite3.Connection, lease_id: str, key: str, value: str) -> None:
    """Save a state value for later restoration (once per lease)."""
    conn.execute(
        "INSERT OR IGNORE INTO lease_state (lease_id, key, value) VALUES (?, ?, ?)",
        (lease_id, key, value),
    )


def get_lease_state(conn: sqlite3.Connection, lease_id: str, key: str) -> str | None:
    """Get a saved state value. Returns None if not set."""
    row = conn.execute(
        "SELECT value FROM lease_state WHERE lease_id=? AND key=?", (lease_id, key)
    ).fetchone()
    return row["value"] if row else None


def clear_lease_state(conn: sqlite3.Connection, lease_id: str) -> None:
    """Remove all state entries for a lease (called on cleanup)."""
    conn.execute("DELETE FROM lease_state WHERE lease_id=?", (lease_id,))


# ─── Platform packages (auto/manual bindings + availability) ──────────────


def upsert_platform_package(
    conn: sqlite3.Connection,
    *,
    platform: str,
    package: str,
    source: str,
    available: bool,
    version_name: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO platform_packages "
        "(platform, package, source, available, version_name, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(platform) DO UPDATE SET "
        "package=excluded.package, source=excluded.source, "
        "available=excluded.available, version_name=excluded.version_name, "
        "updated_at=excluded.updated_at",
        (platform, package, source, int(available), version_name, _now()),
    )


def get_platform_package(conn: sqlite3.Connection, platform: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM platform_packages WHERE platform=?", (platform,)
    ).fetchone()


def get_all_platform_packages(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM platform_packages ORDER BY platform").fetchall()


def get_effective_package(
    conn: sqlite3.Connection, *, platform: str, manual_package: str
) -> tuple[str, bool] | None:
    """Return (package, available) for a platform, respecting priority.

    Manual binding (from /etc config) takes priority over auto (SQLite).
    Returns None if no binding exists.
    """
    if manual_package:
        row = get_platform_package(conn, platform)
        available = row["available"] if row else True
        return manual_package, bool(available)
    row = get_platform_package(conn, platform)
    if row:
        return row["package"], bool(row["available"])
    return None


def set_unassigned_packages(conn: sqlite3.Connection, packages: list[str]) -> None:
    """Replace the unassigned packages list."""
    now = _now()
    conn.execute("DELETE FROM unassigned_packages")
    for pkg in packages:
        existing = conn.execute(
            "SELECT first_seen FROM unassigned_packages WHERE package=?", (pkg,)
        ).fetchone()
        # Since we just deleted all, just insert
        conn.execute(
            "INSERT INTO unassigned_packages (package, first_seen, last_seen) VALUES (?, ?, ?)",
            (pkg, now, now),
        )


def get_unassigned_packages(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT package FROM unassigned_packages ORDER BY package"
    ).fetchall()
    return [r["package"] for r in rows]


# ─── Dev packages (PB-U: package ownership) ──────────────────────────────


def get_dev_package(conn: sqlite3.Connection, package: str) -> sqlite3.Row | None:
    """Get the dev_packages row for a package, or None."""
    return conn.execute(
        "SELECT * FROM dev_packages WHERE package=?", (package,)
    ).fetchone()


def record_dev_package(
    conn: sqlite3.Connection,
    *,
    package: str,
    client: str,
    kind: str,
    target_package: str | None,
    instrumentation: str | None = None,
    apk_sha256: str | None,
    cert_sha256: str | None,
    version_code: int | None,
    lease_id: str,
) -> None:
    """Insert or update a dev_packages record.

    ``instrumentation`` is the test APK's manifest ``<instrumentation>`` runner
    class (e.g. a custom ``MyAppTestRunner``); captured at install so the
    instrument op can invoke the right runner without re-deriving it from a
    device ``dumpsys`` that may not expose it.
    """
    conn.execute(
        "INSERT OR REPLACE INTO dev_packages "
        "(package, client, kind, target_package, instrumentation, apk_sha256, "
        "cert_sha256, version_code, installed_at, lease_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            package, client, kind, target_package, instrumentation, apk_sha256,
            cert_sha256, version_code, _now(), lease_id,
        ),
    )


def remove_dev_package(conn: sqlite3.Connection, package: str) -> None:
    """Remove a dev_packages record."""
    conn.execute("DELETE FROM dev_packages WHERE package=?", (package,))


def get_client_dev_packages(conn: sqlite3.Connection, client: str) -> list[str]:
    """All packages owned by a client."""
    rows = conn.execute(
        "SELECT package FROM dev_packages WHERE client=? ORDER BY package",
        (client,),
    ).fetchall()
    return [r["package"] for r in rows]


def get_dev_package_names(conn: sqlite3.Connection) -> set[str]:
    """Set of all package names in dev_packages (for sync exclusion)."""
    rows = conn.execute("SELECT package FROM dev_packages").fetchall()
    return {r["package"] for r in rows}


def prune_orphaned_dev_packages(conn: sqlite3.Connection, valid_clients: set[str]) -> int:
    """Remove dev_packages rows for clients not in ``valid_clients``.

    Called at broker startup (after ``init_token_map``) to clean up ownership
    records for clients whose token was removed from the env file. Packages on
    the device are NOT touched — only the ownership rows are deleted.
    Returns the number of rows removed.
    """
    rows = conn.execute("SELECT DISTINCT client FROM dev_packages").fetchall()
    removed = 0
    for row in rows:
        if row["client"] not in valid_clients:
            cur = conn.execute("DELETE FROM dev_packages WHERE client=?", (row["client"],))
            removed += cur.rowcount
    return removed
