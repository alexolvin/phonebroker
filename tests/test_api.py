"""API integration tests (using httpx AsyncClient with FastAPI test client)."""

import asyncio
import contextlib
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

from phonebroker import db
from phonebroker.config import reset_config
from phonebroker.main import app


@pytest.fixture
def db_conn():
    with tempfile.TemporaryDirectory() as td:
        conn = db.get_connection(Path(td) / "test.db")
        db.init_db(conn)
        yield conn
        conn.close()


@pytest.fixture
async def client(db_conn):
    app.state.db = db_conn
    from phonebroker.api.auth import init_token_map
    init_token_map()
    transport = ASGITransport(app=app)
    with patch("phonebroker.health.adb.get_phone_state", return_value="device"):
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


@pytest.mark.asyncio
async def test_health(client):
    resp = await client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["broker"] == "ok"


@pytest.mark.asyncio
async def test_lease_requires_token(client):
    resp = await client.post("/lease", json={"platform": "vinted", "operation": "test",
                                              "priority": "background", "max_duration_s": 60})
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_lease_invalid_token(client):
    resp = await client.post(
        "/lease",
        json={"platform": "vinted", "operation": "test",
              "priority": "background", "max_duration_s": 60},
        headers={"Authorization": "Bearer wrong_token"},
    )
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_lease_unknown_platform(client):
    resp = await client.post(
        "/lease",
        json={"platform": "nonexistent", "operation": "test",
              "priority": "background", "max_duration_s": 60},
        headers={"Authorization": "Bearer test_token_client_a"},
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_lease_project_in_body_rejected(client):
    resp = await client.post(
        "/lease",
        json={"platform": "vinted", "operation": "test",
              "priority": "background", "max_duration_s": 60, "project": "hacker"},
        headers={"Authorization": "Bearer test_token_client_a"},
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_lease_max_duration_validation(client):
    # interactive > 600
    resp = await client.post(
        "/lease",
        json={"platform": "vinted", "operation": "test",
              "priority": "interactive", "max_duration_s": 601},
        headers={"Authorization": "Bearer test_token_client_a"},
    )
    assert resp.status_code == 422

    # background above the platform cap (vinted is 900; others stay 300)
    resp = await client.post(
        "/lease",
        json={"platform": "kleinanzeigen_de", "operation": "test",
              "priority": "background", "max_duration_s": 301},
        headers={"Authorization": "Bearer test_token_client_a"},
    )
    assert resp.status_code == 422

    resp = await client.post(
        "/lease",
        json={"platform": "vinted", "operation": "test",
              "priority": "background", "max_duration_s": 901},
        headers={"Authorization": "Bearer test_token_client_a"},
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_lease_unknown_priority_rejected(client):
    """Any priority other than interactive or background is rejected with 422.

    Phone and reset are mocked so a failure of this check cannot drive the device.
    """
    with patch("phonebroker.lease.adb.get_phone_state", return_value="device"), \
         patch("phonebroker.lease.reset_before_lease"):
        for priority in ("wrong", "foreground", "INTERACTIVE", "interactive "):
            resp = await client.post(
                "/lease",
                json={"platform": "vinted", "operation": "test",
                      "priority": priority, "max_duration_s": 60},
                headers={"Authorization": "Bearer test_token_client_a"},
            )
            assert resp.status_code == 422, (priority, resp.status_code, resp.text)
        for priority in ("interactive", "background"):
            resp = await client.post(
                "/lease",
                json={"platform": "vinted", "operation": "test",
                      "priority": priority, "max_duration_s": 60},
                headers={"Authorization": "Bearer test_token_client_a"},
            )
            assert resp.status_code == 201, (priority, resp.status_code, resp.text)
            assert resp.json()["status"] in ("active", "waiting")


@pytest.mark.asyncio
async def test_startup_does_not_block_on_adb(db_conn):
    """Startup completes in <2 s even when sync_packages (adb) is slow."""
    app.state.db = db_conn
    from phonebroker.api.auth import init_token_map
    init_token_map()

    with patch("phonebroker.main.db.get_connection", return_value=db_conn), \
         patch("phonebroker.main.db.init_db"), \
         patch("phonebroker.main.maintenance.on_startup"), \
         patch("phonebroker.packages.sync_packages") as mock_sync:
        mock_sync.side_effect = lambda conn: time.sleep(5)
        from phonebroker.main import startup
        start = time.monotonic()
        await startup()
        elapsed = time.monotonic() - start

    assert elapsed < 2.0, f"Startup took {elapsed:.1f}s (blocked on adb?)"

    for attr in ("sync_task", "bg_task"):
        task = getattr(app.state, attr, None)
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


# ─── /diagnostics/device (diag or owner token, read-only) ─────────────────

@pytest.mark.asyncio
async def test_diagnostics_device_diag_token(client):
    with patch("phonebroker.adb._adb_shell", return_value="sample dumpsys output") as mock_shell:
        resp = await client.get(
            "/diagnostics/device?cmd=activity",
            headers={"Authorization": "Bearer test_token_diag"},
        )
    assert resp.status_code == 200
    assert resp.json() == {"cmd": "activity", "output": "sample dumpsys output"}
    assert mock_shell.call_args.args[1] == "dumpsys activity activities"


@pytest.mark.asyncio
async def test_diagnostics_device_owner_token(client):
    with patch("phonebroker.adb._adb_shell", return_value="sample dumpsys output") as mock_shell:
        resp = await client.get(
            "/diagnostics/device?cmd=window",
            headers={"Authorization": "Bearer test_token_owner"},
        )
    assert resp.status_code == 200
    assert mock_shell.call_args.args[1] == "dumpsys window"


@pytest.mark.asyncio
async def test_diagnostics_device_package(client):
    with patch("phonebroker.adb._adb_shell", return_value="sample dumpsys output") as mock_shell:
        resp = await client.get(
            "/diagnostics/device?cmd=package&pkg=com.example",
            headers={"Authorization": "Bearer test_token_diag"},
        )
    assert resp.status_code == 200
    assert mock_shell.call_args.args[1] == "dumpsys package com.example"


@pytest.mark.asyncio
async def test_diagnostics_device_rejects_project_token(client):
    resp = await client.get(
        "/diagnostics/device?cmd=activity",
        headers={"Authorization": "Bearer test_token_client_a"},
    )
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_diagnostics_device_requires_token(client):
    resp = await client.get("/diagnostics/device?cmd=activity")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_diagnostics_device_invalid_cmd(client):
    resp = await client.get(
        "/diagnostics/device?cmd=battery",
        headers={"Authorization": "Bearer test_token_diag"},
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_diagnostics_device_package_requires_pkg(client):
    resp = await client.get(
        "/diagnostics/device?cmd=package",
        headers={"Authorization": "Bearer test_token_diag"},
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_diagnostics_device_package_rejects_injection(client):
    resp = await client.get(
        "/diagnostics/device?cmd=package&pkg=com.example;rm",
        headers={"Authorization": "Bearer test_token_diag"},
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_diag_token_rejected_on_project_endpoint(client):
    """The diag token is read-only: it cannot create leases."""
    resp = await client.post(
        "/lease",
        json={"platform": "vinted", "operation": "test",
              "priority": "background", "max_duration_s": 60},
        headers={"Authorization": "Bearer test_token_diag"},
    )
    assert resp.status_code == 403
