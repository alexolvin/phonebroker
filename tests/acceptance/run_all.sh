#!/usr/bin/env bash
# Run all acceptance tests T1-T18 (PB1–PB3), T19-T36 (PB-U + PB4), T37 (PB-NL3),
# T38-T39 (PB-NL4: platform config safety + restart readiness).
# Self-contained: creates temporary clients/platform, cleans up on exit.
# PB4/PB-U device tests T23-T26, T28, T30, T32, T35, T36 require the Clientb
# fixtures PB_DEV_APK / PB_DEV_TEST_APK (env); they SKIP when not provided.
# Requires: phonebroker service running, phone connected. Run as root.
# Refuses to start when the repo working tree is dirty (PB2 §1.5).
set -euo pipefail

[ "$(id -u)" = "0" ] || { echo "ERROR: must run as root"; exit 1; }

# Refuse to run with uncommitted changes — log sha must match HEAD
REPO_ROOT_CHECK="$(cd "$(dirname "$0")/../.." && pwd)"
DIRTY="$(git -C "$REPO_ROOT_CHECK" status --porcelain --untracked=no 2>/dev/null)"
if [ -n "$DIRTY" ]; then
    echo "ERROR: working tree is dirty — commit all changes before running acceptance."
    git -C "$REPO_ROOT_CHECK" status --short
    exit 1
fi

LOG="/tmp/phonebroker-acceptance.log"
install -m 644 /dev/null "$LOG"
exec > >(tee -a "$LOG") 2>&1

ENV_FILE="/etc/phonebroker/env"
BROKER_YAML="/etc/phonebroker/broker.yaml"
BROKER_URL="http://127.0.0.1:$(python3 -c "import yaml; print(yaml.safe_load(open('/etc/phonebroker/broker.yaml'))['port'])" 2>/dev/null || python3 -c "import yaml; print(yaml.safe_load(open('config/broker.yaml'))['port'])")"

# ─── Read existing owner token ─────────────────────────────────────────────
OWNER_TOKEN=$(grep '^PHONEBROKER_TOKEN_OWNER=' "$ENV_FILE" | cut -d= -f2-)
[ -n "$OWNER_TOKEN" ] || { echo "ERROR: PHONEBROKER_TOKEN_OWNER not in $ENV_FILE"; exit 1; }

# ─── Generate temporary test tokens ────────────────────────────────────────
TOKEN_A=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
TOKEN_B=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")

# ─── Setup: add temp clients to env, temp platform to broker.yaml ─────────
setup() {
    # PBU6: snapshot dev.allowed_clients (real clients such as 'client_b') so the
    # teardown restores it verbatim — the acceptance suite must never leave a real
    # client out of the list.
    CLIENTS_BACKUP="$(mktemp)"
    python3 -c "
import yaml, json
cfg = yaml.safe_load(open('$BROKER_YAML'))
json.dump(list((cfg.get('dev') or {}).get('allowed_clients') or []), open('$CLIENTS_BACKUP','w'))
"

    # PBU6: pre-flight guard — refuse to run (STOP, delete nothing) if a package
    # this suite would touch (the PB_DEV_APK / PB_DEV_TEST_APK fixture, plus
    # ADBKeyBoard used by T21/T22) is already owned in dev_packages by a REAL
    # (non-acceptance_*) client.
    REPO_GUARD="$(cd "$(dirname "$0")/../.." && pwd)"
    GUARD_PY="$REPO_GUARD/.venv/bin/python3"
    [ -x "$GUARD_PY" ] || GUARD_PY=python3
    GUARD_APKS=()
    [ -n "${PB_DEV_APK:-}" ] && GUARD_APKS+=(--apk "$PB_DEV_APK")
    [ -n "${PB_DEV_TEST_APK:-}" ] && GUARD_APKS+=(--apk "$PB_DEV_TEST_APK")
    echo "[setup] Pre-flight: checking dev_packages for real-client ownership..."
    "$GUARD_PY" "$REPO_GUARD/scripts/preflight_dev_guard.py" ${GUARD_APKS[@]+"${GUARD_APKS[@]}"} || {
        echo "STOP: acceptance aborted — a real client owns a package this suite would touch."
        echo "      Nothing was deleted. Remove/transfer that package's dev ownership (or free the device) and re-run."
        exit 1
    }

    # Remove stale acceptance tokens (from a previously crashed run)
    sed -i '/^PHONEBROKER_TOKEN_ACCEPTANCE_A=/d' "$ENV_FILE"
    sed -i '/^PHONEBROKER_TOKEN_ACCEPTANCE_B=/d' "$ENV_FILE"

    # Add temp clients to env file
    echo "PHONEBROKER_TOKEN_ACCEPTANCE_A=$TOKEN_A" >> "$ENV_FILE"
    echo "PHONEBROKER_TOKEN_ACCEPTANCE_B=$TOKEN_B" >> "$ENV_FILE"

    # Add temp platform to broker.yaml
    python3 -c "
import yaml
with open('$BROKER_YAML') as f:
    cfg = yaml.safe_load(f)
cfg.setdefault('platforms', {})['acceptance_test'] = {
    'package': 'com.android.settings',
    'keywords': [],
}
with open('$BROKER_YAML', 'w') as f:
    yaml.dump(cfg, f, default_flow_style=False, sort_keys=False)
"
    echo "[setup] Added acceptance_test platform + temp clients"

    # Restart broker to pick up new config
    systemctl restart phonebroker
    sleep 3

    # Verify broker is healthy
    curl -sS --max-time 5 "$BROKER_URL/health" >/dev/null || {
        echo "ERROR: broker not healthy after restart"
        exit 1
    }

    # PB-NL5: capture the non-acceptance /health baseline (real platforms +
    # unassigned leases) so teardown can prove no real platform or lease was
    # disturbed by the run. acceptance_* entries are excluded from the baseline.
    # Written to /tmp (not evidence/) so the run never dirties the tree.
    curl -s "$BROKER_URL/health" -o /tmp/pb_health_baseline.json 2>/dev/null || true
    HEALTH_BASELINE="$(python3 -c "
import json
d = json.load(open('/tmp/pb_health_baseline.json')) or {}
out = {
    'platforms': sorted(p.get('platform') for p in (d.get('platforms') or [])
                      if isinstance(p, dict) and p.get('platform')
                      and not str(p.get('platform')).startswith('acceptance_')),
    'unassigned': d.get('unassigned'),
}
print(json.dumps(out, sort_keys=True))
" 2>/dev/null || echo '{}')"
    echo "[setup] Non-acceptance /health baseline: $HEALTH_BASELINE"

    # Check for non-acceptance active/waiting leases (real clients) — do NOT touch them
    python3 -c "
import sqlite3, sys
conn = sqlite3.connect('/var/lib/phonebroker/phonebroker.db')
conn.row_factory = sqlite3.Row
rows = conn.execute(\"\"\"
    SELECT id, project, platform, status FROM leases
    WHERE status IN ('active','waiting') AND project NOT LIKE 'acceptance_%'
\"\"\").fetchall()
if rows:
    print('ERROR: non-acceptance leases are active — refusing to run:', file=sys.stderr)
    for r in rows:
        print(f'  {r[\"id\"]}  project={r[\"project\"]}  platform={r[\"platform\"]}  status={r[\"status\"]}', file=sys.stderr)
    sys.exit(1)

# Clean up only stale acceptance_* leases and their queue entries
cur = conn.execute(\"UPDATE leases SET status='completed', ended_at=acquired_at WHERE status IN ('active','waiting') AND project LIKE 'acceptance_%'\")
conn.execute(\"DELETE FROM queue WHERE project LIKE 'acceptance_%'\")
conn.commit()
if cur.rowcount:
    print(f'[setup] Cleaned {cur.rowcount} stale acceptance lease(s)')
"
}

# ─── Teardown: remove temp clients and platform ───────────────────────────
teardown() {
    echo ""
    echo "[teardown] Removing temp clients and platform..."

    # PB-NL: uninstall all acceptance_* dev packages via API (best-effort;
    # tokens still alive, clients still in dev.allowed_clients). Warnings only —
    # the final verification below is the authoritative check.
    python3 <<'PYEOF' || true
import json, sqlite3, sys, urllib.error, urllib.request

DB = "/var/lib/phonebroker/phonebroker.db"
ENV = "/etc/phonebroker/env"
BROKER_YAML = "/etc/phonebroker/broker.yaml"

def _port():
    try:
        import yaml
        with open(BROKER_YAML) as f:
            return yaml.safe_load(f)["port"]
    except Exception:
        return 8090

def _tokens():
    t = {}
    try:
        with open(ENV) as f:
            for line in f:
                line = line.strip()
                if line.startswith("PHONEBROKER_TOKEN_") and "=" in line:
                    var, val = line.split("=", 1)
                    t[var[len("PHONEBROKER_TOKEN_"):].lower()] = val
    except FileNotFoundError:
        pass
    return t

def _api(base, method, path, token, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + path, data=data, method=method,
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode())
        except Exception:
            detail = {}
        return {"_http": e.code, "_detail": detail}

conn = sqlite3.connect(DB)
conn.row_factory = sqlite3.Row
clients = [r["client"] for r in conn.execute(
    "SELECT DISTINCT client FROM dev_packages WHERE client LIKE 'acceptance_%' ORDER BY client"
)]

if not clients:
    print("[teardown] No acceptance_* dev_packages to clean up")
    conn.close()
    sys.exit(0)

import yaml
with open(BROKER_YAML) as f:
    _cfg = yaml.safe_load(f) or {}
_allowed = set((_cfg.get("dev") or {}).get("allowed_clients") or [])
_tokens = _tokens()
_base = f"http://127.0.0.1:{_port()}"
_errors = []

for client in clients:
    pkgs = [r["package"] for r in conn.execute(
        "SELECT package FROM dev_packages WHERE client=? ORDER BY package", (client,))]
    if not pkgs:
        continue

    token = _tokens.get(client)
    if not token or client not in _allowed:
        reason = "no token" if not token else "not in dev.allowed_clients"
        print(f"[teardown] {client}: {reason} — removing via SQL: {pkgs}")
        conn.execute("DELETE FROM dev_packages WHERE client=?", (client,))
        conn.commit()
        continue

    print(f"[teardown] {client}: uninstalling {len(pkgs)} pkg(s) via API: {pkgs}")
    resp = _api(_base, "POST", "/lease", token,
                {"platform": "device", "operation": "teardown",
                 "priority": "background", "max_duration_s": 120})
    if "_http" in resp:
        print(f"[teardown] {client}: lease failed ({resp['_http']}) — SQL fallback", file=sys.stderr)
        conn.execute("DELETE FROM dev_packages WHERE client=?", (client,))
        conn.commit()
        _errors.append(f"{client}: lease {resp['_http']}")
        continue

    lid = resp["id"]
    if resp.get("status") == "waiting":
        print(f"[teardown] {client}: lease waiting — SQL fallback", file=sys.stderr)
        conn.execute("DELETE FROM dev_packages WHERE client=?", (client,))
        conn.commit()
        continue

    for pkg in pkgs:
        r = _api(_base, "POST", f"/lease/{lid}/dev/uninstall", token, {"package": pkg})
        if "_http" in r:
            print(f"[teardown] {client}: uninstall {pkg} failed ({r['_http']})", file=sys.stderr)
            _errors.append(f"{client}: uninstall {pkg}")
        else:
            print(f"[teardown]   uninstalled {pkg}")
    _api(_base, "DELETE", f"/lease/{lid}", token)

conn.close()
if _errors:
    print(f"[teardown] WARNING: {len(_errors)} error(s): {_errors}", file=sys.stderr)
    sys.exit(1)
print("[teardown] dev_packages API cleanup done")
PYEOF

    # PBU6: restore the original dev.allowed_clients (real clients) captured in
    # setup, so a real client is never left out after an acceptance run.
    if [ -n "${CLIENTS_BACKUP:-}" ] && [ -f "$CLIENTS_BACKUP" ]; then
        python3 -c "
import yaml, json
orig = json.load(open('$CLIENTS_BACKUP'))
cfg = yaml.safe_load(open('$BROKER_YAML'))
cfg.setdefault('dev', {})['allowed_clients'] = orig
yaml.safe_dump(cfg, open('$BROKER_YAML','w'), default_flow_style=False, sort_keys=False)
print('[teardown] restored dev.allowed_clients:', orig)
" 2>/dev/null || true
        rm -f "$CLIENTS_BACKUP"
    fi

    # Remove temp tokens from env
    sed -i '/^PHONEBROKER_TOKEN_ACCEPTANCE_A=/d' "$ENV_FILE"
    sed -i '/^PHONEBROKER_TOKEN_ACCEPTANCE_B=/d' "$ENV_FILE"

    # Remove ALL acceptance_* temp platforms from broker.yaml (PB-NL5: a partial
    # run — e.g. T40 — may have created acceptance_tmp alongside acceptance_test;
    # none of them may survive the teardown).
    python3 -c "
import yaml
with open('$BROKER_YAML') as f:
    cfg = yaml.safe_load(f)
for k in list((cfg.get('platforms') or {})):
    if k.startswith('acceptance_'):
        del cfg['platforms'][k]
with open('$BROKER_YAML', 'w') as f:
    yaml.dump(cfg, f, default_flow_style=False, sort_keys=False)
" 2>/dev/null || true

    # Restart broker (picks up new env: no acceptance_* tokens → startup prune)
    systemctl restart phonebroker 2>/dev/null || true
    sleep 3

    # PB-NL5: verify the non-acceptance /health baseline. Two rules:
    #   • real platforms must be EXACTLY the same set (no real platform added or
    #     removed — the 2026-12-03 aukro_cz drop is the regression we guard);
    #   • no baseline unassigned package may be LOST. A mid-run `make install`
    #     (T40) may legitimately ADD a benign unassigned package (e.g.
    #     com.android.adbkeyboard), which is a gain, not a loss → allowed.
    curl -s "$BROKER_URL/health" -o /tmp/pb_health_after.json 2>/dev/null || true
    BASELINE_FILE="/tmp/pb_health_baseline.json"
    AFTER_FILE="/tmp/pb_health_after.json"
    if [ -n "$HEALTH_BASELINE" ] && [ -f "$BASELINE_FILE" ] && [ -f "$AFTER_FILE" ]; then
        if ! BASELINE_FILE="$BASELINE_FILE" AFTER_FILE="$AFTER_FILE" python3 -c "
import json, os
def load(p):
    d = json.load(open(p)) or {}
    return {
        'platforms': sorted(x.get('platform') for x in (d.get('platforms') or [])
                            if isinstance(x, dict) and x.get('platform')
                            and not str(x.get('platform')).startswith('acceptance_')),
        'unassigned': set(d.get('unassigned') or []),
    }
b = load(os.environ['BASELINE_FILE'])
a = load(os.environ['AFTER_FILE'])
if b['platforms'] != a['platforms']:
    print('platforms lost:', sorted(set(b['platforms']) - set(a['platforms'])), file=__import__('sys').stderr)
    print('platforms gained:', sorted(set(a['platforms']) - set(b['platforms'])), file=__import__('sys').stderr)
    raise SystemExit(1)
lost = b['unassigned'] - a['unassigned']
if lost:
    print('unassigned lost:', sorted(lost), file=__import__('sys').stderr)
    raise SystemExit(1)
" 2>&1; then
        echo "[teardown] FAIL: a real platform was disturbed or an unassigned package lost:" >&2
        echo "  baseline: $HEALTH_BASELINE" >&2
        exit 1
    fi
        echo "[teardown] /health non-acceptance baseline intact (platforms exact, no unassigned loss)."
    fi

    # PB-NL: final verification — 0 acceptance_* rows in dev_packages
    if ! python3 <<'PYEOF'
import sqlite3, sys
conn = sqlite3.connect("/var/lib/phonebroker/phonebroker.db")
leftover = conn.execute(
    "SELECT package, client FROM dev_packages WHERE client LIKE 'acceptance_%'"
).fetchall()
conn.close()
if leftover:
    print(f"[teardown] FAIL: {len(leftover)} acceptance_* dev_packages remain after teardown:", file=sys.stderr)
    for pkg, client in leftover:
        print(f"  {pkg} → {client}", file=sys.stderr)
    sys.exit(1)
print("[teardown] OK: 0 acceptance_* dev_packages remain")
PYEOF
    then
        echo "[teardown] Done (leftover dev_packages)."
        exit 1
    fi
    echo "[teardown] Done."
}

trap teardown EXIT

# ─── Run setup ─────────────────────────────────────────────────────────────
setup

# ─── Export tokens for test scripts ────────────────────────────────────────
export PHONEBROKER_TOKEN_OWNER="$OWNER_TOKEN"
export ACCEPTANCE_TOKEN_A="$TOKEN_A"
export ACCEPTANCE_TOKEN_B="$TOKEN_B"

# ─── Run tests ─────────────────────────────────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PASS=0
FAIL=0
OWNER=0
RESULTS=()

run_test() {
    local name="$1" script="$2"
    echo "=== $name ==="
    local stderr_file
    stderr_file="$(mktemp)"
    local rc=0
    bash "$SCRIPT_DIR/$script" 2>"$stderr_file" || rc=$?
    if [ "$rc" -eq 0 ]; then
        echo "[PASS] $name"
        RESULTS+=("PASS: $name")
        PASS=$((PASS + 1))
    else
        if [ -s "$stderr_file" ]; then
            echo "--- stderr ---"
            cat "$stderr_file"
            echo "-------------"
        else
            echo "FAIL: exit code $rc, no stderr output" >&2
        fi
        echo "[FAIL] $name"
        RESULTS+=("FAIL: $name")
        FAIL=$((FAIL + 1))
    fi
    rm -f "$stderr_file"
    echo ""
}

run_test "T1: Concurrent leases" T1_concurrent.sh
run_test "T2: No heartbeat revoke" T2_no_heartbeat.sh
run_test "T3: Priority order" T3_priority.sh
run_test "T5: Unicode text" T5_unicode.sh
run_test "T6: Maintenance mode" T6_maintenance.sh
run_test "T7: Launch restriction" T7_launch_restriction.sh
run_test "T8: nftables isolation" T8_nft_isolation.sh
run_test "T9: ADB restart" T9_adb_restart.sh
run_test "T12: Package sync" T12_package_sync.sh
run_test "T13: Maintenance restart" T13_maintenance_restart.sh
run_test "T14: Screenshot/ui_dump" T14_screenshot_uidump.sh
run_test "T15: push_media" T15_push_media.sh
run_test "T17: Unlock at lease start" T17_unlock.sh
run_test "T18: Dev-lease without package" T18_dev_lease.sh
# --- PB-U + PB4: universal dev mode (ownership) ---
run_test "T19: dev op on non-dev platform → 403" T19_dev_nondev_platform.sh
run_test "T20: foreign client not in allowed_clients → 403" T20_foreign_dev_client.sh
run_test "T21: install not-owned package → 409 package_not_owned" T21_install_not_owned.sh
run_test "T22: client isolation (clear_data/uninstall/instrument) → 403" T22_client_isolation.sh
run_test "T23: install app+test, ops/launch, dev_packages records" T23_install_launch_ownership.sh
run_test "T24: instrument smoke" T24_instrument_smoke.sh
run_test "T25: /health responsive + lease not revoked during long instrument" T25_health_during_long_op.sh
run_test "T26: logcat scoped to client uid" T26_logcat_uid_scoping.sh
run_test "T27: dumpsys allow/deny" T27_dumpsys_allow.sh
run_test "T28: pull_app_file (sha256 match + path validation)" T28_pull_app_file.sh
run_test "T29: push_fixture + clear_fixtures (MediaStore)" T29_push_fixture.sh
run_test "T30: settings restored after DELETE / heartbeat / maintenance" T30_settings_restore.sh
run_test "T31: screenrecord mp4 (ffprobe duration)" T31_screenrecord.sh
run_test "T32: start_timing (am start -W TotalTime)" T32_start_timing.sh
run_test "T33: regression — marketplace platforms intact" T33_regression.sh
run_test "T34: clear_data on marketplace package → 403, device state unchanged" T34_marketplace_pkg_op.sh
run_test "T35: uninstall removes ownership; reinstall works" T35_uninstall_reinstall.sh
run_test "T36: sync_packages exclusion (PBU-5)" T36_sync_exclusion.sh
run_test "T37: dev package ops scoped to User 0 (XSpace)" T37_user0_scoping.sh
# --- PB-NL4: platform config safety + restart readiness ---
run_test "T38: make platform lifecycle (create -> /health -> platform-remove)" T38_platform_lifecycle.sh
run_test "T39: config validation before restart (invalid -> rollback, broker alive)" T39_config_safety.sh
run_test "T40: make install preserves local platforms (create -> install -> remove)" T40_install_preserves_platforms.sh
# T15-diag is a separate target: sudo make acceptance-diag

# Owner-only tests (run from laptop, not by this script)
RESULTS+=("OWNER: T10: Phone screen (laptop)")
RESULTS+=("OWNER: T11: SSH forced command (laptop)")
OWNER=2

# ─── Summary ───────────────────────────────────────────────────────────────
echo "======================"
echo "SUMMARY:"
for r in "${RESULTS[@]}"; do
    echo "  $r"
done
echo "======================"
echo "Results: $PASS passed, $FAIL failed, $OWNER owner-only"

# ─── Log copy (durable, survives /tmp wipe) ───────────────────────────────
REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
REPORT_DIR="$REPO_ROOT/.a/reports"
mkdir -p "$REPORT_DIR"
STAMP="$(date +%Y%m%d-%H%M%S)"
cp "$LOG" "$REPORT_DIR/acceptance-$STAMP.log"
# PB2 §1.5: also save to evidence/PB2/runs/<UTC>_<sha7>.log
PB2_RUNS_DIR="$REPO_ROOT/evidence/PB2/runs"
mkdir -p "$PB2_RUNS_DIR"
UTC_STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
GIT_SHA="$(cd "$REPO_ROOT" && git rev-parse --short=7 HEAD 2>/dev/null || echo 'nogit')"
PB2_LOG="$PB2_RUNS_DIR/${UTC_STAMP}_${GIT_SHA}.log"
cp "$LOG" "$PB2_LOG"
# Repo files written by acceptance are owned by the owner (SUDO_USER)
if [ -n "${SUDO_USER:-}" ]; then
    chown "$SUDO_USER" "$REPORT_DIR/acceptance-$STAMP.log" "$PB2_LOG"
    # T37 raw device output (dumpsys / pm list --user 0)
    [ -d "$REPO_ROOT/evidence/PB-NL3" ] && chown -R "$SUDO_USER" "$REPO_ROOT/evidence/PB-NL3"
    # PB-NL4 raw evidence (grep limits, make platform / config-safety outputs)
    [ -d "$REPO_ROOT/evidence/PB-NL4" ] && chown -R "$SUDO_USER" "$REPO_ROOT/evidence/PB-NL4"
fi
echo "Log copy: $REPORT_DIR/acceptance-$STAMP.log"
echo "PB2 log:  $PB2_LOG"

[ "$FAIL" -eq 0 ]
