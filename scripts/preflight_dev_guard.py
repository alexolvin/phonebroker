#!/usr/bin/env python3
"""PBU6 pre-flight guard for the acceptance suite.

Refuse to run (STOP, deleting nothing) if a package the acceptance suite would
touch is already owned in `dev_packages` by a REAL (non-`acceptance_*`) client.
The suite would otherwise `uninstall`/`install`/`DELETE` that ownership row and
silently break a real client (the PBU5 regression: real client `client_b` lost
its packages when acceptance clobbered `dev_packages`).

Watched packages:
  * the PB_DEV_APK / PB_DEV_TEST_APK fixture package(s) — read from the APK
    manifests (androguard); and
  * com.android.adbkeyboard — T21/T22 uninstall and reinstall it.

Usage (root, from run_all.sh):
    python3 scripts/preflight_dev_guard.py [--apk PATH ...] [--db PATH]

Import (tests):
    from preflight_dev_guard import find_real_client_conflicts
"""
import argparse
import logging
import sqlite3
import sys

ADB_KEYBOARD = "com.android.adbkeyboard"
ACCEPTANCE_PREFIX = "acceptance_"
DEFAULT_DB = "/var/lib/phonebroker/phonebroker.db"


def find_real_client_conflicts(db_path, packages):
    """Return [(package, client), ...] for `packages` whose owner in
    dev_packages is a REAL client (client does not start with
    'acceptance_'). Empty list means no conflict."""
    if not packages:
        return []
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        placeholders = ",".join("?" * len(packages))
        rows = conn.execute(
            f"SELECT package, client FROM dev_packages "
            f"WHERE package IN ({placeholders})",
            list(packages),
        ).fetchall()
    finally:
        conn.close()
    return [(r["package"], r["client"]) for r in rows
            if not (r["client"] or "").startswith(ACCEPTANCE_PREFIX)]


def apk_packages(apk_paths):
    """Package names from APK manifests (androguard). Raises on failure."""
    try:
        from loguru import logger  # androguard logs through loguru
        logger.disable("androguard")
    except Exception:
        logging.getLogger("androguard").setLevel(logging.CRITICAL)
    from androguard.core.apk import APK
    pkgs = []
    for p in apk_paths:
        try:
            pkgs.append(APK(p).get_package())
        except Exception as e:  # noqa: BLE001 - surface a clear STOP message
            raise SystemExit(f"ERROR: cannot read package from APK {p}: {e}")
    return pkgs


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apk", action="append", default=[],
                    help="fixture APK path (repeatable)")
    ap.add_argument("--db", default=DEFAULT_DB,
                    help=f"phonebroker DB path (default {DEFAULT_DB})")
    a = ap.parse_args(argv)

    watched = apk_packages(a.apk) + [ADB_KEYBOARD]
    conflicts = find_real_client_conflicts(a.db, watched)
    if conflicts:
        print("PBU6 pre-flight STOP: a REAL client owns a package this suite would touch:",
              file=sys.stderr)
        for pkg, client in conflicts:
            print(f"  dev_packages package={pkg} owned by client='{client}' (not acceptance_*)",
                  file=sys.stderr)
        print("  Acceptance will NOT run and will NOT delete this ownership. "
              "Free the device (uninstall the package) or run acceptance with the "
              "package owned by an acceptance_* client, then re-run.", file=sys.stderr)
        return 1
    print(f"  OK: no real-client ownership for watched packages: {sorted(set(watched))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
