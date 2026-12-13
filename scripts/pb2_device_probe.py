#!/usr/bin/env python3
"""PB2 §1.4: Device command probe.

Runs each new device command via the dev API on a temporary acceptance lease,
saves raw output, and writes docs/pb2_device_commands.md.

Must run as root (via `sudo make pb2-probe`).
"""

import json
import os
import secrets
import shutil
import subprocess
import sys
import time
import urllib.request
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = "/etc/phonebroker/env"
BROKER_YAML = "/etc/phonebroker/broker.yaml"
EVIDENCE_DIR = ROOT / "evidence" / "PB2"
OUTPUT_FILE = ROOT / "docs" / "pb2_device_commands.md"

# Port from repo config
import yaml
PORT = yaml.safe_load((ROOT / "config" / "broker.yaml").read_text())["port"]
BROKER_URL = f"http://127.0.0.1:{PORT}"


def http(method: str, path: str, token: str, body: bytes | None = None,
         headers: dict | None = None, timeout: int = 120) -> tuple[int, bytes]:
    url = f"{BROKER_URL}{path}"
    h = {"Authorization": f"Bearer {token}"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except urllib.error.URLError as e:
        return -1, str(e).encode()
    except Exception as e:
        return -1, f"{type(e).__name__}: {e}".encode()


def wait_healthy(timeout_s: int = 15) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            code, body = http("GET", "/health", "")
            if code == 200:
                return True
        except Exception:
            pass
        time.sleep(1)
    return False


def restart_broker():
    # PB-NL4: wait for /health readiness using the configured timeout
    # (restart_readiness_timeout_s) rather than a hardcoded one.
    timeout_s = 15
    try:
        timeout_s = int(
            yaml.safe_load(open(BROKER_YAML)).get("restart_readiness_timeout_s", 15)
        )
    except Exception:
        pass
    subprocess.run(["systemctl", "restart", "phonebroker"], check=True)
    if not wait_healthy(timeout_s=timeout_s):
        print("ERROR: broker not healthy after restart", file=sys.stderr)
        sys.exit(1)


def main():
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    results: list[dict] = []

    # ─── Setup: register pb2_probe as a dev client ─────────────────────────
    # PB-NL4: the config is extra="forbid" (PB-NL) — the removed `limits` key and
    # the old per-platform `dev` block are no longer valid. The probe's dev ops
    # require the dev pseudo-platform (dev.lease_platform) and the client listed
    # in dev.allowed_clients (PB-U universal dev mode).
    print("[setup] Registering pb2_probe as a dev client...")
    with open(BROKER_YAML) as f:
        cfg = yaml.safe_load(f)

    dev = cfg.setdefault("dev", {})
    allowed = list(dev.get("allowed_clients") or [])
    if "pb2_probe" not in allowed:
        allowed.append("pb2_probe")
    dev["allowed_clients"] = allowed
    dev_platform = str(dev.get("lease_platform", "device"))
    with open(BROKER_YAML, "w") as f:
        yaml.dump(cfg, f, default_flow_style=False, sort_keys=False)

    # Remove stale token if present
    with open(ENV_FILE) as f:
        env_lines = f.readlines()
    env_lines = [l for l in env_lines if not l.startswith("PHONEBROKER_TOKEN_PB2_PROBE=")]

    token = secrets.token_urlsafe(32)
    env_lines.append(f"PHONEBROKER_TOKEN_PB2_PROBE={token}\n")
    with open(ENV_FILE, "w") as f:
        f.writelines(env_lines)

    print("[setup] Restarting broker...")
    restart_broker()
    print("[setup] Broker healthy.")

    lease_id = None
    try:
        # ─── Create lease ───────────────────────────────────────────────────
        print("[lease] Creating dev lease...")
        body = json.dumps({
            "platform": dev_platform,
            "operation": "pb2_device_probe",
            "priority": "interactive",
            "max_duration_s": 600,
        }).encode()
        code, resp = http("POST", "/lease", token, body,
                          {"Content-Type": "application/json"})
        if code != 201:
            print(f"ERROR: lease creation failed: {code} {resp.decode()}", file=sys.stderr)
            sys.exit(1)
        lease_data = json.loads(resp)
        lease_id = lease_data["id"]
        print(f"[lease] Created: {lease_id} ({lease_data['status']})")

        # Heartbeat
        code, resp = http("POST", f"/lease/{lease_id}/heartbeat", token, b"{}")
        if code != 200:
            print(f"ERROR: heartbeat failed: {code}", file=sys.stderr)
            sys.exit(1)

        # ─── Diagnostic: save dumpsys package output FIRST ─────────────────
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        git_sha = subprocess.run(
            ["git", "rev-parse", "--short=7", "HEAD"],
            capture_output=True, text=True, cwd=ROOT
        ).stdout.strip()
        run_dir = EVIDENCE_DIR / "runs"
        run_dir.mkdir(parents=True, exist_ok=True)
        run_log = run_dir / f"{ts}_{git_sha}_probe.log"
        run_log.write_text("")

        def log(msg: str):
            print(msg)
            with open(run_log, "a") as f:
                f.write(msg + "\n")

        def probe(name: str, method: str, path: str, body: bytes | None = None,
                  headers: dict | None = None, timeout: int = 60):
            """Run a command and capture result."""
            log(f"\n{'='*60}")
            log(f"COMMAND: {name}")
            log(f"{'='*60}")
            t0 = time.time()
            try:
                code, resp = http(method, path, token, body, headers, timeout)
                elapsed = time.time() - t0
                resp_text = resp.decode("utf-8", errors="replace")
                log(f"HTTP {code} ({elapsed:.2f}s)")
                log(resp_text[:5000])
                if len(resp_text) > 5000:
                    log(f"... [truncated, total {len(resp_text)} chars]")
                results.append({
                    "name": name,
                    "status_code": code,
                    "elapsed_s": round(elapsed, 3),
                    "response": resp_text[:2000],
                })
            except Exception as e:
                elapsed = time.time() - t0
                log(f"EXCEPTION after {elapsed:.2f}s: {e}")
                results.append({
                    "name": name,
                    "status_code": -1,
                    "elapsed_s": round(elapsed, 3),
                    "response": str(e),
                })
            return code

        # 0a. Diagnostic: save full dumpsys package output
        try:
            code, resp = http("POST", f"/lease/{lease_id}/dev/dumpsys", token,
                              json.dumps({"service": "package"}).encode(),
                              {"Content-Type": "application/json"}, timeout=60)
            if code == 200:
                diag_raw = json.loads(resp).get("raw", "")
                diag_file = EVIDENCE_DIR / f"dumpsys_diag_{git_sha}.txt"
                diag_file.write_text(diag_raw)
                log(f"[DIAG] dumpsys package saved: {diag_file} ({len(diag_raw)} chars)")
                import re as _re
                for pat in [r"userId=(\d+)", r"userId[=:]\s*(\d+)", r"\buid\b[=:]\s*(\d+)"]:
                    m = _re.search(pat, diag_raw)
                    if m:
                        log(f"[DIAG] Pattern '{pat}' matched: {m.group()}")
                        break
                else:
                    log("[DIAG] No userId/uid pattern found in output")
                pkg_idx = diag_raw.find("Package [com.android.settings]")
                if pkg_idx >= 0:
                    log(f"[DIAG] Package section: {diag_raw[pkg_idx:pkg_idx+200]}")
            else:
                log(f"[DIAG] dumpsys returned HTTP {code}: {resp[:200]}")
        except Exception as e:
            log(f"[DIAG] dumpsys diagnostic failed: {type(e).__name__}: {e}")

        # 0b. device_info (includes getprop ro.build.version.sdk)
        probe("device_info", "POST", f"/lease/{lease_id}/dev/device_info", b"{}")

        # 1. logcat --uid
        probe("logcat --uid", "POST", f"/lease/{lease_id}/dev/logcat",
              b"{}", {"Content-Type": "application/json"})

        # 2. dumpsys power
        probe("dumpsys power", "POST", f"/lease/{lease_id}/dev/dumpsys",
              json.dumps({"service": "power"}).encode(),
              {"Content-Type": "application/json"})

        # 3. dumpsys package (verifies dumpsys package <pkg>)
        probe("dumpsys package com.android.settings", "POST",
              f"/lease/{lease_id}/dev/dumpsys",
              json.dumps({"service": "package"}).encode(),
              {"Content-Type": "application/json"})

        # 4. screen_timeout (settings put system + settings get system)
        # First read current, then set, then restore
        code = probe("screen_timeout set 120000", "POST",
                     f"/lease/{lease_id}/dev/screen_timeout",
                     json.dumps({"ms": 120000}).encode(),
                     {"Content-Type": "application/json"})

        # 5. media_volume (cmd media_session volume --stream 3 --get / --set)
        probe("media_volume get (current)", "POST",
              f"/lease/{lease_id}/dev/media_volume",
              json.dumps({"index": 5}).encode(),
              {"Content-Type": "application/json"})

        # 6. app_locale (cmd locale set-app-locales)
        probe("app_locale set en-US", "POST",
              f"/lease/{lease_id}/dev/app_locale",
              json.dumps({"locale": "en-US"}).encode(),
              {"Content-Type": "application/json"})

        # 7. screenrecord --time-limit 3
        probe("screenrecord 3s", "POST",
              f"/lease/{lease_id}/dev/screenrecord",
              json.dumps({"seconds": 3}).encode(),
              {"Content-Type": "application/json"},
              timeout=45)

        # 8. sha256sum + MediaStore (via push_fixture with audio)
        boundary = "----Pb2ProbeBoundary"
        test_file = b"PB2 probe file for sha256sum test"
        multipart_audio = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="kind"\r\n\r\n'
            f"audio\r\n"
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="name"\r\n\r\n'
            f"pb2_probe_test.wav\r\n"
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="pb2_probe_test.wav"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode() + test_file + f"\r\n--{boundary}--\r\n".encode()

        probe("push_fixture audio (sha256sum + MediaStore)", "POST",
              f"/lease/{lease_id}/dev/push_fixture",
              multipart_audio,
              {"Content-Type": f"multipart/form-data; boundary={boundary}"},
              timeout=30)

        # 8b. push_fixture image (PB2-7: verify MediaStore for images too)
        multipart_image = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="kind"\r\n\r\n'
            f"image\r\n"
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="name"\r\n\r\n'
            f"pb2_probe_test.png\r\n"
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="pb2_probe_test.png"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode() + test_file + f"\r\n--{boundary}--\r\n".encode()

        probe("push_fixture image (MediaStore)", "POST",
              f"/lease/{lease_id}/dev/push_fixture",
              multipart_image,
              {"Content-Type": f"multipart/form-data; boundary={boundary}"},
              timeout=30)

        # 9. am start -W (via start_timing)
        probe("start_timing (am start -W)", "POST",
              f"/lease/{lease_id}/dev/start_timing", b"{}")

        # 10. pull_app_file (run-as) — expect 403 for non-debuggable package
        probe("pull_app_file (run-as, expect 403)", "POST",
              f"/lease/{lease_id}/dev/pull_app_file",
              json.dumps({"kind": "app", "path": "files/test"}).encode(),
              {"Content-Type": "application/json"})

        # 11. clear_fixtures (includes outside-file count in response)
        probe("clear_fixtures", "POST",
              f"/lease/{lease_id}/dev/clear_fixtures", b"{}")

        # 12. Verify MediaStore scoping from clear_fixtures response
        log(f"\n{'='*60}")
        log("COMMAND: media_store_scoping_verify")
        log(f"{'='*60}")
        for r in results:
            if r["name"] == "clear_fixtures" and r["status_code"] == 200:
                try:
                    data = json.loads(r["response"])
                    ob = data.get("outside_files_before", -1)
                    oa = data.get("outside_files_after", -1)
                    log(f"  DCIM/Camera (outside fixture dirs): before={ob} after={oa}")
                    if ob >= 0 and oa >= 0:
                        match = "OK (unchanged)" if ob == oa else "MISMATCH"
                        log(f"  outside-fixture verification: {match}")
                    log(f"  mediastore_remaining={data.get('mediastore_remaining', -1)}")
                except (json.JSONDecodeError, KeyError) as e:
                    log(f"  parse error: {e}")
                break
        else:
            log("  clear_fixtures result not found")

        # 12. Diagnostic: save full dumpsys package output for analysis
        code, resp = http("POST", f"/lease/{lease_id}/dev/dumpsys", token,
                          json.dumps({"service": "package"}).encode(),
                          {"Content-Type": "application/json"}, timeout=30)
        if code == 200:
            data = json.loads(resp)
            raw = data.get("raw", "")
            diag_file = EVIDENCE_DIR / f"dumpsys_package_diag_{ts}_{git_sha}.txt"
            diag_file.write_text(raw)
            log(f"\n[DIAG] dumpsys package saved to {diag_file} ({len(raw)} chars)")
            # Quick search
            import re as _re
            for pat in [r"userId=(\d+)", r"userId[=:]\s*(\d+)", r"\buid\b[=:]\s*(\d+)"]:
                m = _re.search(pat, raw)
                if m:
                    log(f"[DIAG] Pattern '{pat}' matched: {m.group()}")
                    break
            else:
                log("[DIAG] No userId/uid pattern found in dumpsys output")
            pkg_idx = raw.find("Package [com.android.settings]")
            if pkg_idx >= 0:
                log(f"[DIAG] Package section at offset {pkg_idx}:")
                log(raw[pkg_idx:pkg_idx+300])

        # ─── Save results ───────────────────────────────────────────────────
        results_file = EVIDENCE_DIR / f"probe_results_{ts}_{git_sha}.json"
        results_file.write_text(json.dumps(results, indent=2))
        print(f"\n[done] Results saved to {results_file}")
        print(f"[done] Run log: {run_log}")

        # ─── Write docs/pb2_device_commands.md ──────────────────────────────
        _write_doc(results, ts, git_sha, run_log)

    finally:
        # ─── Teardown ───────────────────────────────────────────────────────
        print("\n[teardown] Unregistering pb2_probe dev client...")
        # Complete or revoke lease
        if lease_id:
            try:
                http("DELETE", f"/lease/{lease_id}", token, b"{}")
            except Exception:
                pass
            time.sleep(1)

        with open(BROKER_YAML) as f:
            cfg = yaml.safe_load(f)
        dev = cfg.get("dev") or {}
        dev["allowed_clients"] = [
            c for c in (dev.get("allowed_clients") or []) if c != "pb2_probe"
        ]
        with open(BROKER_YAML, "w") as f:
            yaml.dump(cfg, f, default_flow_style=False, sort_keys=False)

        with open(ENV_FILE) as f:
            env_lines = f.readlines()
        env_lines = [l for l in env_lines if not l.startswith("PHONEBROKER_TOKEN_PB2_PROBE=")]
        with open(ENV_FILE, "w") as f:
            f.writelines(env_lines)

        print("[teardown] Restarting broker...")
        restart_broker()
        print("[teardown] Done.")


def _write_doc(results: list[dict], ts: str, git_sha: str, run_log: Path):
    """Generate docs/pb2_device_commands.md from probe results."""
    lines = [
        "# PB2 §1.4 — Device command verification",
        "",
        f"Probe run: {ts} commit {git_sha}",
        f"Run log: `evidence/PB2/runs/{run_log.name}`",
        f"Results JSON: `evidence/PB2/probe_results_{ts}_{git_sha}.json`",
        "",
        "## Device info",
        "",
    ]

    # Extract device info
    for r in results:
        if r["name"] == "device_info" and r["status_code"] == 200:
            try:
                data = json.loads(r["response"])
                info = data.get("info", {})
                lines.append("| Property | Value |")
                lines.append("|----------|-------|")
                for k, v in info.items():
                    lines.append(f"| {k} | {v} |")
            except (json.JSONDecodeError, KeyError):
                lines.append("(see raw output in run log)")
            break
    else:
        lines.append("(device_info failed or missing)")

    lines.extend([
        "",
        "## Command results",
        "",
        "| # | Command | HTTP | Time (s) | Status | Notes |",
        "|---|---------|------|----------|--------|-------|",
    ])

    for i, r in enumerate(results, 1):
        status = "OK" if 200 <= r["status_code"] < 300 else f"HTTP {r['status_code']}"
        notes = ""
        if "pull_app_file" in r["name"] and r["status_code"] == 403:
            notes = "Expected: non-debuggable package (403 per TZ)"
        lines.append(f"| {i} | {r['name']} | {r['status_code']} | {r['elapsed_s']} | {status} | {notes} |")

    lines.extend([
        "",
        "## Raw output",
        "",
        "See `evidence/PB2/runs/` for full raw output of each command.",
        "",
    ])

    OUTPUT_FILE.write_text("\n".join(lines))
    print(f"[done] Document written: {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
