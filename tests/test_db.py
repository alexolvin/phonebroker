"""Tests for SQLite database layer."""

import sqlite3
import tempfile
from pathlib import Path

import pytest

from phonebroker import db


@pytest.fixture
def conn():
    with tempfile.TemporaryDirectory() as td:
        connection = db.get_connection(Path(td) / "test.db")
        db.init_db(connection)
        yield connection
        connection.close()


def test_init_db_creates_tables(conn):
    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    assert "leases" in tables
    assert "queue" in tables
    assert "journal" in tables
    assert "counters" in tables


def test_unique_active_lease_index(conn):
    """Only one active lease allowed at a time."""
    db.create_lease(
        conn, project="p1", platform="vinted", operation="test",
        priority="background", max_duration_s=60,
    )
    conn.commit()

    lease_id = db.create_lease(
        conn, project="p2", platform="vinted", operation="test",
        priority="background", max_duration_s=60,
    )
    db.activate_lease(conn, lease_id)
    conn.commit()

    # Second activation should fail
    lease_id2 = db.create_lease(
        conn, project="p3", platform="vinted", operation="test",
        priority="background", max_duration_s=60,
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.activate_lease(conn, lease_id2)
        conn.commit()
    conn.rollback()


def test_create_lease_with_explicit_id(conn):
    """Queue promotion reuses the queue entry's id as the lease id."""
    lease_id = db.create_lease(
        conn, project="p1", platform="vinted", operation="test",
        priority="background", max_duration_s=60, lease_id="fixed-id",
    )
    assert lease_id == "fixed-id"
    db.activate_lease(conn, "fixed-id")
    conn.commit()
    row = db.get_lease(conn, "fixed-id")
    assert row is not None
    assert row["status"] == "active"
    assert row["expires_at"] is not None


def test_activate_lease_unknown_id_raises(conn):
    with pytest.raises(ValueError):
        db.activate_lease(conn, "no-such-lease")


def test_queue_fifo(conn):
    db.enqueue(conn, project="p1", platform="vinted", operation="a",
               priority="background", max_duration_s=60)
    db.enqueue(conn, project="p2", platform="vinted", operation="b",
               priority="background", max_duration_s=60)
    conn.commit()

    row = db.dequeue_next(conn)
    assert row is not None
    assert row["operation"] == "a"  # FIFO


def test_queue_priority(conn):
    db.enqueue(conn, project="p1", platform="vinted", operation="bg",
               priority="background", max_duration_s=60)
    db.enqueue(conn, project="p2", platform="vinted", operation="int",
               priority="interactive", max_duration_s=60)
    conn.commit()

    row = db.dequeue_next(conn)
    assert row["operation"] == "int"  # interactive first


def test_counters(conn):
    assert db.get_counter(conn, "consecutive_interactive") == 0
    db.set_counter(conn, "consecutive_interactive", 3)
    conn.commit()
    assert db.get_counter(conn, "consecutive_interactive") == 3


def test_journal(conn):
    db.log_action(conn, lease_id="l1", project="p", platform="vinted",
                  action="test", result="ok")
    conn.commit()
    entries = db.get_lease_journal(conn, "l1")
    assert len(entries) == 1
    assert entries[0]["action"] == "test"


def test_prune_orphaned_dev_packages(conn):
    """prune_orphaned_dev_packages removes rows for clients not in the valid set."""
    db.record_dev_package(
        conn, package="com.test.app", client="real_client", kind="app",
        target_package=None, apk_sha256=None, cert_sha256=None,
        version_code=None, lease_id="l1",
    )
    db.record_dev_package(
        conn, package="com.test.gone", client="removed_client", kind="app",
        target_package=None, apk_sha256=None, cert_sha256=None,
        version_code=None, lease_id="l1",
    )
    db.record_dev_package(
        conn, package="com.test.acceptance", client="acceptance_a", kind="test",
        target_package="com.test.app", apk_sha256=None, cert_sha256=None,
        version_code=None, lease_id="l1",
    )
    conn.commit()

    # valid: real_client only — removed_client and acceptance_a should be pruned
    removed = db.prune_orphaned_dev_packages(conn, {"real_client"})
    assert removed == 2

    remaining = [r["package"] for r in conn.execute("SELECT package FROM dev_packages ORDER BY package").fetchall()]
    assert remaining == ["com.test.app"]

    # Idempotent: second call removes nothing
    assert db.prune_orphaned_dev_packages(conn, {"real_client"}) == 0


def test_prune_orphaned_dev_packages_empty(conn):
    """prune_orphaned_dev_packages on empty table returns 0."""
    assert db.prune_orphaned_dev_packages(conn, {"any"}) == 0
