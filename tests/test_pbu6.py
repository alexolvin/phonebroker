"""PBU6: acceptance pre-flight guard — never let the suite touch a package
owned by a REAL (non-acceptance_*) client.

Covers the PBU5 regression where acceptance clobbered `dev_packages`
ownership that belonged to the real client `client_b`.
"""
import importlib.util
import sqlite3
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _guard():
    """Load scripts/preflight_dev_guard.py without needing androguard (the
    pure function find_real_client_conflicts is what's under test)."""
    spec = importlib.util.spec_from_file_location(
        "preflight_dev_guard", SCRIPTS / "preflight_dev_guard.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def db_path(tmp_path):
    p = tmp_path / "phonebroker.db"
    conn = sqlite3.connect(p)
    conn.execute(
        "CREATE TABLE dev_packages ("
        "package TEXT PRIMARY KEY, client TEXT NOT NULL, kind TEXT NOT NULL,"
        " target_package TEXT, instrumentation TEXT, apk_sha256 TEXT,"
        " cert_sha256 TEXT, version_code INTEGER, installed_at TEXT NOT NULL,"
        " lease_id TEXT)"
    )
    conn.commit()
    conn.close()
    return str(p)


def _insert(db_path, package, client, kind="app"):
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT OR REPLACE INTO dev_packages (package, client, kind, installed_at) "
        "VALUES (?, ?, ?, 'now')", (package, client, kind))
    conn.commit()
    conn.close()


def test_real_client_owner_is_conflict(db_path):
    g = _guard()
    _insert(db_path, "io.github.example.client_b.debug", "client_b")
    conflicts = g.find_real_client_conflicts(
        db_path, ["io.github.example.client_b.debug", "com.android.adbkeyboard"])
    assert ("io.github.example.client_b.debug", "client_b") in conflicts


def test_acceptance_owner_is_not_conflict(db_path):
    g = _guard()
    # A leftover temp-client ownership from a previous run is fine (self-healing).
    _insert(db_path, "io.github.example.client_b.debug", "acceptance_a")
    _insert(db_path, "com.android.adbkeyboard", "acceptance_b", kind="test")
    conflicts = g.find_real_client_conflicts(
        db_path, ["io.github.example.client_b.debug", "com.android.adbkeyboard"])
    assert conflicts == []


def test_absent_package_is_not_conflict(db_path):
    g = _guard()
    conflicts = g.find_real_client_conflicts(
        db_path, ["io.github.example.client_b.debug", "com.android.adbkeyboard"])
    assert conflicts == []


def test_multiple_watched_packages(db_path):
    g = _guard()
    _insert(db_path, "com.android.adbkeyboard", "client_a")  # real client
    _insert(db_path, "io.github.example.client_b.debug", "acceptance_a")
    conflicts = g.find_real_client_conflicts(
        db_path, ["io.github.example.client_b.debug", "com.android.adbkeyboard"])
    # Only the real-client-owned package is reported.
    assert conflicts == [("com.android.adbkeyboard", "client_a")]


def test_empty_package_list(db_path):
    g = _guard()
    assert g.find_real_client_conflicts(db_path, []) == []
