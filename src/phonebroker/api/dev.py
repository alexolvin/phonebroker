"""Dev-operations router: /lease/{id}/dev/...

All operations require an active lease on a dev platform.
Non-dev platforms get 403. Unknown leases get 404. Inactive leases get 409.
All operations log to the journal. Artifacts stored in {data_dir}/artifacts/{lease_id}/.
"""

import asyncio
import base64
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from phonebroker import adb, artifacts, db, maintenance
from phonebroker.api.auth import require_project
from phonebroker.api.ops import _require_package_ownership, _run_adb_op
from phonebroker.config import load_config
from phonebroker.exceptions import ADBError
from phonebroker.instrument_parser import parse_instrument_output

router = APIRouter()


def _appop_mode(get_output: str, op: str) -> str | None:
    """Extract the mode for `op` from `appops get <pkg>` output.

    Numeric MIUI vendor ops appear as `MIUIOP(<code>): <mode>…`; named ops as
    `<name>: <mode>…`. The mode is the first token after the colon (before any
    `;` timestamp suffix such as `; time=…`).
    """
    prefix = f"MIUIOP({op}):" if op.isdigit() else f"{op}:"
    for line in get_output.splitlines():
        if line.startswith(prefix):
            return line.split(":", 1)[1].split(";")[0].strip()
    return None


_ADB_FAILURE_RE = re.compile(r"Failure \[([^\]]+)\]")


def _install_failure_reason(text: str) -> str:
    """Device-side failure reason from adb install output, verbatim.

    adb reports device rejections as ``adb: failed to install <path>:
    Failure [INSTALL_FAILED_*: ...]``; the reason is the text inside the
    brackets (e.g. ``INSTALL_FAILED_VERSION_DOWNGRADE: ...``). Without a
    ``Failure [...]`` match, the whole captured output is returned.
    """
    m = _ADB_FAILURE_RE.search(text or "")
    if m:
        return m.group(1)
    return (text or "install failed").strip()


# ─── Request models ─────────────────────────────────────────────────────────


class PackageBody(BaseModel):
    package: str


class UninstallBody(BaseModel):
    package: str


class ClearDataBody(BaseModel):
    package: str


class ForceStopBody(BaseModel):
    package: str


class InstrumentBody(BaseModel):
    test_package: str
    class_path: str | None = None
    timeout_s: int | None = None


class LogcatBody(BaseModel):
    package: str
    since_utc: str | None = None
    max_lines: int | None = None
    clear: bool = False


class DumpsysBody(BaseModel):
    service: str
    package: str | None = None


class PullAppFileBody(BaseModel):
    package: str
    path: str


class ScreenTimeoutBody(BaseModel):
    ms: int


class MediaVolumeBody(BaseModel):
    index: int


class AppLocaleBody(BaseModel):
    package: str
    locale: str


class ScreenrecordBody(BaseModel):
    seconds: int


class StartTimingBody(BaseModel):
    package: str


# ─── Helpers ────────────────────────────────────────────────────────────────


def _require_dev_lease(request: Request, lease_id: str, project: str) -> Any:
    """Validate lease is active, belongs to project, and is a dev lease."""
    if maintenance.is_active(request.app.state.db):
        raise HTTPException(status_code=423, detail="maintenance")
    conn = request.app.state.db
    row = db.get_lease(conn, lease_id)
    if row is None or row["project"] != project:
        raise HTTPException(status_code=404, detail="Lease not found")
    if row["status"] != "active":
        raise HTTPException(status_code=409, detail=f"Lease is {row['status']}")
    cfg = load_config()
    platform = row["platform"]
    if not cfg.is_dev_platform(platform):
        raise HTTPException(status_code=403, detail=f"Platform '{platform}' is not a dev platform")
    return row


def _apk_instrumentations(apk) -> list[dict]:
    """Return the APK manifest's <instrumentation> nodes as dicts.

    androguard 4.x exposes the manifest tree via ``get_xml_obj()``; the older
    ``get_all_activities_instrumentation()`` helper is not present in this
    version, so the nodes are read directly (attribute namespaces stripped to
    their local names: ``name``, ``targetPackage``, …).
    """
    try:
        root = apk.get_android_manifest_axml().get_xml_obj()
    except Exception:
        return []
    return [
        {k.split("}")[-1]: v for k, v in el.attrib.items()}
        for el in root.iter("instrumentation")
    ]


def _validate_path(path: str) -> None:
    """Validate app file path against config regex. Raises 422."""
    cfg = load_config()
    pattern = cfg.dev.app_file_path_re
    if not re.match(pattern, path):
        raise HTTPException(
            status_code=422,
            detail=f"Path '{path}' does not match pattern '{pattern}'",
        )
    if ".." in path:
        raise HTTPException(status_code=422, detail="Path traversal not allowed")
    if path.startswith("/"):
        raise HTTPException(status_code=422, detail="Absolute path not allowed")


def _get_package_uid(serial: str, package: str, timeout_s: int) -> int:
    """Get the UID of a package from dumpsys output."""
    output = adb._adb_shell(serial, ["dumpsys", "package", package], timeout_s=timeout_s)
    # Android 15+ uses 'appId=', older versions use 'userId='
    for pat in (r"appId=(\d+)", r"userId=(\d+)"):
        m = re.search(pat, output)
        if m:
            return int(m.group(1))
    raise ADBError("dumpsys package", 1, f"Cannot find UID for {package} in dumpsys output ({len(output)} chars)")


def _get_instrument_runner(serial: str, test_pkg: str, timeout_s: int) -> str:
    """Get the instrumentation runner from dumpsys package."""
    output = adb._adb_shell(serial, ["dumpsys", "package", test_pkg], timeout_s=timeout_s)
    for line in output.splitlines():
        m = re.search(r"instrument#([\w.]+)", line)
        if m:
            return m.group(1)
    return "androidx.test.runner.AndroidJUnitRunner"


def _log_op(
    conn: sqlite3.Connection,
    lease_id: str,
    project: str,
    platform: str,
    action: str,
    result: str,
    data: bytes | None = None,
    ext: str = "txt",
) -> None:
    """Log action to journal and optionally save artifact."""
    sha = ""
    if data is not None:
        _, sha = artifacts.save_artifact(lease_id, action, data, ext)
    detail = f"{result} sha256={sha[:16]}" if sha else result
    db.log_action(conn, lease_id=lease_id, project=project, platform=platform,
                  action=action, result=detail)
    conn.commit()


# ─── Operations ─────────────────────────────────────────────────────────────


@router.post("/lease/{lease_id}/dev/device_info")
async def dev_device_info(lease_id: str, request: Request):
    """Get device info: model, manufacturer, SDK, release, ABI, screen size/density."""
    project = require_project(request)
    lease_row = _require_dev_lease(request, lease_id, project)
    conn = request.app.state.db
    cfg = load_config()
    serial = cfg.adb.serial
    ts = cfg.get_op_timeout()

    def _gather() -> dict[str, str]:
        info = {}
        for prop, key in [
            ("ro.product.model", "model"),
            ("ro.product.manufacturer", "manufacturer"),
            ("ro.build.version.sdk", "sdk"),
            ("ro.build.version.release", "release"),
            ("ro.product.cpu.abi", "abi"),
        ]:
            info[key] = adb._adb_shell(serial, ["getprop", prop], timeout_s=ts)
        info["size"] = adb._adb_shell(serial, ["wm", "size"], timeout_s=ts)
        info["density"] = adb._adb_shell(serial, ["wm", "density"], timeout_s=ts)
        return info

    info = await _run_adb_op(conn, lease_id, _gather)
    raw = "\n".join(f"{k}={v}" for k, v in info.items())
    _log_op(conn, lease_id, project, lease_row["platform"], "device_info", "ok", raw.encode())
    return {"info": info, "raw": raw}


@router.post("/lease/{lease_id}/dev/install")
async def dev_install(lease_id: str, request: Request):
    """Install an APK. Package name and kind from APK metadata.

    Ownership: if the package is installed on the device and owned by another
    client → 409. Otherwise install and record ownership.
    """
    project = require_project(request)
    lease_row = _require_dev_lease(request, lease_id, project)
    conn = request.app.state.db
    cfg = load_config()

    form = await request.form()
    upload = form.get("apk")
    if upload is None:
        raise HTTPException(status_code=422, detail="Missing 'apk' file")

    data = await upload.read()
    max_bytes = cfg.dev.max_upload_mb * 1024 * 1024
    if len(data) > max_bytes:
        raise HTTPException(status_code=422, detail=f"APK too large (max {cfg.dev.max_upload_mb} MB)")

    # Save the upload to a temp file under the data dir (NOT /tmp). androguard
    # and `adb install` both require a filesystem path, so this single file
    # serves both. It is removed in the finally below on every exit path.
    data_dir = Path(cfg.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=data_dir, suffix=".apk", delete=False) as tmp:
        tmp.write(data)
        tmp_path = tmp.name

    try:
        # Parse APK with androguard (path, not a stream — a BytesIO raises
        # TypeError "expected str, bytes or os.PathLike object, not BytesIO")
        try:
            from androguard.core.apk import APK
            apk = APK(tmp_path)
        except Exception as e:
            raise HTTPException(status_code=422, detail=f"Invalid APK: {e}")

        apk_pkg = apk.get_package()

        # Determine kind from manifest: <instrumentation> present → test.
        # The target_package (the app the tests run against) comes from the
        # instrumentation's targetPackage attribute.
        instruments = _apk_instrumentations(apk)
        kind = "test" if instruments else "app"
        target_package = instruments[0].get("targetPackage") if instruments else None

        # Ownership check: if package already in dev_packages
        existing = db.get_dev_package(conn, apk_pkg)
        if existing is not None:
            if existing["client"] != project:
                raise HTTPException(
                    status_code=409,
                    detail=f"package_not_owned: '{apk_pkg}' is owned by client '{existing['client']}'",
                )
            # Same client re-installing — allow (upgrade)
        else:
            # Not in dev_packages — check if installed for User 0 (non-broker
            # install). Authoritative per-user check via `dumpsys package`;
            # `pm path` reflects the calling user, which is unreliable on the
            # XSpace (user 999) device.
            serial = cfg.adb.serial
            try:
                installed = await _run_adb_op(
                    conn, lease_id,
                    adb.is_installed_for_user, serial, apk_pkg,
                    0, cfg.get_op_timeout(),
                )
                if installed:
                    raise HTTPException(
                        status_code=409,
                        detail=f"package_not_owned: '{apk_pkg}' is installed on device but not owned by this client",
                    )
            except HTTPException:
                raise
            except Exception:
                pass  # check failed — assume not installed

        # Extract cert SHA-256 for traceability
        cert_sha256 = ""
        try:
            for cert in apk.get_certificates():
                cert_sha256 = cert.sha256_fingerprint.replace(" ", "").lower()
                break
        except Exception:
            pass

        apk_sha256 = hashlib.sha256(data).hexdigest()

        try:
            output = await _run_adb_op(
                conn, lease_id,
                adb.install_apk_autoconfirm, cfg.adb.serial, tmp_path,
                cfg.get_op_timeout("install"),
            )
        except ADBError as e:
            # Device-side rejection (version downgrade, broken signature, ...):
            # 422 with the verbatim adb reason — not an anonymous global 500.
            reason = _install_failure_reason(e.stderr)
            _log_op(conn, lease_id, project, lease_row["platform"],
                    "install_rejected", f"reason={reason}")
            return JSONResponse(
                status_code=422,
                content={"detail": "install_rejected", "reason": reason},
            )
        stdout = output.stdout.strip()

        if "Success" not in stdout:
            reason = stdout or "install failed"
            _log_op(conn, lease_id, project, lease_row["platform"],
                    "install_rejected", f"reason={reason}")
            return JSONResponse(
                status_code=422,
                content={"detail": "install_rejected", "reason": reason},
            )

        # Record ownership
        version_code = apk.get_androidversion_code()
        db.record_dev_package(
            conn,
            package=apk_pkg,
            client=project,
            kind=kind,
            target_package=target_package,
            instrumentation=instruments[0].get("name") if instruments else None,
            apk_sha256=apk_sha256,
            cert_sha256=cert_sha256,
            version_code=version_code,
            lease_id=lease_id,
        )
        conn.commit()

        # Track the just-installed package on the lease so the parameterless
        # /ops/launch can resolve it (bug 2 fix: dev-aware launch).
        db.set_lease_package(conn, lease_id, apk_pkg)
        conn.commit()

        # PB-U4 §2.2: after a successful install of a kind=app package, apply
        # the configured post-install AppOps (MIUI background-start + autostart)
        # so a background process (am instrument) can start the activity.
        # Best-effort: a failing appops set does NOT fail the install (the
        # package is installed); it is reported in `post_install`.
        #
        # MIUI/HyperOS re-initialises a package's vendor AppOps *asynchronously*
        # right after install (observed: a `set` issued immediately after the
        # install is clobbered back to ignore within ~1s, and the re-init has
        # settled by ~2s). We therefore *settle* before (re)setting, then read
        # back with `appops get` to verify, and retry any op that didn't stick,
        # so `post_install.ok` reflects the actual mode.
        post_install = None
        if kind == "app" and cfg.dev.post_install_appops:
            serial = cfg.adb.serial
            ts = cfg.get_op_timeout()
            ops = cfg.dev.post_install_appops
            results = {op: {"op": op, "ok": False, "error": ""} for op in ops}
            settle_delay_s, max_attempts = 3.0, 4
            for attempt in range(1, max_attempts + 1):
                # Wait for the async re-init to settle before (re)setting, so
                # the set is not immediately clobbered.
                await asyncio.sleep(settle_delay_s)
                for op in ops:
                    if results[op]["ok"]:
                        continue
                    results[op]["error"] = ""
                    try:
                        await _run_adb_op(
                            conn, lease_id,
                            adb._adb_shell, serial,
                            ["appops", "set", apk_pkg, op, "allow"],
                            timeout_s=ts,
                        )
                    except Exception as e:  # ADBError or otherwise — report, don't fail
                        results[op]["error"] = f"appops set failed: {e}"
                try:
                    get_out = await _run_adb_op(
                        conn, lease_id,
                        adb._adb_shell, serial,
                        ["appops", "get", apk_pkg], timeout_s=ts,
                    )
                except Exception:
                    # Can't verify; treat a clean (non-errored) set as applied.
                    for op in ops:
                        if not results[op]["ok"] and not results[op]["error"]:
                            results[op]["ok"] = True
                    break
                for op in ops:
                    if results[op]["ok"] or results[op]["error"]:
                        continue
                    mode = _appop_mode(get_out, op)
                    if mode == "allow":
                        results[op]["ok"] = True
                    else:
                        results[op]["error"] = (
                            f"mode={mode or 'absent'} (expected allow, attempt {attempt})"
                        )
                if all(r["ok"] for r in results.values()):
                    break
            results_list = [results[op] for op in ops]
            post_install = {"ok": all(r["ok"] for r in results_list), "ops": results_list}
            _log_op(
                conn, lease_id, project, lease_row["platform"],
                "post_install_appops",
                f"pkg={apk_pkg} ok={post_install['ok']} "
                + " ".join(f"{r['op']}={int(r['ok'])}" for r in results_list),
                json.dumps(post_install).encode(), "json",
            )
            conn.commit()

        version_name = apk.get_androidversion_name()
        _log_op(conn, lease_id, project, lease_row["platform"],
                "install", f"pkg={apk_pkg} kind={kind} sha256={apk_sha256[:16]} cert={cert_sha256[:16]}")
        return {
            "package": apk_pkg,
            "kind": kind,
            "version_code": version_code,
            "version_name": version_name,
            "apk_sha256": apk_sha256,
            "cert_sha256": cert_sha256,
            "stdout": stdout,
            "post_install": post_install,
        }
    finally:
        os.unlink(tmp_path)


@router.post("/lease/{lease_id}/dev/uninstall")
async def dev_uninstall(lease_id: str, body: UninstallBody, request: Request):
    """Uninstall a package owned by this client. Removes ownership."""
    project = require_project(request)
    lease_row = _require_dev_lease(request, lease_id, project)
    conn = request.app.state.db
    cfg = load_config()

    _require_package_ownership(conn, lease_row, body.package)

    # Explicit User 0: the device has a second XSpace user (999); a bare
    # `adb uninstall` answered Success there while User 0 kept the package.
    stdout = await _run_adb_op(
        conn, lease_id,
        adb._adb_shell, cfg.adb.serial,
        ["pm", "uninstall", "--user", "0", body.package],
        timeout_s=cfg.get_op_timeout(),
    )

    # Post-uninstall verification: User 0 must actually report installed=false.
    # `pm uninstall` can answer Success without removing the package for User 0
    # (XSpace device); an unverified Success must not be reported.
    still = await _run_adb_op(
        conn, lease_id,
        adb.is_installed_for_user, cfg.adb.serial, body.package,
        0, cfg.get_op_timeout(),
    )
    if still:
        _log_op(conn, lease_id, project, lease_row["platform"], "uninstall",
                f"pkg={body.package} FAIL user0_still_installed stdout={stdout}")
        raise HTTPException(
            status_code=500,
            detail=(
                f"uninstall_not_confirmed: '{body.package}' is still installed "
                f"for User 0 after 'pm uninstall --user 0' (stdout: {stdout})"
            ),
        )

    # Remove ownership only after the on-device state is verified.
    db.remove_dev_package(conn, body.package)
    conn.commit()

    _log_op(conn, lease_id, project, lease_row["platform"], "uninstall", f"pkg={body.package}")
    return {"package": body.package, "stdout": stdout}


@router.post("/lease/{lease_id}/dev/clear_data")
async def dev_clear_data(lease_id: str, body: ClearDataBody, request: Request):
    """Clear app data via pm clear. Package must be owned by this client."""
    project = require_project(request)
    lease_row = _require_dev_lease(request, lease_id, project)
    conn = request.app.state.db
    cfg = load_config()

    _require_package_ownership(conn, lease_row, body.package)

    output = await _run_adb_op(
        conn, lease_id,
        adb._adb_shell, cfg.adb.serial,
        ["pm", "clear", "--user", "0", body.package],
        timeout_s=cfg.get_op_timeout(),
    )
    _log_op(conn, lease_id, project, lease_row["platform"], "clear_data", f"pkg={body.package}")
    return {"package": body.package, "stdout": output}


@router.post("/lease/{lease_id}/dev/force_stop")
async def dev_force_stop(lease_id: str, body: ForceStopBody, request: Request):
    """Force-stop a package owned by this client."""
    project = require_project(request)
    lease_row = _require_dev_lease(request, lease_id, project)
    conn = request.app.state.db

    _require_package_ownership(conn, lease_row, body.package)
    await _run_adb_op(conn, lease_id, adb.force_stop, body.package)
    _log_op(conn, lease_id, project, lease_row["platform"], "force_stop", f"pkg={body.package}")
    return {"ok": True, "package": body.package}


@router.post("/lease/{lease_id}/dev/instrument")
async def dev_instrument(lease_id: str, body: InstrumentBody, request: Request):
    """Run instrumented tests. test_package and its target_package must be owned."""
    project = require_project(request)
    lease_row = _require_dev_lease(request, lease_id, project)
    conn = request.app.state.db
    cfg = load_config()

    # Check test_package ownership
    _require_package_ownership(conn, lease_row, body.test_package)

    # Check target_package ownership (if set)
    test_row = db.get_dev_package(conn, body.test_package)
    if test_row and test_row["target_package"]:
        _require_package_ownership(conn, lease_row, test_row["target_package"])

    if body.class_path:
        pattern = cfg.dev.instrument_class_re
        if not re.match(pattern, body.class_path):
            raise HTTPException(status_code=422, detail=f"class_path does not match '{pattern}'")

    max_timeout = cfg.get_op_timeout("instrument")
    timeout_s = body.timeout_s or max_timeout
    if timeout_s > max_timeout:
        raise HTTPException(status_code=422, detail=f"timeout_s exceeds max {max_timeout}")

    serial = cfg.adb.serial

    # Resolve the instrumentation runner. The runner class declared in the test
    # APK's manifest (captured at install in ``test_row["instrumentation"]``) is
    # authoritative. Some Android/HyperOS builds do not expose the runner in
    # ``dumpsys package``; when no runner is stored we omit it and let Android
    # use the manifest-declared <instrumentation> component (the correct default
    # for a standard androidTest APK) rather than guessing AndroidJUnitRunner.
    runner = test_row["instrumentation"] if test_row and test_row["instrumentation"] else None
    if runner is None:
        dev_runner = await _run_adb_op(
            conn, lease_id, _get_instrument_runner,
            serial, body.test_package, cfg.get_op_timeout())
        if dev_runner and dev_runner != "androidx.test.runner.AndroidJUnitRunner":
            runner = dev_runner

    # Build command. `--user 0`: run the instrumentation for User 0 (the
    # device has a second XSpace user 999; on this ROM `am instrument`
    # without `--user` fails with "Invalid userId -2" or resolves the shell's
    # current user).
    argv = ["am", "instrument", "-w", "-r", "--user", "0"]
    if body.class_path:
        argv.extend(["-e", "class", body.class_path])
    argv.append(f"{body.test_package}/{runner}" if runner else body.test_package)

    try:
        raw_output = await _run_adb_op(
            conn, lease_id,
            adb._adb_shell, serial, argv,
            timeout_s=timeout_s,
        )
    except (TimeoutError, subprocess.TimeoutExpired):
        raw_output = f"[TIMEOUT] Operation timed out after {timeout_s}s"
    except ADBError as e:
        # adb returns non-zero on instrument timeout
        if "Timeout" in str(e) or "timeout" in str(e).lower():
            raw_output = f"[TIMEOUT] Operation timed out after {timeout_s}s"
        else:
            raise HTTPException(status_code=500, detail=f"instrument failed: {e}")

    parsed = parse_instrument_output(raw_output)
    _log_op(conn, lease_id, project, lease_row["platform"],
            "instrument", f"ok={parsed.ok} tests={parsed.tests}",
            raw_output.encode(), "txt")
    return {
        "ok": parsed.ok,
        "tests": parsed.tests,
        "failures": parsed.failures,
        "errors": parsed.errors,
        "crashed": parsed.crashed,
        "timeout": parsed.timeout,
        "raw": raw_output,
    }


@router.post("/lease/{lease_id}/dev/logcat")
async def dev_logcat(lease_id: str, body: LogcatBody, request: Request):
    """Get logcat for the package's UID."""
    project = require_project(request)
    lease_row = _require_dev_lease(request, lease_id, project)
    conn = request.app.state.db
    cfg = load_config()

    _require_package_ownership(conn, lease_row, body.package)
    pkg = body.package
    serial = cfg.adb.serial
    ts = cfg.get_op_timeout()

    # Optional: clear the ring buffer (logcat -c) instead of dumping. Used to
    # scope a run's logcat — e.g. right before launching, so a stale crash from
    # a prior run does not pollute this run's "no FATAL EXCEPTION" check.
    if body.clear:
        await _run_adb_op(conn, lease_id, adb._adb_shell, serial, ["logcat", "-c"],
                          timeout_s=cfg.get_op_timeout())
        _log_op(conn, lease_id, project, lease_row["platform"], "logcat_clear", "cleared")
        return {"cleared": True, "package": pkg}

    try:
        uid = await _run_adb_op(conn, lease_id, _get_package_uid, serial, pkg, ts)
    except ADBError as e:
        raise HTTPException(status_code=500, detail=f"Cannot get UID for {pkg}: {e}")

    max_lines = body.max_lines or cfg.dev.logcat_max_lines
    if max_lines > cfg.dev.logcat_max_lines:
        raise HTTPException(status_code=422, detail=f"max_lines exceeds {cfg.dev.logcat_max_lines}")

    argv = ["logcat", "-d", "-v", "threadtime"]
    if body.since_utc:
        argv.extend(["-T", body.since_utc])
    argv.append(f"--uid={uid}")

    raw_output = await _run_adb_op(
        conn, lease_id,
        adb._adb_shell, serial, argv,
        timeout_s=cfg.get_op_timeout("logcat"),
    )

    lines = raw_output.splitlines()
    if len(lines) > max_lines:
        raw_output = "\n".join(lines[-max_lines:])

    _log_op(conn, lease_id, project, lease_row["platform"],
            "logcat", f"uid={uid} lines={len(raw_output.splitlines())}",
            raw_output.encode(), "log")
    return {"uid": uid, "lines": len(raw_output.splitlines()), "raw": raw_output}


@router.post("/lease/{lease_id}/dev/dumpsys")
async def dev_dumpsys(lease_id: str, body: DumpsysBody, request: Request):
    """Get dumpsys output for an allowed service."""
    project = require_project(request)
    lease_row = _require_dev_lease(request, lease_id, project)
    conn = request.app.state.db
    cfg = load_config()

    allow = cfg.dev.dumpsys_allow
    if body.service not in allow:
        raise HTTPException(status_code=422, detail=f"Service '{body.service}' not in allowlist")

    pkg_services = {"package", "meminfo", "gfxinfo", "activity"}
    serial = cfg.adb.serial
    if body.service in pkg_services:
        if not body.package:
            raise HTTPException(status_code=422, detail=f"Service '{body.service}' requires 'package'")
        _require_package_ownership(conn, lease_row, body.package)
        argv = ["dumpsys", body.service, body.package]
    else:
        argv = ["dumpsys", body.service]

    try:
        raw_output = await _run_adb_op(
            conn, lease_id,
            adb._adb_shell, serial, argv,
            timeout_s=cfg.get_op_timeout(),
        )
    except ADBError as e:
        # A genuinely-failed adb read (device busy/offline, unexpected non-zero
        # exit) is recoverable for the client — return 502, not an internal 500.
        raise HTTPException(status_code=502, detail=f"adb_failed: {e}") from e

    _log_op(conn, lease_id, project, lease_row["platform"],
            "dumpsys", f"service={body.service}",
            raw_output.encode(), "txt")
    return {"service": body.service, "raw": raw_output}


@router.post("/lease/{lease_id}/dev/pull_app_file")
async def dev_pull_app_file(lease_id: str, body: PullAppFileBody, request: Request):
    """Pull a file from the app's private directory (debuggable only)."""
    project = require_project(request)
    lease_row = _require_dev_lease(request, lease_id, project)
    conn = request.app.state.db
    cfg = load_config()

    _require_package_ownership(conn, lease_row, body.package)
    pkg = body.package
    _validate_path(body.path)

    serial = cfg.adb.serial

    # Check debuggable flag before attempting run-as (403 for release builds)
    dumpsys_out = await _run_adb_op(
        conn, lease_id,
        adb._adb_shell, serial, ["dumpsys", "package", pkg],
        timeout_s=cfg.get_op_timeout(),
    )
    if "DEBUGGABLE" not in dumpsys_out:
        raise HTTPException(status_code=403, detail=f"Package '{pkg}' is not debuggable (release build)")

    # Pull via on-device base64 so the bytes are exact: `cat` through adb
    # shell + `_adb_shell().strip()` would drop trailing newlines / mangle
    # binary content and the sha256 would not match the on-device file.
    b64_out = await _run_adb_op(
        conn, lease_id,
        adb._adb_shell, serial, ["run-as", pkg, "base64", body.path],
        timeout_s=cfg.get_op_timeout("pull"),
    )
    data = base64.b64decode(b64_out)
    path, sha = artifacts.save_artifact(lease_id, "pull_app_file", data, "bin")

    inline = len(data) <= cfg.dev.max_artifact_inline_kb * 1024
    result: dict[str, Any] = {
        "path": body.path,
        "size": len(data),
        "sha256": sha,
        "artifact": path.name,
    }
    if inline:
        result["inline"] = base64.b64encode(data).decode("ascii")

    _log_op(conn, lease_id, project, lease_row["platform"],
            "pull_app_file", f"pkg={pkg} path={body.path} sha256={sha[:16]}")
    return result


@router.post("/lease/{lease_id}/dev/push_fixture")
async def dev_push_fixture(lease_id: str, request: Request):
    """Push a fixture file (audio or image) to the device and register in MediaStore."""
    project = require_project(request)
    lease_row = _require_dev_lease(request, lease_id, project)
    conn = request.app.state.db
    cfg = load_config()

    form = await request.form()
    upload = form.get("file")
    kind = str(form.get("kind", "audio"))
    name = str(form.get("name", ""))

    if upload is None:
        raise HTTPException(status_code=422, detail="Missing 'file'")
    if kind not in ("audio", "image"):
        raise HTTPException(status_code=422, detail="kind must be 'audio' or 'image'")
    if not name:
        raise HTTPException(status_code=422, detail="Missing 'name'")

    pattern = cfg.dev.fixture_name_re
    if not re.match(pattern, name):
        raise HTTPException(status_code=422, detail=f"name does not match '{pattern}'")

    data = await upload.read()
    target_dir = cfg.dev.fixtures_dirs[kind]
    remote_path = f"{target_dir}/{name}"

    with tempfile.NamedTemporaryFile(suffix=Path(name).suffix, delete=False) as tmp:
        tmp.write(data)
        tmp_path = tmp.name

    serial = cfg.adb.serial
    try:
        await _run_adb_op(
            conn, lease_id,
            adb._adb, serial, "push", tmp_path, remote_path,
            timeout_s=cfg.get_op_timeout(),
        )
    finally:
        os.unlink(tmp_path)

    # SHA-256 on device
    device_sha_raw = await _run_adb_op(
        conn, lease_id,
        adb._adb_shell, serial, ["sha256sum", remote_path],
        timeout_s=cfg.get_op_timeout(),
    )
    device_sha = device_sha_raw.split()[0] if device_sha_raw else ""

    # Register in MediaStore
    host_sha = hashlib.sha256(data).hexdigest()
    uri = f"file://{remote_path}"
    await _run_adb_op(
        conn, lease_id,
        adb._adb_shell, serial,
        ["am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE", "-d", uri],
        timeout_s=10,
    )

    # Verify in MediaStore (PB2-7)
    import asyncio
    await asyncio.sleep(2)
    uri_type = "audio" if kind == "audio" else "images"
    relative_prefix = target_dir.replace("/sdcard/", "", 1)
    try:
        ms_query = await _run_adb_op(
            conn, lease_id,
            adb._adb_shell, serial,
            ["content", "query",
             "--uri", f"content://media/external/{uri_type}/media",
             "--projection", "_display_name",
             "--where", f"_display_name='{name}'"],
            timeout_s=10,
        )
        ms_visible = name in ms_query
    except ADBError:
        ms_visible = False
        ms_query = ""

    _log_op(conn, lease_id, project, lease_row["platform"],
            "push_fixture", f"kind={kind} name={name} sha256={host_sha[:16]} ms_visible={ms_visible}")
    return {
        "device_path": remote_path,
        "sha256_host": host_sha,
        "sha256_device": device_sha,
        "mediastore_uri": f"content://media/external/{uri_type}/media",
        "mediastore_visible": ms_visible,
    }


@router.post("/lease/{lease_id}/dev/clear_fixtures")
async def dev_clear_fixtures(lease_id: str, request: Request):
    """Clear all fixture directories and their MediaStore entries."""
    project = require_project(request)
    lease_row = _require_dev_lease(request, lease_id, project)
    conn = request.app.state.db
    cfg = load_config()

    serial = cfg.adb.serial
    deleted = 0
    # Track file names per kind for post-deletion verification
    names_by_kind: dict[str, list[str]] = {}
    for kind, dir_path in cfg.dev.fixtures_dirs.items():
        uri_type = "audio" if kind == "audio" else "images"
        file_names: list[str] = []
        # List files, delete MediaStore entries by _id
        try:
            ls_out = await _run_adb_op(
                conn, lease_id,
                adb._adb_shell, serial,
                ["ls", dir_path],
                timeout_s=10,
            )
            file_names = [l.strip() for l in ls_out.strip().splitlines() if l.strip()]
            for fname in file_names:
                try:
                    q_out = await _run_adb_op(
                        conn, lease_id,
                        adb._adb_shell, serial,
                        ["content", "query",
                         "--uri", f"content://media/external/{uri_type}/media",
                         "--projection", "_id",
                         "--where", f"_display_name='{fname}'"],
                        timeout_s=10,
                    )
                    ids = re.findall(r"_id=(\d+)", q_out)
                    for row_id in ids:
                        await _run_adb_op(
                            conn, lease_id,
                            adb._adb_shell, serial,
                            ["content", "delete",
                             "--uri", f"content://media/external/{uri_type}/media",
                             "--where", f"_id={row_id}"],
                            timeout_s=10,
                        )
                        deleted += 1
                except (ADBError, ValueError):
                    pass
        except ADBError:
            pass
        # Delete directory
        try:
            await _run_adb_op(conn, lease_id, adb.delete_dir, dir_path)
        except Exception:
            pass
        names_by_kind[kind] = file_names

    # Count files outside fixture dirs (PB2-7 scoping proof)
    # Use DCIM/Camera as reference — should be unchanged by clear_fixtures
    outside_before = 0
    outside_after = 0
    try:
        out = await _run_adb_op(
            conn, lease_id,
            adb._adb_shell, serial,
            ["ls", "/storage/emulated/0/DCIM/Camera"],
            timeout_s=10,
        )
        outside_before = len([l for l in out.strip().splitlines() if l.strip()])
    except ADBError:
        pass

    # Verify MediaStore is clean (PB2-7): check each known file name
    import asyncio
    await asyncio.sleep(1)
    ms_remaining = 0
    for kind, file_names in names_by_kind.items():
        uri_type = "audio" if kind == "audio" else "images"
        for fname in file_names:
            try:
                out = await _run_adb_op(
                    conn, lease_id,
                    adb._adb_shell, serial,
                    ["content", "query",
                     "--uri", f"content://media/external/{uri_type}/media",
                     "--projection", "_id",
                     "--where", f"_display_name='{fname}'"],
                    timeout_s=10,
                )
                if "Row:" in out:
                    ms_remaining += len(re.findall(r"_id=\d+", out))
            except ADBError:
                pass

    # Count outside again (after deletion) to verify unchanged
    try:
        out = await _run_adb_op(
            conn, lease_id,
            adb._adb_shell, serial,
            ["ls", "/storage/emulated/0/DCIM/Camera"],
            timeout_s=10,
        )
        outside_after = len([l for l in out.strip().splitlines() if l.strip()])
    except ADBError:
        pass

    _log_op(conn, lease_id, project, lease_row["platform"],
            "clear_fixtures", f"deleted={deleted} ms_remaining={ms_remaining} "
            f"outside_before={outside_before} outside_after={outside_after}")
    return {
        "deleted": deleted,
        "mediastore_remaining": ms_remaining,
        "outside_files_before": outside_before,
        "outside_files_after": outside_after,
    }


@router.post("/lease/{lease_id}/dev/screen_timeout")
async def dev_screen_timeout(lease_id: str, body: ScreenTimeoutBody, request: Request):
    """Set screen timeout. Original value saved for restoration."""
    project = require_project(request)
    lease_row = _require_dev_lease(request, lease_id, project)
    conn = request.app.state.db
    cfg = load_config()

    lo, hi = cfg.dev.screen_timeout_ms_range
    if body.ms < lo or body.ms > hi:
        raise HTTPException(status_code=422, detail=f"ms must be in [{lo}, {hi}]")

    serial = cfg.adb.serial
    ts = cfg.get_op_timeout()

    # Save originals (once per lease). stay_on_while_plugged_in must go to 0,
    # else the screen never turns off while the phone is plugged in (which it
    # always is) and the timeout is a no-op.
    current = await _run_adb_op(
        conn, lease_id,
        adb._adb_shell, serial,
        ["settings", "get", "system", "screen_off_timeout"],
        timeout_s=ts,
    )
    db.set_lease_state(conn, lease_id, "screen_off_timeout", current)
    stay_on = await _run_adb_op(
        conn, lease_id,
        adb._adb_shell, serial,
        ["settings", "get", "global", "stay_on_while_plugged_in"],
        timeout_s=ts,
    )
    db.set_lease_state(conn, lease_id, "stay_on_while_plugged_in", stay_on)
    conn.commit()

    await _run_adb_op(
        conn, lease_id,
        adb._adb_shell, serial,
        ["settings", "put", "system", "screen_off_timeout", str(body.ms)],
        timeout_s=ts,
    )
    await _run_adb_op(
        conn, lease_id,
        adb._adb_shell, serial,
        ["settings", "put", "global", "stay_on_while_plugged_in", "0"],
        timeout_s=ts,
    )
    _log_op(conn, lease_id, project, lease_row["platform"],
            "screen_timeout", f"ms={body.ms}")
    return {"ok": True, "ms": body.ms}


@router.post("/lease/{lease_id}/dev/media_volume")
async def dev_media_volume(lease_id: str, body: MediaVolumeBody, request: Request):
    """Set media volume. Original value saved for restoration."""
    project = require_project(request)
    lease_row = _require_dev_lease(request, lease_id, project)
    conn = request.app.state.db
    cfg = load_config()

    serial = cfg.adb.serial
    ts = cfg.get_op_timeout()

    # Get current volume
    current_raw = await _run_adb_op(
        conn, lease_id,
        adb._adb_shell, serial,
        ["cmd", "media_session", "volume", "--stream", "3", "--get"],
        timeout_s=ts,
    )
    cur_vol = 0
    max_vol = 15
    # Android 10+/HyperOS reports: "volume is <n> in range [<min>..<max>]".
    m = re.search(r"volume is (\d+) in range \[(\d+)\.\.(\d+)\]", current_raw)
    if m:
        cur_vol, max_vol = int(m.group(1)), int(m.group(3))
    else:  # fallback for older "current=<n> ... max=<m>" formatting
        for line in current_raw.splitlines():
            if "current=" in line:
                m2 = re.search(r"current=(\d+)", line)
                if m2:
                    cur_vol = int(m2.group(1))
            if "max=" in line:
                m2 = re.search(r"max=(\d+)", line)
                if m2:
                    max_vol = int(m2.group(1))

    if body.index < 0 or body.index > max_vol:
        raise HTTPException(status_code=422, detail=f"index must be in [0, {max_vol}]")

    db.set_lease_state(conn, lease_id, "media_volume", str(cur_vol))
    conn.commit()

    # HyperOS `cmd media_session volume --stream 3 --set` reports success but
    # does not change the volume, so set via volume keyevents (10/step) and
    # read back the applied value.
    actual = await _run_adb_op(
        conn, lease_id,
        adb.set_media_volume, serial, body.index,
        timeout_s=ts,
    )
    _log_op(conn, lease_id, project, lease_row["platform"],
            "media_volume", f"index={body.index} actual={actual}")
    return {"ok": True, "index": body.index, "actual": actual, "max": max_vol}


@router.post("/lease/{lease_id}/dev/app_locale")
async def dev_app_locale(lease_id: str, body: AppLocaleBody, request: Request):
    """Set app locale. Original saved for restoration."""
    project = require_project(request)
    lease_row = _require_dev_lease(request, lease_id, project)
    conn = request.app.state.db
    cfg = load_config()

    if body.locale not in cfg.dev.locales_allow:
        raise HTTPException(status_code=422, detail=f"locale '{body.locale}' not in allowlist")

    _require_package_ownership(conn, lease_row, body.package)
    pkg = body.package
    serial = cfg.adb.serial
    ts = cfg.get_op_timeout()

    # Save the current locale CODES (once per lease — set_lease_state is
    # INSERT OR IGNORE) + package for restoration. get-app-locales prints a
    # human line ("Locales for <pkg> for user 0 are [en-US]"); only the codes
    # inside the brackets are valid --locales input for set-app-locales. An
    # empty list (no override, "[]") is saved as "" so the restore can re-issue
    # an empty list, which clears the override back to [].
    try:
        current = await _run_adb_op(
            conn, lease_id,
            adb._adb_shell, serial,
            ["cmd", "locale", "get-app-locales", pkg],
            timeout_s=ts,
        )
        m = re.search(r"are \[(.*)\]", current)
        codes = m.group(1).strip() if m else ""
        db.set_lease_state(conn, lease_id, "app_locale", codes)
        db.set_lease_state(conn, lease_id, "app_locale_pkg", pkg)
        conn.commit()
    except (ADBError, Exception):
        pass

    await _run_adb_op(
        conn, lease_id,
        adb._adb_shell, serial,
        ["cmd", "locale", "set-app-locales", pkg, "--locales", body.locale],
        timeout_s=ts,
    )
    _log_op(conn, lease_id, project, lease_row["platform"],
            "app_locale", f"locale={body.locale}")
    return {"ok": True, "locale": body.locale}


@router.post("/lease/{lease_id}/dev/screenrecord")
async def dev_screenrecord(lease_id: str, body: ScreenrecordBody, request: Request):
    """Record screen for N seconds. Returns mp4 artifact."""
    project = require_project(request)
    lease_row = _require_dev_lease(request, lease_id, project)
    conn = request.app.state.db
    cfg = load_config()

    max_s = cfg.dev.screenrecord_max_s
    if body.seconds > max_s:
        raise HTTPException(status_code=422, detail=f"seconds must be <= {max_s}")

    serial = cfg.adb.serial
    remote_path = f"/sdcard/phonebroker_record_{lease_id[:8]}.mp4"
    timeout_s = body.seconds + 10

    try:
        await _run_adb_op(
            conn, lease_id,
            adb._adb_shell, serial,
            ["screenrecord", "--time-limit", str(body.seconds), remote_path],
            timeout_s=timeout_s,
        )
    except ADBError as e:
        raise HTTPException(status_code=500, detail=f"screenrecord failed: {e}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"screenrecord error: {type(e).__name__}: {e}")

    # Pull the file
    local_path = f"/tmp/phonebroker_record_{os.getpid()}.mp4"
    try:
        await _run_adb_op(
            conn, lease_id,
            adb._adb, serial, "pull", remote_path, local_path,
            timeout_s=cfg.get_op_timeout("pull"),
        )
    except ADBError as e:
        raise HTTPException(status_code=500, detail=f"pull failed: {e}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"pull error: {type(e).__name__}: {e}")

    try:
        data = Path(local_path).read_bytes()
    except FileNotFoundError:
        raise HTTPException(status_code=500, detail=f"Recorded file not found after pull: {local_path}")
    finally:
        if Path(local_path).exists():
            os.unlink(local_path)

    if not data:
        raise HTTPException(status_code=500, detail="Recorded file is empty (0 bytes)")

    art_path, sha = artifacts.save_artifact(lease_id, "screenrecord", data, "mp4")

    # Cleanup remote
    try:
        await _run_adb_op(conn, lease_id, adb.delete_dir, remote_path)
    except Exception:
        pass

    _log_op(conn, lease_id, project, lease_row["platform"],
            "screenrecord", f"seconds={body.seconds} sha256={sha[:16]}")
    return {
        "seconds": body.seconds,
        "artifact": art_path.name,
        "sha256": sha,
        "size": str(art_path.stat().st_size),
    }


@router.post("/lease/{lease_id}/dev/start_timing")
async def dev_start_timing(lease_id: str, body: StartTimingBody, request: Request):
    """Measure cold-start time via am start -W."""
    project = require_project(request)
    lease_row = _require_dev_lease(request, lease_id, project)
    conn = request.app.state.db
    cfg = load_config()

    _require_package_ownership(conn, lease_row, body.package)
    pkg = body.package

    serial = cfg.adb.serial
    ts = cfg.get_op_timeout()

    # Force-stop first
    await _run_adb_op(conn, lease_id, adb.force_stop, pkg)

    # Resolve launcher activity
    resolve_argv = ["cmd", "package", "resolve-activity", "--brief",
        "-a", "android.intent.action.MAIN",
        "-c", "android.intent.category.LAUNCHER",
        pkg,
    ]
    output = await _run_adb_op(conn, lease_id, adb._adb_shell, serial, resolve_argv, timeout_s=ts)
    lines = [l for l in output.splitlines() if l.strip()]
    if not lines:
        raise HTTPException(status_code=500, detail="No launcher activity found")
    component = lines[-1].strip()

    # am start -W — `--user 0`: launch for User 0 (XSpace device, user 999).
    start_argv = ["am", "start", "-W", "--user", "0", "-n", component]
    raw = await _run_adb_op(conn, lease_id, adb._adb_shell, serial, start_argv, timeout_s=ts)

    total_time = None
    wait_time = None
    for line in raw.splitlines():
        if "TotalTime" in line:
            m = re.search(r"TotalTime:\s*(\d+)", line)
            if m:
                total_time = int(m.group(1))
        if "WaitTime" in line:
            m = re.search(r"WaitTime:\s*(\d+)", line)
            if m:
                wait_time = int(m.group(1))

    _log_op(conn, lease_id, project, lease_row["platform"],
            "start_timing", f"total={total_time}ms")
    return {
        "total_time_ms": total_time,
        "wait_time_ms": wait_time,
        "raw": raw,
    }


# ─── Artifacts endpoints ────────────────────────────────────────────────────


@router.get("/lease/{lease_id}/dev/artifacts")
async def dev_list_artifacts(lease_id: str, request: Request):
    """List all artifacts for this lease."""
    project = require_project(request)
    _require_dev_lease(request, lease_id, project)
    return {"artifacts": artifacts.list_artifacts(lease_id)}


@router.get("/lease/{lease_id}/dev/artifacts/{name}")
async def dev_get_artifact(lease_id: str, name: str, request: Request):
    """Get a specific artifact by filename."""
    project = require_project(request)
    _require_dev_lease(request, lease_id, project)
    result = artifacts.get_artifact(lease_id, name)
    if result is None:
        raise HTTPException(status_code=404, detail="Artifact not found")
    path, data = result
    return Response(content=data, media_type="application/octet-stream")
