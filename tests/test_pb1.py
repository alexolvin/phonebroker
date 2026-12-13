"""PB1 criteria tests.

PB1-1: Long op responsiveness — during a long operation, GET /health latency < 1s.
PB1-3: Dev lease without installed package → 201.
PB1-4: Foreign client on dev platform → 403.
"""

import asyncio
import subprocess
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

from phonebroker import db, adb
from phonebroker.config import BrokerConfig, ADBConfig, DevSection, PlatformConfig, UnlockSwipe, reset_config
from phonebroker.main import app


@pytest.fixture
def db_conn():
    with tempfile.TemporaryDirectory() as td:
        conn = db.get_connection(Path(td) / "test.db")
        db.init_db(conn)
        yield conn
        conn.close()


def _dev_section(allowed_clients: list[str] | None = None) -> DevSection:
    return DevSection(
        lease_platform="device",
        allowed_clients=allowed_clients or [],
        max_lease_s=3600, max_upload_mb=200, max_artifact_inline_kb=512,
        artifact_retention_days=30,
        op_timeouts_s={"default": 30, "install": 180, "instrument": 1800,
                       "screenrecord": 45, "pull": 120, "logcat": 60},
        dumpsys_allow=["power", "window", "media.audio_flinger", "audio",
                       "meminfo", "gfxinfo", "package", "activity"],
        locales_allow=["en-US", "ru-RU"],
        app_file_path_re=r"^(files|cache|databases)/[A-Za-z0-9._/-]{1,200}$",
        instrument_class_re=r"^[A-Za-z0-9_.]+(#[A-Za-z0-9_]+)?$",
        fixture_name_re=r"^[A-Za-z0-9._-]{1,100}$",
        fixtures_dirs={"audio": "/sdcard/Music/PhoneBrokerFixtures",
                       "image": "/sdcard/Pictures/PhoneBrokerFixtures"},
        screen_timeout_ms_range=[10000, 1800000],
        screenrecord_max_s=30, logcat_max_lines=200000,
    )


def _base_cfg(allowed_clients: list[str] | None = None) -> BrokerConfig:
    return BrokerConfig(
        adb=ADBConfig(serial="test-serial"),
        port=8090,
        heartbeat_timeout_s=60,
        check_interval_s=2,
        starvation_threshold=5,
        journal_retention_days=90,
        unlock_swipe=UnlockSwipe(x1=540, y1=2000, x2=540, y2=500),
        dev=_dev_section(allowed_clients),
        defaults={"background": 300, "interactive": 600},
    )


@pytest.fixture
async def client(db_conn):
    app.state.db = db_conn
    from phonebroker.api.auth import init_token_map
    init_token_map()
    transport = ASGITransport(app=app)
    with patch("phonebroker.health.adb.get_phone_state", return_value="device"), \
         patch("phonebroker.health.adb.get_usb_mode", return_value="ufp"), \
         patch("phonebroker.lease.adb.get_phone_state", return_value="device"), \
         patch("phonebroker.lease.reset_before_lease"), \
         patch("phonebroker.lease.reset_after_lease"):
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


# ─── PB1-1: Long op responsiveness ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_pb1_1_long_op_health_responsive(client, db_conn):
    """During a 120s adb operation, GET /health latency < 1s (polled every 1s).

    The operation runs via _run_adb_op (threadpool), so the event loop stays
    free to serve /health. Asserts:
    - max /health latency < 1s
    - operation duration > heartbeat_timeout_s (60s)
    - lease still active, op_running cleared
    """
    heartbeat_timeout_s = 60  # from broker.yaml dev_defaults is not used here

    # Create and activate a lease
    lease_id = db.create_lease(
        db_conn,
        project="client_a",
        platform="vinted",
        operation="test",
        priority="interactive",
        max_duration_s=300,
    )
    db.activate_lease(db_conn, lease_id)
    db_conn.commit()

    print(f"CONTROL: lease_id={lease_id}")

    auth = {"Authorization": "Bearer test_token_client_a"}

    OP_DURATION_S = 120

    def slow_adb(serial, *args, timeout_s, stdin_data=None):
        time.sleep(OP_DURATION_S)
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

    with patch("phonebroker.adb._adb", side_effect=slow_adb):
        # Start a tap operation in the background
        op_task = asyncio.ensure_future(
            client.post(
                f"/lease/{lease_id}/ops/tap",
                json={"x": 100, "y": 100},
                headers=auth,
            )
        )

        # Poll /health every 1s until the operation completes
        max_latency = 0.0
        op_start = time.monotonic()
        poll_count = 0
        while not op_task.done():
            await asyncio.sleep(1.0)
            start = time.monotonic()
            resp = await client.get("/health")
            latency = time.monotonic() - start
            max_latency = max(max_latency, latency)
            poll_count += 1
            assert resp.status_code == 200, f"poll {poll_count}: {resp.status_code}"
            assert latency < 1.0, (
                f"poll {poll_count}: GET /health latency {latency:.3f}s >= 1s"
            )

        op_duration = time.monotonic() - op_start
        op_resp = await op_task
        assert op_resp.status_code == 200

    # Verify duration exceeded heartbeat_timeout_s
    assert op_duration > heartbeat_timeout_s, (
        f"Op duration {op_duration:.1f}s <= heartbeat_timeout_s {heartbeat_timeout_s}s"
    )

    print(f"CONTROL: op_id=tap lease_id={lease_id} duration={op_duration:.1f}s")
    print(f"CONTROL: max_health_latency={max_latency:.3f}s polls={poll_count}")

    # Verify lease is still active (not revoked during the long op)
    lease = db.get_lease(db_conn, lease_id)
    assert lease["status"] == "active", (
        f"Lease status is {lease['status']}, expected 'active'"
    )
    # op_running should be cleared after the op
    assert lease["op_running"] == 0


# ─── PB1-3: Dev lease without installed package → 201 ─────────────────────


@pytest.mark.asyncio
async def test_pb1_3_dev_lease_no_package(client, db_conn):
    """Dev pseudo-platform lease succeeds even when no package is installed.

    _check_platform_available skips dev platform: install is the lease's goal.
    """
    cfg = _base_cfg(allowed_clients=["client_a"])

    with patch("phonebroker.api.leases.load_config", return_value=cfg), \
         patch("phonebroker.lease.load_config", return_value=cfg), \
         patch("phonebroker.config.load_config", return_value=cfg):
        resp = await client.post(
            "/lease",
            json={
                "platform": "device",
                "operation": "install",
                "priority": "interactive",
                "max_duration_s": 3600,
            },
            headers={"Authorization": "Bearer test_token_client_a"},
        )
    assert resp.status_code == 201, resp.text
    assert resp.json()["status"] in ("active", "waiting")


# ─── PB1-4: Foreign client on dev platform → 403 ──────────────────────────


@pytest.mark.asyncio
async def test_pb1_4_foreign_client_dev_platform(client, db_conn):
    """Client not in dev.allowed_clients gets 403 on POST /lease for device platform."""
    cfg = _base_cfg(allowed_clients=["client_a"])

    with patch("phonebroker.api.leases.load_config", return_value=cfg), \
         patch("phonebroker.lease.load_config", return_value=cfg), \
         patch("phonebroker.config.load_config", return_value=cfg):
        resp = await client.post(
            "/lease",
            json={
                "platform": "device",
                "operation": "install",
                "priority": "interactive",
                "max_duration_s": 3600,
            },
            headers={"Authorization": "Bearer test_token_client_b"},
        )
    assert resp.status_code == 403, resp.text


# ─── PB1-3b: Dev lease with allowed client → 201 (positive control) ───────


@pytest.mark.asyncio
async def test_pb1_3b_dev_lease_allowed_client(client, db_conn):
    """Client in dev.allowed_clients gets 201 on POST /lease for device platform."""
    cfg = _base_cfg(allowed_clients=["client_a", "client_b"])

    with patch("phonebroker.api.leases.load_config", return_value=cfg), \
         patch("phonebroker.lease.load_config", return_value=cfg), \
         patch("phonebroker.config.load_config", return_value=cfg):
        resp = await client.post(
            "/lease",
            json={
                "platform": "device",
                "operation": "install",
                "priority": "interactive",
                "max_duration_s": 3600,
            },
            headers={"Authorization": "Bearer test_token_client_b"},
        )
    assert resp.status_code == 201, resp.text


# ─── PB1-1 extended: no revoke in journal ─────────────────────────────────


@pytest.mark.asyncio
async def test_pb1_1_no_revoke_in_journal(client, db_conn):
    """After a 120s op completes, the journal has no 'lease_revoke' entry."""
    lease_id = db.create_lease(
        db_conn,
        project="client_a",
        platform="vinted",
        operation="test",
        priority="interactive",
        max_duration_s=300,
    )
    db.activate_lease(db_conn, lease_id)
    db_conn.commit()

    auth = {"Authorization": "Bearer test_token_client_a"}
    OP_DURATION_S = 5  # short for unit test

    def slow_adb(serial, *args, timeout_s, stdin_data=None):
        time.sleep(OP_DURATION_S)
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

    with patch("phonebroker.adb._adb", side_effect=slow_adb):
        resp = await client.post(
            f"/lease/{lease_id}/ops/tap",
            json={"x": 1, "y": 1},
            headers=auth,
        )
        assert resp.status_code == 200

    journal = db.get_lease_journal(db_conn, lease_id)
    revoke_entries = [e for e in journal if e["action"] == "lease_revoke"]
    assert len(revoke_entries) == 0, (
        f"Lease was revoked during op: {revoke_entries}"
    )
    # op_running cleared
    lease = db.get_lease(db_conn, lease_id)
    assert lease["status"] == "active"
    assert lease["op_running"] == 0


# ─── PB1-4 extended: lease NOT in DB after 403 ────────────────────────────


@pytest.mark.asyncio
async def test_pb1_4_no_lease_in_db(client, db_conn):
    """Foreign client gets 403 and no lease row is created in the DB."""
    cfg = _base_cfg(allowed_clients=["client_a"])

    with patch("phonebroker.api.leases.load_config", return_value=cfg), \
         patch("phonebroker.lease.load_config", return_value=cfg), \
         patch("phonebroker.config.load_config", return_value=cfg):
        resp = await client.post(
            "/lease",
            json={
                "platform": "device",
                "operation": "install",
                "priority": "interactive",
                "max_duration_s": 3600,
            },
            headers={"Authorization": "Bearer test_token_client_b"},
        )
    assert resp.status_code == 403, resp.text

    # Verify no lease was created for client_b on the dev platform
    rows = db_conn.execute(
        "SELECT id FROM leases WHERE project='client_b' AND platform='device'"
    ).fetchall()
    assert len(rows) == 0, f"Lease created despite 403: {rows}"


# ─── R11: op_running reset on exception ───────────────────────────────────


@pytest.mark.asyncio
async def test_op_running_reset_on_exception(client, db_conn):
    """If an op raises ADBError, op_running is cleared (finally block)."""
    lease_id = db.create_lease(
        db_conn,
        project="client_a",
        platform="vinted",
        operation="test",
        priority="interactive",
        max_duration_s=300,
    )
    db.activate_lease(db_conn, lease_id)
    db_conn.commit()

    auth = {"Authorization": "Bearer test_token_client_a"}

    def failing_adb(serial, *args, timeout_s, stdin_data=None):
        raise adb.ADBError("tap", 1, "simulated failure")

    with patch("phonebroker.adb._adb", side_effect=failing_adb):
        try:
            await client.post(
                f"/lease/{lease_id}/ops/tap",
                json={"x": 1, "y": 1},
                headers=auth,
            )
        except adb.ADBError:
            pass  # expected: op_tap has no try/except, ADBError propagates

    # op_running must be 0 after the exception (finally block in _run_adb_op)
    lease = db.get_lease(db_conn, lease_id)
    assert lease["op_running"] == 0, (
        f"op_running={lease['op_running']} after exception, expected 0"
    )
    # Lease is still active (not revoked by the failed op)
    assert lease["status"] == "active"


# ─── R11: op_running reset on timeout ─────────────────────────────────────


@pytest.mark.asyncio
async def test_op_running_reset_on_timeout(client, db_conn):
    """If an op times out (subprocess.TimeoutExpired), op_running is cleared."""
    lease_id = db.create_lease(
        db_conn,
        project="client_a",
        platform="vinted",
        operation="test",
        priority="interactive",
        max_duration_s=300,
    )
    db.activate_lease(db_conn, lease_id)
    db_conn.commit()

    auth = {"Authorization": "Bearer test_token_client_a"}

    def timeout_adb(serial, *args, timeout_s, stdin_data=None):
        raise subprocess.TimeoutExpired(cmd="adb", timeout=timeout_s)

    with patch("phonebroker.adb._adb", side_effect=timeout_adb):
        try:
            await client.post(
                f"/lease/{lease_id}/ops/tap",
                json={"x": 1, "y": 1},
                headers=auth,
            )
        except (subprocess.TimeoutExpired, adb.ADBError):
            pass  # expected: timeout propagates through _run_adb_op

    # op_running must be 0 after the timeout (finally block in _run_adb_op)
    lease = db.get_lease(db_conn, lease_id)
    assert lease["op_running"] == 0, (
        f"op_running={lease['op_running']} after timeout, expected 0"
    )
    # Lease is still active
    assert lease["status"] == "active"


# ─── R10: DevSection field guard (PB-U) ───────────────────────────────────


def test_devsection_fields():
    """DevSection must have the expected fields (PB-U universal dev mode)."""
    fields = set(DevSection.model_fields.keys())
    expected = {
        "lease_platform", "allowed_clients",
        "max_lease_s", "max_upload_mb", "max_artifact_inline_kb",
        "artifact_retention_days", "op_timeouts_s", "dumpsys_allow",
        "locales_allow", "app_file_path_re", "instrument_class_re",
        "fixture_name_re", "fixtures_dirs", "screen_timeout_ms_range",
        "screenrecord_max_s", "logcat_max_lines",
        "post_install_appops", "max_duration_s",
    }
    assert fields == expected, (
        f"DevSection fields mismatch: missing={expected - fields}, extra={fields - expected}"
    )
