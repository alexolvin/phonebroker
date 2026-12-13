"""Tests for lease lifecycle with fake ADB."""

import sqlite3
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from phonebroker import db, lease
from phonebroker.exceptions import PhoneUnavailableError


@pytest.fixture
def conn():
    with tempfile.TemporaryDirectory() as td:
        connection = db.get_connection(Path(td) / "test.db")
        db.init_db(connection)
        yield connection
        connection.close()


@patch("phonebroker.lease.adb")
@patch("phonebroker.lease.reset_before_lease")
def test_unknown_priority_rejected(mock_reset_before, mock_adb, conn):
    """Unknown priority is rejected before the phone is touched."""
    mock_adb.get_phone_state.return_value = "device"
    with pytest.raises(ValueError, match="priority"):
        lease.request_lease(
            conn, project="p", platform="vinted", operation="test",
            priority="wrong", max_duration_s=60,
        )
    mock_reset_before.assert_not_called()
    mock_adb.get_phone_state.assert_not_called()


@patch("phonebroker.lease.adb")
@patch("phonebroker.lease.reset_before_lease")
@patch("phonebroker.lease.reset_after_lease")
@patch("phonebroker.lease.cleanup_media")
def test_revoke_heartbeat_timeout(mock_cleanup, mock_reset_after, mock_reset_before, mock_adb, conn):
    """Lease revoked after heartbeat timeout."""
    mock_adb.get_phone_state.return_value = "device"

    # Create and activate a lease
    lease_id = db.create_lease(
        conn, project="p1", platform="vinted", operation="test",
        priority="background", max_duration_s=60,
    )
    db.activate_lease(conn, lease_id)
    conn.commit()

    # Rewind heartbeat to be past timeout (default 60s)
    old_hb = (datetime.now(UTC) - timedelta(seconds=61)).isoformat()
    conn.execute("UPDATE leases SET last_heartbeat=? WHERE id=?", (old_hb, lease_id))
    conn.commit()

    # Check timeouts
    lease.check_timeouts(conn)

    row = db.get_lease(conn, lease_id)
    assert row["status"] == "revoked"
    mock_reset_after.assert_called_once()


@patch("phonebroker.lease.adb")
@patch("phonebroker.lease.reset_before_lease")
@patch("phonebroker.lease.reset_after_lease")
@patch("phonebroker.lease.cleanup_media")
def test_revoke_max_duration(mock_cleanup, mock_reset_after, mock_reset_before, mock_adb, conn):
    """Lease revoked after max_duration_s expires."""
    mock_adb.get_phone_state.return_value = "device"

    lease_id = db.create_lease(
        conn, project="p1", platform="vinted", operation="test",
        priority="background", max_duration_s=60,
    )
    db.activate_lease(conn, lease_id)
    conn.commit()

    # Rewind expires_at to the past
    old_exp = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    conn.execute("UPDATE leases SET expires_at=? WHERE id=?", (old_exp, lease_id))
    conn.commit()

    lease.check_timeouts(conn)

    row = db.get_lease(conn, lease_id)
    assert row["status"] == "revoked"


@patch("phonebroker.lease.adb")
def test_request_lease_phone_unavailable(mock_adb, conn):
    """Request rejected with PhoneUnavailableError if phone not device."""
    mock_adb.get_phone_state.return_value = "offline"
    with pytest.raises(PhoneUnavailableError):
        lease.request_lease(
            conn, project="p1", platform="vinted", operation="test",
            priority="background", max_duration_s=60,
        )


@patch("phonebroker.lease.adb")
@patch("phonebroker.lease.reset_before_lease")
@patch("phonebroker.lease.reset_after_lease")
@patch("phonebroker.lease.cleanup_media")
def test_complete_lease(mock_cleanup, mock_reset_after, mock_reset_before, mock_adb, conn):
    """Graceful completion ends lease and resets phone."""
    mock_adb.get_phone_state.return_value = "device"

    lease_id, status = lease.request_lease(
        conn, project="p1", platform="vinted", operation="test",
        priority="background", max_duration_s=60,
    )
    assert status == "active"

    lease.complete_lease(conn, lease_id, "p1")

    row = db.get_lease(conn, lease_id)
    assert row["status"] == "completed"
    mock_reset_after.assert_called_once()


@patch("phonebroker.lease.adb")
@patch("phonebroker.lease.reset_before_lease")
@patch("phonebroker.lease.reset_after_lease")
@patch("phonebroker.lease.cleanup_media")
def test_30_sequential_leases_no_rate_limit(
    mock_cleanup, mock_reset_after, mock_reset_before, mock_adb, conn
):
    """PB-NL: 30 sequential marketplace leases + 30 dev leases all succeed.

    Verifies the rate-limit removal: no min_interval, no daily cap.
    Also verifies exclusive access (2nd concurrent lease → waiting).
    """
    mock_adb.get_phone_state.return_value = "device"

    # 30 sequential leases on bazos_cz (marketplace platform)
    for i in range(30):
        lease_id, status = lease.request_lease(
            conn, project="p1", platform="bazos_cz", operation=f"test-{i}",
            priority="background", max_duration_s=60,
        )
        assert status == "active", f"lease {i} expected active, got {status}"
        lease.complete_lease(conn, lease_id, "p1")

    # 30 sequential dev leases
    for i in range(30):
        lease_id, status = lease.request_lease(
            conn, project="client_b", platform="device", operation=f"dev-{i}",
            priority="background", max_duration_s=60,
        )
        assert status == "active", f"dev lease {i} expected active, got {status}"
        lease.complete_lease(conn, lease_id, "client_b")

    # Exclusive access: 2nd concurrent lease must queue
    lease_id1, status1 = lease.request_lease(
        conn, project="p1", platform="bazos_cz", operation="conc-1",
        priority="background", max_duration_s=60,
    )
    assert status1 == "active"
    lease_id2, status2 = lease.request_lease(
        conn, project="p2", platform="bazos_cz", operation="conc-2",
        priority="background", max_duration_s=60,
    )
    assert status2 == "waiting", f"2nd concurrent lease expected waiting, got {status2}"
    # Clean up
    lease.complete_lease(conn, lease_id1, "p1")
    db.remove_from_queue(conn, lease_id2)
    conn.commit()
