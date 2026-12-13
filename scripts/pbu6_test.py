#!/usr/bin/env python3
"""PBU6 test (like PB1-7): the acceptance pre-flight guard must STOP (no
deletion) when a watched package is owned by a REAL (non-acceptance_*) client,
and pass when it is owned by an acceptance_* client or absent.

Run as: sudo make pbu6-test
"""
import importlib.util
import pathlib
import sqlite3
import subprocess
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
GUARD = REPO / "scripts" / "preflight_dev_guard.py"
ADB_KEYBOARD = "com.android.adbkeyboard"
FIXTURE = REPO / "tests" / "fixtures" / "apk" / "app-debug.apk"

# The guard imports androguard lazily only for the --apk path; run it with the
# repo venv (which has androguard) so the fixture-APK sub-check works.
GUARD_PY = str(REPO / ".venv" / "bin" / "python3")
if not (REPO / ".venv" / "bin" / "python3").exists():
    GUARD_PY = sys.executable


def run_guard(db, extra_args):
    return subprocess.run(
        [GUARD_PY, str(GUARD), "--db", db] + extra_args,
        capture_output=True, text=True)


def make_db(td):
    db = str(pathlib.Path(td) / "phonebroker.db")
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE dev_packages ("
        "package TEXT PRIMARY KEY, client TEXT NOT NULL, kind TEXT NOT NULL,"
        " target_package TEXT, instrumentation TEXT, apk_sha256 TEXT,"
        " cert_sha256 TEXT, version_code INTEGER, installed_at TEXT NOT NULL,"
        " lease_id TEXT)")
    conn.commit()
    conn.close()
    return db, sqlite3


def set_owner(db, package, client, kind="app"):
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT OR REPLACE INTO dev_packages (package, client, kind, installed_at)"
        " VALUES (?, ?, ?, 'now')", (package, client, kind))
    conn.commit()
    conn.close()


def main():
    print("=== PBU6 test: pre-flight guard (real-client ownership) ===\n")
    with tempfile.TemporaryDirectory() as td:
        db, _ = make_db(td)

        # [1] ADBKeyBoard owned by a REAL client -> guard must STOP (exit 1).
        set_owner(db, ADB_KEYBOARD, "client_b")
        r = run_guard(db, [])
        print(f"[1] ADBKeyBoard owned by 'client_b' -> guard exit={r.returncode}")
        assert r.returncode == 1, f"expected exit 1, got {r.returncode}"
        assert "client_b" in (r.stdout + r.stderr), "owner not named in STOP message"
        print("    ✓ STOP (exit 1), owner 'client_b' named; nothing deleted")

        # [2] Same package owned by an acceptance_* client -> guard passes.
        set_owner(db, ADB_KEYBOARD, "acceptance_a")
        r2 = run_guard(db, [])
        print(f"\n[2] ADBKeyBoard owned by 'acceptance_a' -> guard exit={r2.returncode}")
        assert r2.returncode == 0, f"expected exit 0, got {r2.returncode}"
        print("    ✓ OK (exit 0)")

        # [3] Absent package -> guard passes.
        conn = sqlite3.connect(db)
        conn.execute("DELETE FROM dev_packages")
        conn.commit()
        conn.close()
        r3 = run_guard(db, [])
        print(f"\n[3] package absent -> guard exit={r3.returncode}")
        assert r3.returncode == 0, f"expected exit 0, got {r3.returncode}"
        print("    ✓ OK (exit 0)")

        # [4] (only if the fixture APK is present) PB_DEV_APK package owned by a
        #     real client -> guard must STOP.
        if FIXTURE.exists():
            set_owner(db, "io.github.example.client_b.debug", "client_b")
            r4 = run_guard(db, ["--apk", str(FIXTURE)])
            print(f"\n[4] PB_DEV_APK pkg owned by 'client_b' -> guard exit={r4.returncode}")
            assert r4.returncode == 1, f"expected exit 1, got {r4.returncode}"
            assert "client_b" in (r4.stdout + r4.stderr)
            print("    ✓ STOP (exit 1) for a real client owning the fixture package")
        else:
            print(f"\n[4] fixture APK not present ({FIXTURE}); skipped fixture-APK sub-check")

    print("\n=== PBU6 PASS ===")


if __name__ == "__main__":
    main()
