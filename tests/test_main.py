"""Tests for the background queue promotion (main._try_acquire_from_queue)."""

import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from phonebroker import db, main


@pytest.fixture
def conn():
    with tempfile.TemporaryDirectory() as td:
        connection = db.get_connection(Path(td) / "test.db")
        db.init_db(connection)
        yield connection
        connection.close()


@patch("phonebroker.reset.reset_before_lease")
@patch("phonebroker.adb.get_phone_state", return_value="device")
async def test_promotion_reuses_queue_entry_id(mock_state, mock_reset, conn):
    """A promoted lease reuses the queue entry's id (the client polls it)."""
    queue_id = db.enqueue(
        conn, project="p1", platform="vinted", operation="a",
        priority="background", max_duration_s=60,
    )
    conn.commit()

    await main._try_acquire_from_queue(conn)

    lease = db.get_lease(conn, queue_id)
    assert lease is not None
    assert lease["status"] == "active"
    assert lease["expires_at"] is not None
    qrow = conn.execute("SELECT * FROM queue WHERE id=?", (queue_id,)).fetchone()
    assert qrow["status"] == "active"
    mock_reset.assert_called_once()


@patch("phonebroker.reset.reset_before_lease")
@patch("phonebroker.adb.get_phone_state", return_value="device")
async def test_promotion_empty_queue_noop(mock_state, mock_reset, conn):
    await main._try_acquire_from_queue(conn)
    mock_reset.assert_not_called()
    assert db.get_active_lease(conn) is None


@patch("phonebroker.reset.reset_before_lease")
@patch("phonebroker.adb.get_phone_state", return_value="offline")
async def test_promotion_phone_offline_skips(mock_state, mock_reset, conn):
    queue_id = db.enqueue(
        conn, project="p1", platform="vinted", operation="a",
        priority="background", max_duration_s=60,
    )
    conn.commit()

    await main._try_acquire_from_queue(conn)

    mock_reset.assert_not_called()
    assert db.get_lease(conn, queue_id) is None
    qrow = conn.execute("SELECT * FROM queue WHERE id=?", (queue_id,)).fetchone()
    assert qrow["status"] == "waiting"
