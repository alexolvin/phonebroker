"""PB-U criteria tests: package ownership and sync exclusion.

PBU-3: Each row of §4 ownership table (own/foreign/not-installed/another-client).
PBU-5: sync_packages does not bind dev_packages to marketplace platforms.
"""

import base64
import os
import sqlite3
import subprocess
from pathlib import Path
from unittest.mock import patch, MagicMock, AsyncMock

import pytest
import tempfile

from phonebroker import adb, db
from phonebroker.config import BrokerConfig, ADBConfig, DevSection, PlatformConfig, UnlockSwipe


def _dev_section(allowed_clients: list[str] | None = None) -> DevSection:
    return DevSection(
        lease_platform="device",
        allowed_clients=allowed_clients or ["client_a"],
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


def _cfg(allowed_clients: list[str] | None = None) -> BrokerConfig:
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
def conn():
    with tempfile.TemporaryDirectory() as td:
        c = db.get_connection(Path(td) / "test.db")
        db.init_db(c)
        yield c
        c.close()


def _lease_row(project: str = "client_a") -> dict:
    """Simulate a lease row (as sqlite3.Row would be)."""
    row = {"project": project, "platform": "device", "status": "active"}
    return row


# ─── PBU-3: Package ownership table (§4) ──────────────────────────────────


class TestOwnership:
    """Each row of the §4 ownership table."""

    def test_own_package_allowed(self, conn):
        """Own package → no exception."""
        from phonebroker.api.dev import _require_package_ownership
        db.record_dev_package(conn, package="com.example.app", client="client_a",
                              kind="app", target_package=None, apk_sha256="abc",
                              cert_sha256="def", version_code=1, lease_id="L1")
        conn.commit()
        # Should not raise
        _require_package_ownership(conn, _lease_row("client_a"), "com.example.app")

    def test_foreign_package_403(self, conn):
        """Package not in dev_packages → 403."""
        from phonebroker.api.dev import _require_package_ownership
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc:
            _require_package_ownership(conn, _lease_row("client_a"), "fr.vinted")
        assert exc.value.status_code == 403

    def test_another_client_package_403(self, conn):
        """Package owned by another client → 403."""
        from phonebroker.api.dev import _require_package_ownership
        from fastapi import HTTPException
        db.record_dev_package(conn, package="com.example.app", client="client_b",
                              kind="app", target_package=None, apk_sha256="abc",
                              cert_sha256="def", version_code=1, lease_id="L1")
        conn.commit()
        with pytest.raises(HTTPException) as exc:
            _require_package_ownership(conn, _lease_row("client_a"), "com.example.app")
        assert exc.value.status_code == 403
        assert "client_b" in str(exc.value.detail)

    def test_marketplace_package_403_no_adb(self, conn):
        """Marketplace package (not in dev_packages) → 403, 0 adb calls."""
        from phonebroker.api.dev import _require_package_ownership
        from fastapi import HTTPException
        mock_adb = MagicMock()
        with patch("phonebroker.api.dev.adb", mock_adb):
            with pytest.raises(HTTPException) as exc:
                _require_package_ownership(conn, _lease_row("client_a"), "fr.vinted")
        assert exc.value.status_code == 403
        mock_adb._adb.assert_not_called()
        mock_adb._adb_shell.assert_not_called()

    def test_uninstall_removes_ownership(self, conn):
        """After uninstall, ownership is removed; re-install works."""
        db.record_dev_package(conn, package="com.example.app", client="client_a",
                              kind="app", target_package=None, apk_sha256="abc",
                              cert_sha256="def", version_code=1, lease_id="L1")
        conn.commit()
        # Ownership exists
        assert db.get_dev_package(conn, "com.example.app") is not None
        # Uninstall removes it
        db.remove_dev_package(conn, "com.example.app")
        conn.commit()
        assert db.get_dev_package(conn, "com.example.app") is None
        # Re-install works
        db.record_dev_package(conn, package="com.example.app", client="client_a",
                              kind="app", target_package=None, apk_sha256="abc2",
                              cert_sha256="def2", version_code=2, lease_id="L2")
        conn.commit()
        row = db.get_dev_package(conn, "com.example.app")
        assert row is not None
        assert row["version_code"] == 2

    def test_install_package_not_owned_409(self, conn):
        """Package installed on device but not via broker → 409 package_not_owned."""
        # Simulate: package is installed (pm path returns "package:...")
        # but not in dev_packages
        assert db.get_dev_package(conn, "com.android.adbkeyboard") is None
        # The install handler checks this — here we just verify the DB state
        # that would trigger the 409 in the handler logic

    def test_install_package_owned_by_another_409(self, conn):
        """Package owned by another dev client → 409."""
        db.record_dev_package(conn, package="com.example.app", client="client_b",
                              kind="app", target_package=None, apk_sha256="abc",
                              cert_sha256="def", version_code=1, lease_id="L1")
        conn.commit()
        row = db.get_dev_package(conn, "com.example.app")
        assert row is not None
        assert row["client"] == "client_b"
        # In the install handler, this would trigger:
        # if existing["client"] != project: raise 409

    def test_client_dev_packages_list(self, conn):
        """get_client_dev_packages returns only that client's packages."""
        db.record_dev_package(conn, package="com.a.app", client="client_a",
                              kind="app", target_package=None, apk_sha256="1",
                              cert_sha256="x", version_code=1, lease_id="L1")
        db.record_dev_package(conn, package="com.b.app", client="client_b",
                              kind="app", target_package=None, apk_sha256="2",
                              cert_sha256="y", version_code=1, lease_id="L2")
        db.record_dev_package(conn, package="com.a.test", client="client_a",
                              kind="test", target_package="com.a.app", apk_sha256="3",
                              cert_sha256="z", version_code=1, lease_id="L1")
        conn.commit()
        a_pkgs = db.get_client_dev_packages(conn, "client_a")
        assert sorted(a_pkgs) == ["com.a.app", "com.a.test"]
        b_pkgs = db.get_client_dev_packages(conn, "client_b")
        assert b_pkgs == ["com.b.app"]


# ─── PBU-5: sync_packages exclusion ───────────────────────────────────────


class TestSyncExclusion:
    """dev_packages must not be keyword-matched to marketplace platforms."""

    def test_dev_package_not_matched_by_keyword(self, conn):
        """A dev-owned package with matching keyword is NOT bound to marketplace."""
        cfg = _cfg()
        # Simulate: a marketplace platform with keyword "client_b"
        cfg.platforms["client_b_market"] = PlatformConfig(
            package="", keywords=["client_b"],
        )

        # Simulate: a dev-owned package that matches the keyword
        db.record_dev_package(conn, package="io.github.example.client_b.debug",
                              client="client_a", kind="app", target_package=None,
                              apk_sha256="abc", cert_sha256="def", version_code=1,
                              lease_id="L1")
        conn.commit()

        # Mock ADB: the package IS installed
        installed = ["io.github.example.client_b.debug", "com.other.app"]
        with patch("phonebroker.packages.list_all_packages", return_value=installed), \
             patch("phonebroker.packages.list_third_party_packages", return_value=installed), \
             patch("phonebroker.packages._version_name", return_value="1.0"):
            result = _sync_with_config(conn, cfg)

        # The dev package should NOT be bound to the marketplace platform
        row = db.get_platform_package(conn, "client_b_market")
        assert row is None or row["package"] != "io.github.example.client_b.debug", (
            f"Dev package was bound to marketplace: {row}"
        )

    def test_non_dev_package_still_matched(self, conn):
        """A non-dev package with matching keyword IS still bound (regression)."""
        cfg = _cfg()
        cfg.platforms["client_b_market"] = PlatformConfig(
            package="", keywords=["client_b"],
        )

        # No dev_packages recorded
        installed = ["io.github.example.client_b.debug", "com.other.app"]
        with patch("phonebroker.packages.list_all_packages", return_value=installed), \
             patch("phonebroker.packages.list_third_party_packages", return_value=installed), \
             patch("phonebroker.packages._version_name", return_value="1.0"):
            result = _sync_with_config(conn, cfg)

        # Should be bound (no dev ownership to exclude it)
        row = db.get_platform_package(conn, "client_b_market")
        assert row is not None
        assert row["package"] == "io.github.example.client_b.debug"


def _sync_with_config(conn, cfg) -> dict:
    """Run sync_packages with a specific config (bypassing load_config)."""
    with patch("phonebroker.packages.load_config", return_value=cfg):
        from phonebroker.packages import sync_packages
        return sync_packages(conn)


# ─── PBU-4: End of lease — force-stop client packages ────────────────────


class TestLeaseEndForceStop:
    """reset_after_lease force-stops only the lease client's dev packages."""

    def test_force_stop_only_client_packages(self, conn):
        """Only packages owned by the lease's client are force-stopped."""
        # Setup: two clients with different packages
        db.record_dev_package(conn, package="com.a.app", client="client_a",
                              kind="app", target_package=None, apk_sha256="1",
                              cert_sha256="x", version_code=1, lease_id="L1")
        db.record_dev_package(conn, package="com.b.app", client="client_b",
                              kind="app", target_package=None, apk_sha256="2",
                              cert_sha256="y", version_code=1, lease_id="L2")
        conn.commit()

        # Create a lease for client_a
        lease_id = db.create_lease(conn, project="client_a", platform="device",
                                   operation="install", priority="interactive",
                                   max_duration_s=600)
        db.activate_lease(conn, lease_id)
        conn.commit()

        # Call _force_stop_dev_packages
        from phonebroker.reset import _force_stop_dev_packages
        force_stopped = []
        with patch("phonebroker.reset.adb.force_stop",
                   side_effect=lambda pkg: force_stopped.append(pkg)):
            with patch("phonebroker.reset.db.get_connection") as mock_conn:
                mock_conn.return_value = conn
                _force_stop_dev_packages(lease_id)

        assert force_stopped == ["com.a.app"], (
            f"Expected only client_a's packages, got: {force_stopped}"
        )


# ─── PBU-4: no-mock acceptance — real APK, ADB-level fakes, device lease ───
#
# These reproduce the two e2e bugs found on first real use (Clientb):
#   bug 1: dev/install with a real APK → 422 "Invalid APK: ...not BytesIO"
#   bug 2: /ops/launch on a device lease → 500 "Unknown platform 'device'"
# and prove every package-scoped op works inside a device lease. The only thing
# faked is the ADB transport (_adb / _adb_shell); androguard parsing and all of
# phonebroker.adb's launch/timing/uid logic run for real.

REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_APK = REPO_ROOT / "assets" / "ADBKeyBoard.apk"
ADBKEY_PKG = "com.android.adbkeyboard"


class _FakeAdb:
    """Canned ADB responses keyed on argv. Records every call."""

    def __init__(self):
        self.calls: list[tuple[str, list]] = []
        # Canned `dumpsys package <pkg>` response. Default: known package, no
        # Users: section → is_installed_for_user(...) is False (not installed).
        self.dumpsys_pkg = (
            "  appId=10245\n"
            "  flags=[ DEBUGGABLE ]\n"
            f"  instrument#{ADBKEY_PKG}.test.AdbIMERunner=\n"
        )

    def adb(self, serial, *args, timeout_s, stdin_data=None):
        self.calls.append(("adb", list(args)))
        if "install" in args:
            return subprocess.CompletedProcess(list(args), 0, "Success\n", "")
        # not installed on device (empty stdout)
        return subprocess.CompletedProcess(list(args), 0, "", "")

    def autoconfirm(self, serial, apk_path, timeout_s):
        # The dev install op goes through adb.install_apk_autoconfirm
        # (which runs the install while tapping the HyperOS dialog). Record it
        # as an install reaching the transport and return Success. The real
        # command is `adb install -r -t --user 0 <apk>` (User 0 scoping).
        self.calls.append(("adb", ["install", "-r", "-t", "--user", "0", apk_path]))
        return subprocess.CompletedProcess(["install"], 0, "Success\n", "")

    def shell(self, serial, argv, timeout_s, stdin_data=None):
        a = list(argv)
        self.calls.append(("shell", a))
        head = a[0] if a else ""
        if head == "cmd" and len(a) > 1 and a[1] == "package" and "resolve-activity" in a:
            return f"{ADBKEY_PKG}/.AdbIME\n"
        if head == "cmd" and len(a) > 1 and a[1] == "locale":
            return "en-US\n"
        if head == "am" and "instrument" in a:
            return "INSTRUMENTATION_RESULT: numtests=3 failures=0 errors=0\nINSTRUMENTATION_CODE: 0\n"
        if head == "am" and "start" in a and "-W" in a:
            return "Status: ok\nTotalTime: 400\nWaitTime: 150\n"
        if head == "am" and "start" in a:
            return f"Starting: Intent {{ cmp={ADBKEY_PKG}/.AdbIME }}\n"
        if head == "am" and "force-stop" in a:
            return ""
        if head == "pm":
            return "Success\n"
        if head == "settings":
            # argv: ["settings", "get"|"put", <ns>, <key>, ...]
            if len(a) >= 4 and a[1] == "get":
                if a[2] == "global" and a[3] == "stay_on_while_plugged_in":
                    return "7"
                if a[2] == "system" and a[3] == "screen_off_timeout":
                    return "30000"
            return ""
        if head == "dumpsys":
            if len(a) > 1 and a[1] == "window":
                return f"mCurrentFocus=Window{{abc u0 {ADBKEY_PKG}/.AdbIME}}\n"
            if len(a) > 1 and a[1] == "package":
                return self.dumpsys_pkg
            return "DUMP_OK\n"
        if head == "run-as":
            if len(a) > 2 and a[2] == "base64":
                return base64.b64encode(b"SECRET_DATA\n").decode("ascii") + "\n"
            return "SECRET_DATA\n"
        if head == "logcat":
            return "01-01 00:00:00.000  1 2 I/t: l1\n01-01 00:00:01.000  1 2 I/t: l2\n"
        if head == "input":
            return ""
        return ""


@pytest.fixture
async def pbu4(monkeypatch):
    """HTTP client + conn + fake-ADB, with a temp data_dir and a test config
    that allows both client_a and client_b on the 'device' pseudo-platform."""
    with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as tdd:
        conn = db.get_connection(Path(td) / "test.db")
        db.init_db(conn)

        cfg = _cfg(allowed_clients=["client_a", "client_b"])
        cfg.data_dir = tdd  # writable temp dir for the install temp-APK
        import phonebroker.config as pconfig
        monkeypatch.setattr(pconfig, "_config_instance", cfg)

        fake = _FakeAdb()
        monkeypatch.setattr(adb, "_adb", fake.adb)
        monkeypatch.setattr(adb, "_adb_shell", fake.shell)
        monkeypatch.setattr(adb, "install_apk_autoconfirm", fake.autoconfirm)

        from phonebroker.main import app
        app.state.db = conn
        from phonebroker.api.auth import init_token_map
        init_token_map()

        from httpx import ASGITransport, AsyncClient
        # raise_app_exceptions=False mirrors the production (uvicorn) behavior:
        # an unhandled exception comes back as a 500 response, not a raised
        # exception — which is exactly what the global 500 handler test asserts.
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c, conn, fake
        conn.close()


def _seed_dev_lease(conn, project="client_a", pkg=ADBKEY_PKG) -> str:
    """Active dev lease with an owned package and last_package set."""
    lease_id = db.create_lease(conn, project=project, platform="device",
                               operation="install", priority="interactive",
                               max_duration_s=600)
    db.activate_lease(conn, lease_id)
    db.record_dev_package(conn, package=pkg, client=project, kind="app",
                          target_package=None, apk_sha256="abc",
                          cert_sha256="def", version_code=1, lease_id=lease_id)
    db.set_lease_package(conn, lease_id, pkg)
    conn.commit()
    return lease_id


def _new_dev_lease(conn, project) -> str:
    lease_id = db.create_lease(conn, project=project, platform="device",
                               operation="install", priority="interactive",
                               max_duration_s=600)
    db.activate_lease(conn, lease_id)
    conn.commit()
    return lease_id


def _apk_upload():
    data = REAL_APK.read_bytes()
    return {"apk": ("ADBKeyBoard.apk", data,
                    "application/vnd.android.package-archive")}


class TestScreenTimeout:
    """dev/screen_timeout disables stay_on_while_plugged_in (real timeout)."""

    @pytest.mark.asyncio
    async def test_pbu5_screen_timeout_saves_and_disables_stay_on(self, pbu4):
        """The op saves the original stay_on_while_plugged_in (once/lease) and
        sets it to 0, alongside screen_off_timeout. While plugged in (always),
        a nonzero stay_on keeps the screen on forever, so the timeout would be
        a no-op. Restore on all 5 lease-end paths is covered in test_pb2.py."""
        client, conn, fake = pbu4
        lease_id = _new_dev_lease(conn, "client_a")
        r = await client.post(
            f"/lease/{lease_id}/dev/screen_timeout",
            json={"ms": 15000},
            headers={"Authorization": "Bearer test_token_client_a"},
        )
        assert r.status_code == 200, r.text
        shell_calls = [a for kind, a in fake.calls if kind == "shell"]
        # Originals read once per lease
        assert ["settings", "get", "global", "stay_on_while_plugged_in"] in shell_calls
        assert ["settings", "get", "system", "screen_off_timeout"] in shell_calls
        # Applied: timeout set + stay_on disabled
        assert ["settings", "put", "global", "stay_on_while_plugged_in", "0"] in shell_calls
        assert ["settings", "put", "system", "screen_off_timeout", "15000"] in shell_calls
        # Originals persisted for the end-of-lease restore
        assert db.get_lease_state(conn, lease_id, "stay_on_while_plugged_in") == "7"
        assert db.get_lease_state(conn, lease_id, "screen_off_timeout") == "30000"


class TestNoMockInstall:
    """bug 1 guard + ownership guard, with the real ADBKeyBoard.apk."""

    @pytest.mark.asyncio
    async def test_pbu4_install_real_apk_200(self, pbu4):
        """Real APK upload must parse via androguard (path) and install → 200.
        The old `APK(io.BytesIO(data))` code returned 422 'Invalid APK' here."""
        client, conn, fake = pbu4
        lease_id = _new_dev_lease(conn, "client_a")
        resp = await client.post(
            f"/lease/{lease_id}/dev/install", files=_apk_upload(),
            headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["package"] == ADBKEY_PKG
        assert body["kind"] == "app"
        # install reached the ADB transport (fake recorded an install call)
        assert any(tag == "adb" and "install" in args for tag, args in fake.calls)

    @pytest.mark.asyncio
    async def test_install_installed_not_owned_409(self, pbu4):
        """Package installed for User 0 but not in dev_packages → 409.

        The "installed on device" check is dumpsys-based and scoped to User 0
        (XSpace device: a bare pm path/list reflects the calling user)."""
        client, conn, fake = pbu4
        fake.dumpsys_pkg = (
            "Users:\n"
            "  User 0:\n"
            "    installed=true hidden=false suspended=false\n"
            "  User 999:\n"
            "    installed=false hidden=false suspended=false\n"
        )
        lease_id = _new_dev_lease(conn, "client_a")
        assert db.get_dev_package(conn, ADBKEY_PKG) is None
        resp = await client.post(
            f"/lease/{lease_id}/dev/install", files=_apk_upload(),
            headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 409, resp.text
        assert "installed on device but not owned" in resp.json()["detail"]
        # no ownership recorded for the rejected install
        assert db.get_dev_package(conn, ADBKEY_PKG) is None

    @pytest.mark.asyncio
    async def test_pbu4_install_other_client_409(self, pbu4):
        """A second client uploading the same real APK → 409 package_not_owned.
        Proves androguard parsed the real APK for client_b too (else 422) and
        the ownership check fired."""
        client, conn, fake = pbu4
        lease_a = _new_dev_lease(conn, "client_a")
        r1 = await client.post(
            f"/lease/{lease_a}/dev/install", files=_apk_upload(),
            headers={"Authorization": "Bearer test_token_client_a"})
        assert r1.status_code == 200, r1.text

        # Release the first lease (UNIQUE status constraint) before activating
        # client_b's, so the ownership check can be exercised in isolation.
        db.end_lease(conn, lease_a, "released")
        conn.commit()
        lease_b = _new_dev_lease(conn, "client_b")
        r2 = await client.post(
            f"/lease/{lease_b}/dev/install", files=_apk_upload(),
            headers={"Authorization": "Bearer test_token_client_b"})
        assert r2.status_code == 409, r2.text
        assert "package_not_owned" in r2.json()["detail"]

    @pytest.mark.asyncio
    async def test_install_device_rejected_422_with_reason(self, pbu4, monkeypatch):
        """PB6: a device-side rejection (adb `Failure [...]`) is a 422 with the
        verbatim reason in the `reason` field — never an anonymous 500 from the
        global handler."""
        client, conn, fake = pbu4

        def rejecting(serial, apk_path, timeout_s):
            raise adb.ADBError(
                "install " + apk_path, 1,
                "adb: failed to install /var/lib/phonebroker/tmp.apk: "
                "Failure [INSTALL_FAILED_VERSION_DOWNGRADE: Downgrade detected: "
                "Update version code 1 is older than current 20260101]")

        monkeypatch.setattr(adb, "install_apk_autoconfirm", rejecting)
        lease_id = _new_dev_lease(conn, "client_a")
        resp = await client.post(
            f"/lease/{lease_id}/dev/install", files=_apk_upload(),
            headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 422, resp.text
        assert resp.json() == {
            "detail": "install_rejected",
            "reason": ("INSTALL_FAILED_VERSION_DOWNGRADE: Downgrade detected: "
                       "Update version code 1 is older than current 20260101"),
        }
        # no ownership recorded for the rejected install
        assert db.get_dev_package(conn, ADBKEY_PKG) is None


class TestNoMockDeviceLeaseOps:
    """Every package-scoped op inside a device lease, ADB faked at the
    transport boundary only. Covers bug 2 (launch) and the other 9 ops."""

    @pytest.mark.asyncio
    async def test_pbu4_launch_device_lease(self, pbu4):
        """bug 2 guard: /ops/launch on a device lease launches the `package`
        from the body, checking ownership by client (old code → 500 'Unknown
        platform device'). Ownership is per client, so it works even when the
        package was installed in a *different* lease of the same client."""
        client, conn, fake = pbu4
        # Install/own the package in ONE lease, then launch from a SECOND lease
        # of the same client — proving ownership is by client, not by lease.
        lease1 = _new_dev_lease(conn, "client_a")
        db.record_dev_package(conn, package=ADBKEY_PKG, client="client_a",
                              kind="app", target_package=None, apk_sha256="abc",
                              cert_sha256="def", version_code=1, lease_id=lease1)
        db.end_lease(conn, lease1, "released")
        conn.commit()
        lease2 = _new_dev_lease(conn, "client_a")  # second dev lease, no last_package
        resp = await client.post(
            f"/lease/{lease2}/ops/launch",
            json={"package": ADBKEY_PKG},
            headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["launched"] == ADBKEY_PKG
        assert body["activity"] == f"{ADBKEY_PKG}/.AdbIME"

    @pytest.mark.asyncio
    async def test_pbu4_launch_device_lease_requires_package(self, pbu4):
        """A dev lease launch without a `package` param → 422 (no more
        implicit last_package)."""
        client, conn, fake = pbu4
        lease_id = _seed_dev_lease(conn, "client_a")
        resp = await client.post(
            f"/lease/{lease_id}/ops/launch",
            headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 422, resp.text

    @pytest.mark.asyncio
    async def test_pbu4_launch_device_lease_foreign_package_403(self, pbu4):
        """Launching a package owned by another client → 403 (ownership by
        client)."""
        client, conn, fake = pbu4
        db.record_dev_package(conn, package=ADBKEY_PKG, client="client_b",
                              kind="app", target_package=None, apk_sha256="abc",
                              cert_sha256="def", version_code=1, lease_id="LX")
        conn.commit()
        lease_id = _new_dev_lease(conn, "client_a")  # client_a lease; pkg owned by client_b
        resp = await client.post(
            f"/lease/{lease_id}/ops/launch",
            json={"package": ADBKEY_PKG},
            headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 403, resp.text

    @pytest.mark.asyncio
    async def test_pbu4_uninstall(self, pbu4):
        client, conn, fake = pbu4
        lease_id = _seed_dev_lease(conn, "client_a")
        resp = await client.post(
            f"/lease/{lease_id}/dev/uninstall", json={"package": ADBKEY_PKG},
            headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["package"] == ADBKEY_PKG
        # ownership removed after uninstall
        assert db.get_dev_package(conn, ADBKEY_PKG) is None
        # uninstall is explicitly scoped to User 0 (XSpace device)
        assert ["pm", "uninstall", "--user", "0", ADBKEY_PKG] in [
            a for tag, a in fake.calls if tag == "shell"]

    @pytest.mark.asyncio
    async def test_uninstall_not_confirmed_500_keeps_ownership(self, pbu4):
        """pm uninstall answers Success but User 0 still shows installed=true
        (the XSpace device bug) → 500 uninstall_not_confirmed, ownership kept
        so the client can retry."""
        client, conn, fake = pbu4
        fake.dumpsys_pkg = (
            "Users:\n"
            "  User 0:\n"
            "    installed=true hidden=false suspended=false\n"
            "  User 999:\n"
            "    installed=true hidden=false suspended=false\n"
        )
        lease_id = _seed_dev_lease(conn, "client_a")
        resp = await client.post(
            f"/lease/{lease_id}/dev/uninstall", json={"package": ADBKEY_PKG},
            headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 500, resp.text
        assert "uninstall_not_confirmed" in resp.json()["detail"]
        # ownership NOT removed — the package is still installed for User 0
        assert db.get_dev_package(conn, ADBKEY_PKG) is not None

    @pytest.mark.asyncio
    async def test_pbu4_clear_data(self, pbu4):
        client, conn, fake = pbu4
        lease_id = _seed_dev_lease(conn, "client_a")
        resp = await client.post(
            f"/lease/{lease_id}/dev/clear_data", json={"package": ADBKEY_PKG},
            headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 200, resp.text
        assert any(a[:2] == ["pm", "clear"] for tag, a in fake.calls if tag == "shell")

    @pytest.mark.asyncio
    async def test_pbu4_force_stop(self, pbu4):
        client, conn, fake = pbu4
        lease_id = _seed_dev_lease(conn, "client_a")
        resp = await client.post(
            f"/lease/{lease_id}/dev/force_stop", json={"package": ADBKEY_PKG},
            headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 200, resp.text
        assert any(a[:2] == ["am", "force-stop"] for tag, a in fake.calls if tag == "shell")

    @pytest.mark.asyncio
    async def test_pbu4_start_timing(self, pbu4):
        client, conn, fake = pbu4
        lease_id = _seed_dev_lease(conn, "client_a")
        resp = await client.post(
            f"/lease/{lease_id}/dev/start_timing", json={"package": ADBKEY_PKG},
            headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["total_time_ms"] == 400

    @pytest.mark.asyncio
    async def test_pbu4_pull_app_file(self, pbu4):
        client, conn, fake = pbu4
        lease_id = _seed_dev_lease(conn, "client_a")
        resp = await client.post(
            f"/lease/{lease_id}/dev/pull_app_file",
            json={"package": ADBKEY_PKG, "path": "files/data.txt"},
            headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["size"] == len("SECRET_DATA\n")

    @pytest.mark.asyncio
    async def test_pbu4_app_locale(self, pbu4):
        client, conn, fake = pbu4
        lease_id = _seed_dev_lease(conn, "client_a")
        resp = await client.post(
            f"/lease/{lease_id}/dev/app_locale",
            json={"package": ADBKEY_PKG, "locale": "ru-RU"},
            headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["locale"] == "ru-RU"

    @pytest.mark.asyncio
    async def test_pbu4_logcat(self, pbu4):
        client, conn, fake = pbu4
        lease_id = _seed_dev_lease(conn, "client_a")
        resp = await client.post(
            f"/lease/{lease_id}/dev/logcat", json={"package": ADBKEY_PKG},
            headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["uid"] == 10245

    @pytest.mark.asyncio
    async def test_pbu4_dumpsys_package(self, pbu4):
        client, conn, fake = pbu4
        lease_id = _seed_dev_lease(conn, "client_a")
        resp = await client.post(
            f"/lease/{lease_id}/dev/dumpsys",
            json={"service": "package", "package": ADBKEY_PKG},
            headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["service"] == "package"

    @pytest.mark.asyncio
    async def test_pbu4_instrument(self, pbu4):
        client, conn, fake = pbu4
        lease_id = _seed_dev_lease(conn, "client_a")
        resp = await client.post(
            f"/lease/{lease_id}/dev/instrument",
            json={"test_package": ADBKEY_PKG},
            headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["ok"] is True
        assert resp.json()["tests"] == 3


# ─── PB-U3 / §3.3: no-mock tests on the REAL Clientb APKs ─────────────────
#
# The success path (real androguard parse → adb install → dev_packages → 200)
# and the by-client ownership model, verified with the actual Clientb app and
# androidTest APKs (outside git, located via PB_DEV_APK / PB_DEV_TEST_APK).
# The ONLY thing faked is the ADB transport (_adb / _adb_shell); androguard
# parses the real APK bytes and every phonebroker.adb helper runs for real.

PARTY_APP_PKG = "io.github.example.client_b.debug"
PARTY_TEST_PKG = "io.github.example.client_b.debug.test"


class _FakeAdbClientb(_FakeAdb):
    """ADB transport fake keyed on the real Clientb package names.

    Lets `adb.launch_package`'s resolve-activity → am start →
    foreground-verify sequence succeed, and answers instrument / dumpsys /
    pm so the whole by-client ownership matrix can be exercised end to end.
    """

    def shell(self, serial, argv, timeout_s, stdin_data=None):
        a = list(argv)
        self.calls.append(("shell", a))
        head = a[0] if a else ""
        if head == "cmd" and len(a) > 1 and a[1] == "package" and "resolve-activity" in a:
            return f"{PARTY_APP_PKG}/.MainActivity\n"
        if head == "am" and "instrument" in a:
            return ("INSTRUMENTATION_RESULT: test=1\n"
                    "INSTRUMENTATION_RESULT: numtests=1 failures=0 errors=0\n"
                    "INSTRUMENTATION_CODE: 0\n")
        if head == "am" and "start" in a and "-W" in a:
            return "Status: ok\nTotalTime: 400\nWaitTime: 150\n"
        if head == "am" and "start" in a:
            return f"Starting: Intent {{ cmp={PARTY_APP_PKG}/.MainActivity }}\n"
        if head == "am" and "force-stop" in a:
            return ""
        if head == "pm":
            return "Success\n"
        if head == "dumpsys":
            if len(a) > 1 and a[1] == "activity" and a[2:3] == ["activities"]:
                return (f"topResumedActivity=ActivityRecord{{abc u0 "
                        f"{PARTY_APP_PKG}/.MainActivity t1}}\n")
            if len(a) > 1 and a[1] == "window":
                return (f"mCurrentFocus=Window{{abc u0 "
                        f"{PARTY_APP_PKG}/.MainActivity}}\n")
            if len(a) > 1 and a[1] == "package":
                return ("  appId=10245\n"
                        "  flags=[ DEBUGGABLE ]\n"
                        f"  instrument#{PARTY_TEST_PKG}.SmokeTestRunner=\n")
            return "DUMP_OK\n"
        if head == "input":
            return ""
        return ""


def _client_b_upload(path) -> dict:
    data = Path(path).read_bytes()
    return {"apk": (Path(path).name, data,
                    "application/vnd.android.package-archive")}


@pytest.fixture
async def party(monkeypatch):
    """Real Clientb no-mock stack: real androguard, ADB faked only at the
    transport boundary. Skips when PB_DEV_APK / PB_DEV_TEST_APK are unset
    (the binary fixtures live outside git)."""
    app_path = os.environ.get("PB_DEV_APK")
    test_path = os.environ.get("PB_DEV_TEST_APK")
    if not (app_path and test_path):
        pytest.skip("PB_DEV_APK / PB_DEV_TEST_APK not set (fixtures outside git)")
    if not (Path(app_path).is_file() and Path(test_path).is_file()):
        pytest.skip(f"fixture APKs not found: {app_path} {test_path}")

    with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as tdd:
        conn = db.get_connection(Path(td) / "test.db")
        db.init_db(conn)

        cfg = _cfg(allowed_clients=["client_a", "client_b"])
        cfg.data_dir = tdd
        import phonebroker.config as pconfig
        monkeypatch.setattr(pconfig, "_config_instance", cfg)

        fake = _FakeAdbClientb()
        monkeypatch.setattr(adb, "_adb", fake.adb)
        monkeypatch.setattr(adb, "_adb_shell", fake.shell)
        monkeypatch.setattr(adb, "install_apk_autoconfirm", fake.autoconfirm)

        from phonebroker.main import app
        app.state.db = conn
        from phonebroker.api.auth import init_token_map
        init_token_map()

        from httpx import ASGITransport, AsyncClient
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c, conn, fake, app_path, test_path
        conn.close()


class TestNoMockClientb:
    """§3.3: install success path + by-client ownership on the real APKs."""

    @pytest.mark.asyncio
    async def test_install_app_200(self, party):
        """install app → 200, package = the real Clientb app, dev_packages
        record created with client + kind=app."""
        client, conn, fake, app_path, _ = party
        lease_id = _new_dev_lease(conn, "client_a")
        resp = await client.post(
            f"/lease/{lease_id}/dev/install", files=_client_b_upload(app_path),
            headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["package"] == PARTY_APP_PKG
        assert body["kind"] == "app"
        # install reached the ADB transport (fake recorded an install call)
        assert any(tag == "adb" and "install" in args for tag, args in fake.calls)
        # ownership recorded by client, not by lease
        row = db.get_dev_package(conn, PARTY_APP_PKG)
        assert row is not None
        assert row["client"] == "client_a"
        assert row["kind"] == "app"
        assert row["target_package"] is None

    @pytest.mark.asyncio
    async def test_install_test_200_kind_test_target(self, party):
        """install test → 200, kind=test, target_package = the app package
        (kind + target are read from the real APK's <instrumentation>)."""
        client, conn, fake, _app_path, test_path = party
        lease_id = _new_dev_lease(conn, "client_a")
        resp = await client.post(
            f"/lease/{lease_id}/dev/install", files=_client_b_upload(test_path),
            headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["package"] == PARTY_TEST_PKG
        assert body["kind"] == "test"
        row = db.get_dev_package(conn, PARTY_TEST_PKG)
        assert row is not None
        assert row["kind"] == "test"
        assert row["target_package"] == PARTY_APP_PKG
        assert row["client"] == "client_a"

    @pytest.mark.asyncio
    async def test_second_lease_same_client_ops(self, party):
        """A package installed in lease 1 stays owned by the client, so in a
        SECOND dev lease of the same client launch / force_stop / clear_data /
        instrument all pass ownership and reach the (fake) ADB transport."""
        client, conn, fake, app_path, test_path = party
        # Install both APKs in lease 1 (client_a owns both).
        lease1 = _new_dev_lease(conn, "client_a")
        r_app = await client.post(
            f"/lease/{lease1}/dev/install", files=_client_b_upload(app_path),
            headers={"Authorization": "Bearer test_token_client_a"})
        assert r_app.status_code == 200, r_app.text
        r_test = await client.post(
            f"/lease/{lease1}/dev/install", files=_client_b_upload(test_path),
            headers={"Authorization": "Bearer test_token_client_a"})
        assert r_test.status_code == 200, r_test.text

        # Open a fresh lease of the SAME client — no lease_package set on it.
        db.end_lease(conn, lease1, "released")
        conn.commit()
        lease2 = _new_dev_lease(conn, "client_a")
        h = {"Authorization": "Bearer test_token_client_a"}
        before = len(fake.calls)

        # launch (by client-owned package) → 200, reaches the ADB transport
        resp = await client.post(f"/lease/{lease2}/ops/launch",
                                 json={"package": PARTY_APP_PKG}, headers=h)
        assert resp.status_code == 200, resp.text
        assert resp.json()["launched"] == PARTY_APP_PKG
        assert any(t == "shell" and a[:2] == ["am", "start"]
                   for t, a in fake.calls[before:])

        # force_stop → 200, reaches the ADB transport
        resp = await client.post(f"/lease/{lease2}/dev/force_stop",
                                 json={"package": PARTY_APP_PKG}, headers=h)
        assert resp.status_code == 200, resp.text
        assert any(t == "shell" and a[:2] == ["am", "force-stop"]
                   for t, a in fake.calls[before:])

        # clear_data → 200, reaches the ADB transport
        resp = await client.post(f"/lease/{lease2}/dev/clear_data",
                                 json={"package": PARTY_APP_PKG}, headers=h)
        assert resp.status_code == 200, resp.text
        assert any(t == "shell" and a[:2] == ["pm", "clear"]
                   for t, a in fake.calls[before:])

        # instrument → 200 ok, test_package + target_package both owned
        resp = await client.post(f"/lease/{lease2}/dev/instrument",
                                 json={"test_package": PARTY_TEST_PKG}, headers=h)
        assert resp.status_code == 200, resp.text
        assert resp.json()["ok"] is True
        assert resp.json()["tests"] == 1
        assert any(t == "shell" and a[:2] == ["am", "instrument"]
                   for t, a in fake.calls[before:])

    @pytest.mark.asyncio
    async def test_other_client_403(self, party):
        """A package owned by client_a is NOT manageable by client_b: launch
        and force_stop from client_b's lease → 403 (ownership is per client)."""
        client, conn, fake, app_path, _ = party
        lease_a = _new_dev_lease(conn, "client_a")
        r = await client.post(
            f"/lease/{lease_a}/dev/install", files=_client_b_upload(app_path),
            headers={"Authorization": "Bearer test_token_client_a"})
        assert r.status_code == 200, r.text
        db.end_lease(conn, lease_a, "released")
        conn.commit()

        lease_b = _new_dev_lease(conn, "client_b")
        hb = {"Authorization": "Bearer test_token_client_b"}
        resp = await client.post(f"/lease/{lease_b}/ops/launch",
                                 json={"package": PARTY_APP_PKG}, headers=hb)
        assert resp.status_code == 403, resp.text
        resp = await client.post(f"/lease/{lease_b}/dev/force_stop",
                                 json={"package": PARTY_APP_PKG}, headers=hb)
        assert resp.status_code == 403, resp.text


# ─── PB-U3 / §3.2.3: ONE launch mechanism (Rule 1) ─────────────────────────
#
# Self-check (c) from the task: re-adding a second launch endpoint (e.g.
# dev/launch) must make a test/gate fail. This inspects the live router and
# asserts there is exactly one POST …/launch route — the ops one.


def _launch_paths(router) -> list[str]:
    """Paths of every launch route registered on a router."""
    return sorted(r.path for r in router.routes if r.path.endswith("/launch"))


def test_single_launch_endpoint():
    """Exactly one launch endpoint exists: /lease/{id}/ops/launch (Rule 1)."""
    from phonebroker.api import dev, ops
    all_launch = _launch_paths(ops.router) + _launch_paths(dev.router)
    assert all_launch == ["/lease/{lease_id}/ops/launch"], (
        f"Expected only the single ops/launch endpoint, found: {all_launch}"
    )


def test_no_dev_launch_endpoint():
    """The removed dev/launch endpoint must not exist (one mechanism)."""
    from phonebroker.api import dev
    assert _launch_paths(dev.router) == []


def test_appop_mode_parses_named_and_miui_codes():
    """PB-U4 §2.2: _appop_mode extracts the mode for a named op and a numeric
    MIUI vendor code from `appops get` output (with `; time=…` suffixes)."""
    from phonebroker.api.dev import _appop_mode

    get_output = (
        "Uid mode: COARSE_LOCATION: ignore\n"
        "ACCESS_RESTRICTED_SETTINGS: allow; time=+4m35s ago; rejectTime=+4m49s ago\n"
        "USE_FULL_SCREEN_INTENT: default\n"
        "MIUIOP(10008): allow\n"
        "MIUIOP(10017): ask\n"
        "MIUIOP(10020): ignore\n"
        "MIUIOP(10021): ignore\n"
    )
    assert _appop_mode(get_output, "ACCESS_RESTRICTED_SETTINGS") == "allow"
    assert _appop_mode(get_output, "10008") == "allow"
    assert _appop_mode(get_output, "10017") == "ask"
    assert _appop_mode(get_output, "10021") == "ignore"
    # An op not present in the output -> None.
    assert _appop_mode(get_output, "10099") is None
    assert _appop_mode(get_output, "CAMERA") is None
    # A name that is a prefix of another must not false-match
    # (ACCESS_RESTRICTED_SETTINGS must not match a hypothetical longer name).
    assert _appop_mode("FOO: allow\nFOO_BAR: deny\n", "FOO") == "allow"


# ─── PB-U3 / §3.2.4: no anonymous 500s ─────────────────────────────────────
#
# An unhandled (non-HTTP) exception must come back as
# 500 {"detail":"internal_error","error_id":"<uuid>"} and the same error_id
# must land in the lease journal (so it is traceable in /lease/{id}/history).


class TestGlobal500Handler:
    @pytest.mark.asyncio
    async def test_unhandled_exception_returns_error_id_and_logs(self, pbu4):
        client, conn, fake = pbu4
        lease_id = _seed_dev_lease(conn, "client_a")

        def boom(package, user_id=0, **kw):
            raise RuntimeError("boom-artificial")

        with patch("phonebroker.adb.launch_package", boom):
            resp = await client.post(
                f"/lease/{lease_id}/ops/launch",
                json={"package": ADBKEY_PKG},
                headers={"Authorization": "Bearer test_token_client_a"})
        assert resp.status_code == 500, resp.text
        body = resp.json()
        assert body["detail"] == "internal_error"
        assert body.get("error_id"), body

        # The same error_id must be recorded in the lease journal.
        rows = conn.execute(
            "SELECT result FROM journal WHERE lease_id=? AND action='internal_error'",
            (lease_id,),
        ).fetchall()
        assert any(body["error_id"] in r["result"] for r in rows), (
            [r["result"] for r in rows]
        )
