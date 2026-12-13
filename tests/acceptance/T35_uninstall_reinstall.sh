#!/usr/bin/env bash
# T35: После uninstall владение снято; повторная установка тем же клиентом работает.
#      install → force_stop 200 (owned) → uninstall → force_stop 403 (ownership gone)
#      → reinstall → 200 → force_stop 200 (owned again).
#      §4: «После uninstall запись владения удаляется». §5 «Новый».
# Guard: PB_DEV_APK.
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T35"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

TOKEN="${ACCEPTANCE_TOKEN_A:?env not set}"
[ -n "$TOKEN" ] || { echo "SKIP: no acceptance_a token"; exit 0; }
[ -n "${PB_DEV_APK:-}" ] && [ -f "${PB_DEV_APK:-/nonexistent}" ] || { echo "SKIP: PB_DEV_APK not provided"; exit 0; }

wait_healthy

# 1. Add acceptance_a to dev.allowed_clients
python3 - <<'PYEOF'
import yaml
p = "/etc/phonebroker/broker.yaml"
with open(p) as f: cfg = yaml.safe_load(f) or {}
dev = cfg.setdefault("dev", {})
ac = dev.setdefault("allowed_clients", [])
if "acceptance_a" not in ac: ac.append("acceptance_a")
with open(p, "w") as f: yaml.safe_dump(cfg, f, default_flow_style=False)
print("  dev.allowed_clients:", ac)
PYEOF
systemctl restart phonebroker
sleep 3
wait_healthy

LEASE_ID=""
APP_PKG=""
cleanup() {
    if [ -n "$LEASE_ID" ]; then
        [ -n "$APP_PKG" ] && curl -sS -X POST "$BASE/lease/$LEASE_ID/dev/uninstall" \
            -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
            -d "{\"package\":\"$APP_PKG\"}" >/dev/null 2>&1 || true
        curl -sS -X DELETE "$BASE/lease/$LEASE_ID" \
            -H "Authorization: Bearer $TOKEN" >/dev/null 2>&1 || true
    fi
    python3 - <<'PYEOF' 2>/dev/null || true
import yaml
p = "/etc/phonebroker/broker.yaml"
with open(p) as f: cfg = yaml.safe_load(f) or {}
ac = cfg.get("dev", {}).get("allowed_clients", [])
if "acceptance_a" in ac: ac.remove("acceptance_a")
with open(p, "w") as f: yaml.safe_dump(cfg, f, default_flow_style=False)
PYEOF
    systemctl restart phonebroker 2>/dev/null || true
}
trap cleanup EXIT

# helper: force_stop, returns http code
fs() {  # $1 = pkg
    curl -sS -o /dev/null -w '%{http_code}' -X POST "$BASE/lease/$LEASE_ID/dev/force_stop" \
        -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
        -d "{\"package\":\"$1\"}"
}

# 2. Dev lease
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":300}')
CODE=$(echo "$RESP" | tail -1); BODY=$(echo "$RESP" | head -n -1)
[ "$CODE" = "201" ] || { echo "FAIL: lease expected 201, got $CODE: $BODY"; exit 1; }
LEASE_ID=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")

# 3. Install → owned
APP_PKG=$(curl -sS -X POST "$BASE/lease/$LEASE_ID/dev/install" \
    -H "Authorization: Bearer $TOKEN" -F "apk=@$PB_DEV_APK" \
    | python3 -c "import json,sys; print(json.load(sys.stdin)['package'])")
echo "  installed: $APP_PKG"
R=$(fs "$APP_PKG"); echo "  force_stop after install: HTTP $R"; [ "$R" = "200" ] || { echo "FAIL: expected 200 (owned)"; exit 1; }

# 4. Uninstall → ownership removed
U=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LEASE_ID/dev/uninstall" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d "{\"package\":\"$APP_PKG\"}")
U_CODE=$(echo "$U" | tail -1); U_BODY=$(echo "$U" | head -n -1)
echo "  uninstall: HTTP $U_CODE"
[ "$U_CODE" = "200" ] || { echo "FAIL: uninstall expected 200, got $U_CODE: $U_BODY"; exit 1; }

# 5. Ownership removed → force_stop 403
R=$(fs "$APP_PKG"); echo "  force_stop after uninstall: HTTP $R"; [ "$R" = "403" ] || { echo "FAIL: expected 403 (ownership removed)"; exit 1; }

# 6. Reinstall by same client → works (200), ownership re-recorded
APP_PKG2=$(curl -sS -X POST "$BASE/lease/$LEASE_ID/dev/install" \
    -H "Authorization: Bearer $TOKEN" -F "apk=@$PB_DEV_APK" \
    | python3 -c "import json,sys; print(json.load(sys.stdin)['package'])")
[ "$APP_PKG2" = "$APP_PKG" ] || { echo "FAIL: reinstall package mismatch: $APP_PKG2 != $APP_PKG"; exit 1; }
APP_PKG="$APP_PKG2"
R=$(fs "$APP_PKG"); echo "  force_stop after reinstall: HTTP $R"; [ "$R" = "200" ] || { echo "FAIL: expected 200 (owned again)"; exit 1; }

# 7. dev_packages has exactly one row for this package (no stale duplicate)
python3 - "$APP_PKG" <<'PYEOF'
import sqlite3, sys
pkg = sys.argv[1]
conn = sqlite3.connect("/var/lib/phonebroker/phonebroker.db")
rows = conn.execute("SELECT client FROM dev_packages WHERE package=?", (pkg,)).fetchall()
assert len(rows) == 1, f'expected 1 ownership row, got {len(rows)}: {rows}'
assert rows[0][0] == "acceptance_a", f'owner mismatch: {rows[0][0]}'
print(f'  dev_packages: 1 row, owner=acceptance_a: OK')
PYEOF

echo "PASS: T35 uninstall removes ownership; reinstall by same client works"
