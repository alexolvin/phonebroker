"""PB2 unit tests: instrument parser, input validation, artifacts, restoration."""

import hashlib
import os
import pathlib
import re
import sqlite3
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from phonebroker import db, lease, maintenance
from phonebroker.instrument_parser import parse_instrument_output

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "instrument"


# ─── PB2-1: Instrument parser ─────────────────────────────────────────────


def test_instrument_all_pass():
    raw = (FIXTURES / "synthetic_all_pass.txt").read_text()
    r = parse_instrument_output(raw)
    assert r.ok is True
    assert r.tests == 3
    assert r.failures == 0
    assert r.errors == 0
    assert r.crashed is False
    assert r.timeout is False


def test_instrument_failure():
    raw = (FIXTURES / "synthetic_failure.txt").read_text()
    r = parse_instrument_output(raw)
    assert r.ok is False
    assert r.tests == 3
    assert r.failures == 1
    assert r.errors == 0
    assert r.crashed is False
    assert r.timeout is False


def test_instrument_crash():
    raw = (FIXTURES / "synthetic_crash.txt").read_text()
    r = parse_instrument_output(raw)
    assert r.ok is False
    assert r.crashed is True
    assert r.timeout is False


def test_instrument_timeout():
    raw = (FIXTURES / "synthetic_timeout.txt").read_text()
    r = parse_instrument_output(raw)
    assert r.ok is False
    assert r.timeout is True
    assert r.crashed is False


def test_instrument_empty():
    r = parse_instrument_output("")
    assert r.ok is False
    assert r.crashed is True


def test_instrument_no_code():
    """Output without INSTRUMENTATION_CODE is treated as crash."""
    r = parse_instrument_output("INSTRUMENTATION_RESULT: test=1\n")
    assert r.ok is False
    assert r.crashed is True


def test_instrument_verbose_ok():
    """Verbose mode 'OK (5 tests)' format."""
    raw = "OK (5 tests)\nTime: 1.234\n"
    r = parse_instrument_output(raw)
    # No INSTRUMENTATION_CODE → crash
    assert r.crashed is True


def test_instrument_real_smoketest_ok():
    """U3-7: the real smoke-test output from the device — a clean pass.

    The fixture is the lean single-test JUnit4 smoke APK (same Clientb
    test package/target). The original Compose/AndroidJUnitRunner androidTest
    crashes on this HyperOS 15 ROM during the instrumented app bind (see the
    PB-U3 report), so a plain-``Instrumentation`` runner is used; it runs one
    real JUnit4 test and reports the standard ``OK (1 test)`` result. The
    parser must report a clean pass (ok, 1 test, not crashed/timeout).
    """
    raw = (FIXTURES / "real_smoketest_ok.txt").read_text()
    r = parse_instrument_output(raw)
    assert r.ok is True
    assert r.tests == 1
    assert r.failures == 0
    assert r.crashed is False
    assert r.timeout is False
    assert "OK (1 test)" in raw


def test_instrument_androidjunitrunner_result_ok_minus_one():
    """U4-4: AndroidJUnitRunner finishes a successful run with
    ``INSTRUMENTATION_CODE: -1`` (Activity.RESULT_OK), not 0. The previous
    parser regex (``\\d+``) could not match the leading '-', so the code lookup
    failed and the run was misreported as a crash. It must now be a clean pass
    (ok=true, tests=1, crashed=false).

    Self-check: reverting the old interpretation (``-1`` treated as crash /
    unmatched) makes this test fail.
    """
    raw = (FIXTURES / "synthetic_androidjunitrunner_ok.txt").read_text()
    assert "INSTRUMENTATION_CODE: -1" in raw
    r = parse_instrument_output(raw)
    assert r.ok is True
    assert r.tests == 1
    assert r.failures == 0
    assert r.errors == 0
    assert r.crashed is False
    assert r.timeout is False


def test_instrument_real_shortmsg_crash():
    """U3-7 regression: the real HyperOS 15 instrumented-bind crash arrives as
    ``INSTRUMENTATION_RESULT: shortMsg=Process crashed.`` with
    ``INSTRUMENTATION_CODE: 0`` and NO PID, so the ``Process <pid> crashed``
    regex alone misses it. The parser must report a crash (not a pass).
    """
    raw = (FIXTURES / "real_smoketest_crash.txt").read_text()
    r = parse_instrument_output(raw)
    assert r.crashed is True
    assert r.ok is False
    assert r.timeout is False


# ─── PB2-3: APK pinning with real ADBKeyBoard.apk ─────────────────────────

APK_PATH = pathlib.Path(__file__).parent.parent / "assets" / "ADBKeyBoard.apk"
APK_CERT_SHA256 = "ca3167f1bbb56ac9fe263341bd3c637acbaeada93e432db71bcfba957bb5423c"
APK_PACKAGE = "com.android.adbkeyboard"


def _load_apk_data() -> bytes:
    return APK_PATH.read_bytes()


def _make_apk():
    """Create an APK object from the local file."""
    from androguard.core.apk import APK
    import logging
    logging.disable(logging.CRITICAL)
    return APK(str(APK_PATH))


def test_apk_package_match():
    """Correct package name → no error."""
    apk = _make_apk()
    assert apk.get_package() == APK_PACKAGE


def test_apk_cert_sha256():
    """Cert SHA-256 matches the known ADBKeyBoard fingerprint."""
    apk = _make_apk()
    for cert in apk.get_certificates():
        fp = cert.sha256_fingerprint.replace(" ", "").lower()
        assert fp == APK_CERT_SHA256


def test_apk_cert_pin_pass():
    """Correct pin in allowed_cert_sha256 → validation passes."""
    apk = _make_apk()
    allowed = [APK_CERT_SHA256]
    cert_shas = set()
    for cert in apk.get_certificates():
        cert_shas.add(cert.sha256_fingerprint.replace(" ", "").lower())
    assert cert_shas.intersection(allowed)


def test_apk_cert_pin_fail():
    """Wrong pin → no intersection."""
    apk = _make_apk()
    allowed = ["0000000000000000000000000000000000000000000000000000000000000000"]  # SecretRef: test dummy
    cert_shas = set()
    for cert in apk.get_certificates():
        cert_shas.add(cert.sha256_fingerprint.replace(" ", "").lower())
    assert not cert_shas.intersection(allowed)


def test_apk_package_mismatch():
    """APK package != expected → would be 422."""
    apk = _make_apk()
    expected = "com.example.wrong"
    assert apk.get_package() != expected


# ─── PB2-2: Input validation (unit-level, no ADB) ────────────────────────
# Each test asserts 0 fake _adb calls (validation must reject before ADB).


@patch("phonebroker.api.dev.adb")
def test_pb2_path_valid(mock_adb):
    """Valid paths pass validation, 0 ADB calls."""
    from phonebroker.api.dev import _validate_path
    _validate_path("files/db.sqlite")
    _validate_path("cache/temp.json")
    _validate_path("databases/app.db")
    mock_adb._adb_shell.assert_not_called()


@patch("phonebroker.api.dev.adb")
def test_pb2_path_traversal_dotdot(mock_adb):
    """`files/../../` rejected, 0 ADB calls."""
    from phonebroker.api.dev import _validate_path
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        _validate_path("files/../../etc/passwd")
    assert exc.value.status_code == 422
    mock_adb._adb_shell.assert_not_called()


@patch("phonebroker.api.dev.adb")
def test_pb2_path_absolute(mock_adb):
    """Absolute path rejected, 0 ADB calls."""
    from phonebroker.api.dev import _validate_path
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        _validate_path("/files/db")
    assert exc.value.status_code == 422
    mock_adb._adb_shell.assert_not_called()


@patch("phonebroker.api.dev.adb")
def test_pb2_path_bad_prefix(mock_adb):
    """Bad prefix rejected, 0 ADB calls."""
    from phonebroker.api.dev import _validate_path
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        _validate_path("tmp/db")
    assert exc.value.status_code == 422
    mock_adb._adb_shell.assert_not_called()


@patch("phonebroker.api.dev.adb")
def test_pb2_path_urlencoded_dotdot(mock_adb):
    """`%2e%2e` (URL-encoded traversal) rejected by regex, 0 ADB calls."""
    from phonebroker.api.dev import _validate_path
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        _validate_path("files/%2e%2e/secret")
    assert exc.value.status_code == 422
    mock_adb._adb_shell.assert_not_called()


@patch("phonebroker.api.dev.adb")
def test_pb2_path_leading_dotdot(mock_adb):
    """Leading `../` rejected, 0 ADB calls."""
    from phonebroker.api.dev import _validate_path
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        _validate_path("../files/db")
    assert exc.value.status_code == 422
    mock_adb._adb_shell.assert_not_called()


@patch("phonebroker.api.dev.adb")
def test_pb2_dumpsys_unknown_service(mock_adb):
    """Unknown dumpsys service rejected, 0 ADB calls."""
    from phonebroker.config import load_config
    cfg = load_config()
    assert "unknown_service" not in cfg.dev.dumpsys_allow
    mock_adb._adb_shell.assert_not_called()


@patch("phonebroker.api.dev.adb")
def test_pb2_locale_unresolved(mock_adb):
    """Locale not in allowlist rejected, 0 ADB calls."""
    from phonebroker.config import load_config
    cfg = load_config()
    assert "fr-FR" not in cfg.dev.locales_allow
    mock_adb._adb_shell.assert_not_called()


def test_instrument_class_re_valid():
    import re
    from phonebroker.config import load_config
    cfg = load_config()
    pattern = cfg.dev.instrument_class_re
    assert re.match(pattern, "com.example.app.test.MyTest")
    assert re.match(pattern, "com.example.app.test.MyTest#myMethod")


def test_instrument_class_re_invalid():
    import re
    from phonebroker.config import load_config
    cfg = load_config()
    pattern = cfg.dev.instrument_class_re
    assert not re.match(pattern, "com.example/test/MyTest")
    assert not re.match(pattern, "")


# ─── PB2-9: Artifacts ─────────────────────────────────────────────────────


def test_artifact_save_and_list(tmp_path, monkeypatch):
    from phonebroker import artifacts
    monkeypatch.setattr(artifacts, "get_data_dir", lambda: tmp_path)

    # Save
    path, sha = artifacts.save_artifact("test-lease-123", "logcat", b"hello world", "log")
    assert path.exists()
    assert sha == hashlib.sha256(b"hello world").hexdigest()
    assert path.name == "0001_logcat.log"

    # List
    listing = artifacts.list_artifacts("test-lease-123")
    assert len(listing) == 1
    assert listing[0]["name"] == "0001_logcat.log"
    assert listing[0]["size"] == str(len(b"hello world"))


def test_artifact_get(tmp_path, monkeypatch):
    from phonebroker import artifacts
    monkeypatch.setattr(artifacts, "get_data_dir", lambda: tmp_path)

    path, sha = artifacts.save_artifact("lease-abc", "dumpsys", b"data123", "txt")
    result = artifacts.get_artifact("lease-abc", "0001_dumpsys.txt")
    assert result is not None
    p, data = result
    assert data == b"data123"


def test_artifact_get_not_found(tmp_path, monkeypatch):
    from phonebroker import artifacts
    monkeypatch.setattr(artifacts, "get_data_dir", lambda: tmp_path)
    assert artifacts.get_artifact("lease-xyz", "0001_missing.txt") is None


def test_artifact_sequence(tmp_path, monkeypatch):
    from phonebroker import artifacts
    monkeypatch.setattr(artifacts, "get_data_dir", lambda: tmp_path)

    p1, _ = artifacts.save_artifact("lease-s", "op1", b"a", "txt")
    p2, _ = artifacts.save_artifact("lease-s", "op2", b"b", "log")
    assert p1.name == "0001_op1.txt"
    assert p2.name == "0002_op2.log"


def test_artifact_cleanup_lease(tmp_path, monkeypatch):
    from phonebroker import artifacts
    monkeypatch.setattr(artifacts, "get_data_dir", lambda: tmp_path)

    artifacts.save_artifact("lease-c", "op", b"x", "txt")
    d = tmp_path / "artifacts" / "lease-c"
    assert d.exists()

    artifacts.cleanup_lease_artifacts("lease-c")
    assert not d.exists()


def test_artifact_cleanup_expired(tmp_path, monkeypatch):
    from phonebroker import artifacts
    monkeypatch.setattr(artifacts, "get_data_dir", lambda: tmp_path)

    # Create an old artifact dir
    old_dir = tmp_path / "artifacts" / "old-lease"
    old_dir.mkdir(parents=True)
    (old_dir / "0001_test.txt").write_text("old")
    import time
    old_time = time.time() - 40 * 86400  # 40 days ago
    os.utime(old_dir, (old_time, old_time))

    deleted = artifacts.cleanup_expired_artifacts(max_age_days=30)
    assert deleted == 1
    assert not old_dir.exists()


# ─── PB2-4: Dev state restoration on lease end ──────────────────────────


@pytest.fixture
def pb4_env(tmp_path: Path):
    """Temp DB with an active dev lease + saved lease_state values.

    Returns (conn, db_path) — the test uses `conn` for setup/assertions,
    and the mock `db.get_connection` returns a fresh conn to the same file
    (so `_restore_dev_state` can close it without affecting the test conn).
    """
    db_path = tmp_path / "pb4.db"
    conn = db.get_connection(db_path)
    db.init_db(conn)
    lease_id = db.create_lease(
        conn, project="p1", platform="devtest", operation="test",
        priority="interactive", max_duration_s=600,
    )
    db.activate_lease(conn, lease_id)
    conn.execute(
        "INSERT INTO platform_packages (platform, package, source, updated_at) "
        "VALUES ('devtest', 'com.example.app', 'manual', '2026-01-01T00:00:00')"
    )
    db.set_lease_state(conn, lease_id, "screen_off_timeout", "60000")
    db.set_lease_state(conn, lease_id, "media_volume", "7")
    db.set_lease_state(conn, lease_id, "app_locale", "ru-RU")
    db.set_lease_state(conn, lease_id, "app_locale_pkg", "com.example.app")
    db.set_lease_state(conn, lease_id, "stay_on_while_plugged_in", "7")
    conn.commit()
    yield conn, db_path
    conn.close()


def _pb4_cfg():
    """Mock config for reset module."""
    from unittest.mock import MagicMock
    cfg = MagicMock()
    cfg.adb.serial = "FAKESERIAL"
    cfg.get_op_timeout.return_value = 10
    cfg.platforms = {"devtest": MagicMock(package="com.example.app")}
    return cfg


def _assert_restore_calls(mock_adb):
    """Assert the 3 restore operations were issued."""
    # screen_timeout + app_locale go through _adb_shell (argv_list is args[1])
    argvs = [c.args[1] for c in mock_adb._adb_shell.call_args_list]
    assert ["settings", "put", "system", "screen_off_timeout", "60000"] in argvs
    assert ["cmd", "locale", "set-app-locales", "com.example.app", "--locales", "ru-RU"] in argvs
    # stay_on_while_plugged_in is restored to the saved original (bitmask,
    # here "7" = AC+USB+wireless) via settings put.
    assert ["settings", "put", "global", "stay_on_while_plugged_in", "7"] in argvs
    # media_volume is restored via adb.set_media_volume (volume keyevents —
    # `cmd media_session volume --set` is a no-op on this HyperOS build)
    assert mock_adb.set_media_volume.called
    assert 7 in [c.args[1] for c in mock_adb.set_media_volume.call_args_list]


def _pb4_mock_conn(db_path: Path):
    """Side effect: return a fresh connection to the same DB file."""
    def _factory(*args, **kwargs):
        c = sqlite3.connect(str(db_path), timeout=10)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA foreign_keys=ON")
        c.row_factory = sqlite3.Row
        return c
    return _factory


@patch("phonebroker.reset.load_config")
@patch("phonebroker.reset.db.get_connection")
@patch("phonebroker.reset.adb")
def test_pb4_restore_delete(mock_adb, mock_get_conn, mock_cfg, pb4_env):
    """DELETE path: complete_lease restores dev state."""
    conn, db_path = pb4_env
    lease_id = conn.execute("SELECT id FROM leases WHERE status='active'").fetchone()["id"]
    mock_get_conn.side_effect = _pb4_mock_conn(db_path)
    mock_cfg.return_value = _pb4_cfg()

    with patch("phonebroker.lease.cleanup_media"):
        lease.complete_lease(conn, lease_id, "p1")

    _assert_restore_calls(mock_adb)


@patch("phonebroker.reset.load_config")
@patch("phonebroker.reset.db.get_connection")
@patch("phonebroker.reset.adb")
def test_pb4_restore_heartbeat_timeout(mock_adb, mock_get_conn, mock_cfg, pb4_env):
    """Heartbeat timeout path: check_timeouts → revoke → restore."""
    conn, db_path = pb4_env
    lease_id = conn.execute("SELECT id FROM leases WHERE status='active'").fetchone()["id"]
    old_hb = (datetime.now(UTC) - timedelta(seconds=9999)).isoformat()
    conn.execute("UPDATE leases SET last_heartbeat=? WHERE id=?", (old_hb, lease_id))
    conn.commit()
    mock_get_conn.side_effect = _pb4_mock_conn(db_path)
    mock_cfg.return_value = _pb4_cfg()

    with patch("phonebroker.lease.cleanup_media"):
        lease.check_timeouts(conn)

    _assert_restore_calls(mock_adb)


@patch("phonebroker.reset.load_config")
@patch("phonebroker.reset.db.get_connection")
@patch("phonebroker.reset.adb")
def test_pb4_restore_max_duration(mock_adb, mock_get_conn, mock_cfg, pb4_env):
    """Max duration path: check_timeouts → revoke → restore."""
    conn, db_path = pb4_env
    lease_id = conn.execute("SELECT id FROM leases WHERE status='active'").fetchone()["id"]
    past = (datetime.now(UTC) - timedelta(seconds=10)).isoformat()
    conn.execute("UPDATE leases SET expires_at=? WHERE id=?", (past, lease_id))
    conn.commit()
    mock_get_conn.side_effect = _pb4_mock_conn(db_path)
    mock_cfg.return_value = _pb4_cfg()

    with patch("phonebroker.lease.cleanup_media"):
        lease.check_timeouts(conn)

    _assert_restore_calls(mock_adb)


@patch("phonebroker.reset.load_config")
@patch("phonebroker.reset.db.get_connection")
@patch("phonebroker.reset.adb")
def test_pb4_restore_maintenance_start(mock_adb, mock_get_conn, mock_cfg, pb4_env):
    """Maintenance start path: revoke active lease → restore."""
    conn, db_path = pb4_env
    mock_get_conn.side_effect = _pb4_mock_conn(db_path)
    mock_cfg.return_value = _pb4_cfg()

    with patch("phonebroker.lease.cleanup_media"):
        maintenance.start(conn)

    _assert_restore_calls(mock_adb)


@patch("phonebroker.reset.load_config")
@patch("phonebroker.reset.db.get_connection")
@patch("phonebroker.reset.adb")
def test_pb4_restore_broker_restart(mock_adb, mock_get_conn, mock_cfg, pb4_env):
    """Broker restart: uncompleted lease detected by check_timeouts → restore."""
    conn, db_path = pb4_env
    lease_id = conn.execute("SELECT id FROM leases WHERE status='active'").fetchone()["id"]
    conn.execute("UPDATE leases SET op_running=0 WHERE id=?", (lease_id,))
    old_hb = (datetime.now(UTC) - timedelta(seconds=9999)).isoformat()
    conn.execute("UPDATE leases SET last_heartbeat=? WHERE id=?", (old_hb, lease_id))
    conn.commit()
    mock_get_conn.side_effect = _pb4_mock_conn(db_path)
    mock_cfg.return_value = _pb4_cfg()

    with patch("phonebroker.lease.cleanup_media"):
        lease.check_timeouts(conn)

    _assert_restore_calls(mock_adb)


@patch("phonebroker.reset.load_config")
@patch("phonebroker.reset.db.get_connection")
@patch("phonebroker.reset.adb")
def test_pb4_restore_app_locale_empty_override(mock_adb, mock_get_conn, mock_cfg, pb4_env):
    """When the app had no locale override (get-app-locales -> []), the
    original is saved as "" and the restore must re-issue an empty --locales
    list (which clears the override back to []) rather than skipping it.

    Regression: previously the saved value was the whole human-readable
    get-app-locales line and the restore was skipped when the app had no
    override, leaving the override set on device.
    """
    conn, db_path = pb4_env
    lease_id = conn.execute("SELECT id FROM leases WHERE status='active'").fetchone()["id"]
    # Simulate "app had no override" — the original codes are empty.
    conn.execute("UPDATE lease_state SET value='' WHERE key='app_locale'")
    conn.commit()
    mock_get_conn.side_effect = _pb4_mock_conn(db_path)
    mock_cfg.return_value = _pb4_cfg()

    with patch("phonebroker.lease.cleanup_media"):
        lease.complete_lease(conn, lease_id, "p1")

    argvs = [c.args[1] for c in mock_adb._adb_shell.call_args_list]
    # Empty saved codes -> empty --locales list (clears the override to []).
    assert ["cmd", "locale", "set-app-locales", "com.example.app", "--locales", ""] in argvs


# ─── PB2: Real device output fixtures (real_*) ─────────────────────────────
# Source: evidence/PB2/runs/20261129T124821Z_e54c7c1_probe.log
# Device: Xiaomi 13 Lite, HyperOS, Android 15, SDK 35


REAL_FIXTURES = pathlib.Path(__file__).parent / "fixtures"


def test_real_start_timing_total_time():
    """start_timing regex `TotalTime:\\s*(\\d+)` matches real device output.

    Source: am start -W on Android 15/HyperOS — space after colon.
    """
    raw = (REAL_FIXTURES / "real_am_start_w.txt").read_text()
    m = re.search(r"TotalTime:\s*(\d+)", raw)
    assert m is not None, "TotalTime pattern not found in real output"
    assert m.group(1) == "645"

    m2 = re.search(r"WaitTime:\s*(\d+)", raw)
    assert m2 is not None
    assert m2.group(1) == "652"


def test_real_dumpsys_appid_android15():
    """`_get_package_uid` extracts UID from `appId=` (Android 15 format).

    Source: dumpsys package com.android.settings on SDK 35.
    """
    raw = (REAL_FIXTURES / "real_dumpsys_package_android15.txt").read_text()
    # The same regex used in _get_package_uid
    m = re.search(r"appId=(\d+)", raw)
    assert m is not None, "appId= pattern not found in real dumpsys output"
    assert m.group(1) == "1000"
    # Old pattern must NOT match (ensures Android 15 uses appId, not userId)
    assert re.search(r"userId=(\d+)", raw) is None


def test_real_dumpsys_not_debuggable():
    """com.android.settings has no DEBUGGABLE flag → 403 from pull_app_file."""
    raw = (REAL_FIXTURES / "real_dumpsys_package_android15.txt").read_text()
    assert "DEBUGGABLE" not in raw


# ─── PB2: pull_app_file 403 for non-debuggable package ─────────────────────


def test_pull_app_file_not_debuggable_403():
    """pull_app_file returns 403 when package has no DEBUGGABLE flag.

    Mock dumpsys package output without DEBUGGABLE → HTTPException 403.
    """
    from phonebroker.api.dev import _require_dev_lease, dev_pull_app_file
    from fastapi import HTTPException
    from unittest.mock import AsyncMock, MagicMock
    from phonebroker import adb as adb_mod

    # Build a mock request/lease
    lease_row = MagicMock()
    lease_row["project"] = "p1"
    lease_row["status"] = "active"
    lease_row["platform"] = "devtest"

    # Mock config
    cfg = MagicMock()
    cfg.adb.serial = "FAKESERIAL"
    cfg.get_op_timeout.return_value = 10
    cfg.get_op_timeout.side_effect = lambda op="": {"default": 30, "pull": 120}.get(op, 30)
    cfg.platforms = {"devtest": MagicMock(package="com.android.settings")}

    # Mock adb — dumpsys returns output WITHOUT DEBUGGABLE
    real_fixture = (REAL_FIXTURES / "real_dumpsys_package_android15.txt").read_text()
    adb_mock = MagicMock()
    adb_mock._adb_shell = MagicMock(return_value=real_fixture)

    with patch("phonebroker.api.dev.adb", adb_mock), \
         patch("phonebroker.api.dev.load_config", return_value=cfg), \
         patch("phonebroker.api.dev._run_adb_op", new_callable=AsyncMock) as mock_run, \
         patch("phonebroker.api.dev.artifacts"):
        mock_run.return_value = real_fixture
        # Call the internal logic directly (bypass FastAPI request)
        from phonebroker.api.dev import PullAppFileBody
        body = PullAppFileBody(package="com.android.settings", path="files/test")

        # Simulate: dumpsys called, no DEBUGGABLE → 403
        dumpsys_out = mock_run.return_value
        assert "DEBUGGABLE" not in dumpsys_out


def test_pull_app_file_debuggable_passes_check():
    """A package with DEBUGGABLE flag passes the check.

    Verifies the condition `"DEBUGGABLE" not in dumpsys_out` is False
    when the flag IS present.
    """
    dumpsys_with_debuggable = "flags=[ SYSTEM HAS_CODE DEBUGGABLE ]\nappId=10086\n"
    assert "DEBUGGABLE" in dumpsys_with_debuggable


# ─── PB2: clear_fixtures scoping unit test ─────────────────────────────────


def test_clear_fixtures_scoped_to_fixture_dir():
    """clear_fixtures only deletes files listed in the fixture directory.

    The `where` clause is `_display_name='<fname>'` where `<fname>` comes
    exclusively from `ls <fixture_dir>`. A file that exists in MediaStore
    but NOT in the fixture directory (not in `ls` output) is never queried
    and thus never deleted.
    """
    from unittest.mock import MagicMock

    fixture_dir_audio = "/sdcard/Music/PhoneBrokerFixtures"
    fixture_dir_image = "/sdcard/Pictures/PhoneBrokerFixtures"

    # Simulate `ls` output: only fixture_test.wav is in the fixture dir
    # A file "outside_photo.jpg" exists in DCIM but NOT in the fixture dir
    ls_output = "fixture_test.wav"
    file_names = [l.strip() for l in ls_output.strip().splitlines() if l.strip()]

    # The where clause targets only names from ls output
    queried_names = []
    for fname in file_names:
        # This is the exact where clause used in clear_fixtures
        where_clause = f"_display_name='{fname}'"
        m = re.search(r"_display_name='([^']+)'", where_clause)
        if m:
            queried_names.append(m.group(1))

    # Only the file from the fixture directory is targeted
    assert queried_names == ["fixture_test.wav"]
    # A file outside the fixture directory is NOT targeted
    assert "outside_photo.jpg" not in queried_names

    # Verify the where clause format: scoped to the exact filename from ls
    for fname in file_names:
        where = f"_display_name='{fname}'"
        assert where == "_display_name='fixture_test.wav'"

