"""Package synchronization: detect installed platform apps, track availability.

Sync is triggered on every maintenance end. Results stored in SQLite.
/etc/phonebroker/broker.yaml is read-only for the broker (keywords, limits,
manual bindings). Manual binding has priority over auto-binding.
"""

import logging
import sqlite3
import subprocess

from phonebroker import adb, db
from phonebroker.config import load_config

logger = logging.getLogger("phonebroker.packages")


def _version_name(package: str, available: bool) -> str | None:
    """Fetch the versionName of a package, or None if unavailable/failed."""
    if not available:
        return None
    try:
        return adb.get_package_version(package)
    except (adb.ADBError, subprocess.TimeoutExpired):
        logger.warning("Failed to read versionName for %s", package)
        return None


def _pm_list(serial: str, *extra: str) -> list[str]:
    """Run ``pm list packages --user 0`` with optional filters.

    Scoped to User 0 (the automation user): the device has a second XSpace
    user (999), and the unscoped list does not reflect User 0's state.
    """
    result = adb._adb(
        serial, "shell", "pm", "list", "packages", "--user", "0", *extra,
        timeout_s=load_config().get_op_timeout(),
    )
    return sorted(
        line.replace("package:", "").strip()
        for line in result.stdout.splitlines()
        if line.strip()
    )


def list_all_packages() -> list[str]:
    """All installed packages (system + third-party)."""
    cfg = load_config()
    return _pm_list(cfg.adb.serial)


def list_third_party_packages() -> list[str]:
    """Third-party packages only (-3 flag)."""
    cfg = load_config()
    return _pm_list(cfg.adb.serial, "-3")


def sync_packages(conn: sqlite3.Connection) -> dict:
    """Run full package sync. Returns result dict.

    Returns:
        {
            "bound": ["platform → package", ...],
            "unavailable": ["platform", ...],
            "unassigned": ["com.example.app", ...],
            "changed": bool,
        }
    """
    try:
        all_packages = list_all_packages()
        third_party = list_third_party_packages()
    except (adb.ADBError, Exception) as e:
        logger.warning("Package sync failed (ADB unavailable): %s", e)
        return {"bound": [], "unavailable": [], "unassigned": [], "changed": False}

    installed_set = set(all_packages)
    cfg = load_config()

    # PB-U: exclude dev-owned packages from marketplace keyword matching
    dev_pkgs = db.get_dev_package_names(conn)

    bound: list[str] = []
    unavailable: list[str] = []
    bound_packages: set[str] = set()

    for platform, pcfg in cfg.platforms.items():
        manual_pkg = pcfg.package
        existing = db.get_platform_package(conn, platform)

        if manual_pkg:
            # Manual binding (from /etc config) — priority
            available = manual_pkg in installed_set
            db.upsert_platform_package(
                conn,
                platform=platform,
                package=manual_pkg,
                source="manual",
                available=available,
                version_name=_version_name(manual_pkg, available),
            )
            bound_packages.add(manual_pkg)
            if not available:
                unavailable.append(platform)
        elif existing:
            # Existing auto-binding — check if still installed
            available = existing["package"] in installed_set
            db.upsert_platform_package(
                conn,
                platform=platform,
                package=existing["package"],
                source="auto",
                available=available,
                version_name=_version_name(existing["package"], available),
            )
            bound_packages.add(existing["package"])
            if not available:
                unavailable.append(platform)
        else:
            # No binding — try keyword match (exclude dev-owned packages)
            keywords = pcfg.keywords
            matched = None
            if keywords:
                for pkg in third_party:
                    if pkg in dev_pkgs:
                        continue
                    pkg_lower = pkg.lower()
                    if any(kw in pkg_lower for kw in keywords):
                        matched = pkg
                        break
            if matched:
                db.upsert_platform_package(
                    conn,
                    platform=platform,
                    package=matched,
                    source="auto",
                    available=True,
                    version_name=_version_name(matched, True),
                )
                bound_packages.add(matched)
                bound.append(f"{platform} \u2192 {matched}")

    # Unassigned: third-party packages not bound to any platform
    unassigned = sorted(p for p in third_party if p not in bound_packages)
    db.set_unassigned_packages(conn, unassigned)

    conn.commit()

    changed = bool(bound or unavailable or unassigned)
    return {
        "bound": bound,
        "unavailable": unavailable,
        "unassigned": unassigned,
        "changed": changed,
    }


def get_platform_status(conn: sqlite3.Connection) -> list[dict]:
    """Return platform status for /health endpoint."""
    cfg = load_config()
    result = []
    for platform, pcfg in cfg.platforms.items():
        eff = db.get_effective_package(conn, platform=platform, manual_package=pcfg.package)
        if eff:
            pkg, available = eff
            row = db.get_platform_package(conn, platform)
            version_name = row["version_name"] if row else None
            result.append(
                {
                    "platform": platform,
                    "package": pkg,
                    "available": available,
                    "version_name": version_name,
                }
            )
        else:
            result.append(
                {"platform": platform, "package": "", "available": False, "version_name": None}
            )
    return result
