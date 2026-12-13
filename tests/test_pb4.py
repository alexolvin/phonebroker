"""PB4 unit tests: the single launch endpoint (ops/launch) for a dev lease.

PB4 originally added a `dev/launch` op; §3.2.3 (Rule 1, one launch mechanism)
consolidated it into `ops/launch`, which takes a `package` for a dev lease and
checks client ownership. These tests pin that dev-lease launch path (full
coverage — requires-package, the no-dev-launch guard, cross-lease ownership —
lives in test_pbu.py::TestNoMockDeviceLeaseOps).
"""

import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

from phonebroker import db
from phonebroker.config import (
    ADBConfig, BrokerConfig, DevSection, UnlockSwipe,
)
from phonebroker.main import app


def _base_cfg(allowed_clients: list[str] | None = None) -> BrokerConfig:
    return BrokerConfig(
        adb=ADBConfig(serial="test-serial"),
        port=8090,
        heartbeat_timeout_s=60,
        check_interval_s=2,
        starvation_threshold=5,
        journal_retention_days=90,
        unlock_swipe=UnlockSwipe(x1=540, y1=2000, x2=540, y2=500),
        dev=DevSection(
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
        ),
        defaults={"background": 300, "interactive": 600},
    )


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
    cfg = _base_cfg(allowed_clients=["client_a"])
    transport = ASGITransport(app=app)
    # ops/launch calls load_config in ops.py; dev ops in dev.py — patch both.
    with patch("phonebroker.api.dev.load_config", return_value=cfg), \
         patch("phonebroker.api.ops.load_config", return_value=cfg):
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


def _dev_lease(db_conn, project="client_a", max_duration_s=600) -> str:
    lease_id = db.create_lease(
        db_conn, project=project, platform="device", operation="test",
        priority="interactive", max_duration_s=max_duration_s,
    )
    db.activate_lease(db_conn, lease_id)
    db_conn.commit()
    return lease_id


def _record_pkg(db_conn, package="com.example.app", client="client_a", kind="app"):
    db.record_dev_package(
        db_conn, package=package, client=client, kind=kind,
        target_package=None, apk_sha256="a" * 64, cert_sha256="b" * 64,
        version_code=1, lease_id="lease-x",
    )
    db_conn.commit()


@pytest.mark.asyncio
async def test_ops_launch_dev_owned_200(client, db_conn):
    """A client-owned package launches via ops/launch → 200 (launch_package run)."""
    lease_id = _dev_lease(db_conn)
    _record_pkg(db_conn, package="com.example.app")
    with patch("phonebroker.adb.launch_package",
               return_value="com.example.app/.MainActivity") as lp:
        resp = await client.post(
            f"/lease/{lease_id}/ops/launch",
            json={"package": "com.example.app"},
            headers={"Authorization": "Bearer test_token_client_a"},
        )
    assert resp.status_code == 200, resp.text
    assert resp.json()["launched"] == "com.example.app"
    assert resp.json()["activity"] == "com.example.app/.MainActivity"
    assert lp.called


@pytest.mark.asyncio
async def test_ops_launch_dev_not_owned_403(client, db_conn):
    """A package the client does NOT own → 403, launch_package not called."""
    lease_id = _dev_lease(db_conn)
    _record_pkg(db_conn, package="com.example.app")
    with patch("phonebroker.adb.launch_package") as lp:
        resp = await client.post(
            f"/lease/{lease_id}/ops/launch",
            json={"package": "com.other.app"},
            headers={"Authorization": "Bearer test_token_client_a"},
        )
    assert resp.status_code == 403, resp.text
    lp.assert_not_called()


@pytest.mark.asyncio
async def test_ops_launch_dev_requires_package(client, db_conn):
    """A dev-lease ops/launch without a package → 422."""
    lease_id = _dev_lease(db_conn)
    with patch("phonebroker.adb.launch_package") as lp:
        resp = await client.post(
            f"/lease/{lease_id}/ops/launch",
            headers={"Authorization": "Bearer test_token_client_a"},
        )
    assert resp.status_code == 422, resp.text
    lp.assert_not_called()
