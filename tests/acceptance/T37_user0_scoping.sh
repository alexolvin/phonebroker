#!/usr/bin/env bash
# T37: dev-операции с пакетами явно для User 0 (устройство с XSpace, user 999).
#      install → dumpsys: User 0 installed=true + `pm list packages --user 0`
#      содержит пакет; uninstall (API, с контрольной проверкой брокера) → 200
#      → dumpsys: User 0 installed=false + `pm list --user 0` без пакета.
#      Сырые выводы dumpsys / pm list — в evidence/PB-NL3/.
# Guard: PB_DEV_APK.
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T37"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"
source "$(cd "$(dirname "$0")/../../scripts" && pwd)/adb_cmd.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }
TOKEN="${ACCEPTANCE_TOKEN_A:?env not set}"
[ -n "$TOKEN" ] || { echo "SKIP: no acceptance_a token"; exit 0; }
[ -n "${PB_DEV_APK:-}" ] && [ -f "${PB_DEV_APK:-/nonexistent}" ] || { echo "SKIP: PB_DEV_APK not provided"; exit 0; }

SERIAL=$(python3 -c "import yaml; print(yaml.safe_load(open('/etc/phonebroker/broker.yaml'))['adb']['serial'])")
REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
EV_DIR="$REPO_ROOT/evidence/PB-NL3"
mkdir -p "$EV_DIR"

# user0_installed <dumpsys_file>: print "true"/"false"/"missing" from the User 0
# per-user state. On this XSpace (HyperOS 15) device the per-user state is
# INLINE on the "User 0:" line:
#     User 0: ceDataInode=... installed=true ... stopped=...
# so read `installed=` from that line itself. (A bare later "User 0:" detail
# header has no `installed=`, so matching `User 0:.*installed=` skips it.)
user0_installed() {
    local line
    line=$(grep -m1 -E 'User 0:.*installed=(true|false)' "$1" 2>/dev/null || true)
    if echo "$line" | grep -q 'installed=true'; then
        echo true
    elif echo "$line" | grep -q 'installed=false'; then
        echo false
    else
        echo missing
    fi
}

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

# 2. Dev lease
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":300}')
CODE=$(echo "$RESP" | tail -1); BODY=$(echo "$RESP" | head -n -1)
[ "$CODE" = "201" ] || { echo "FAIL: lease expected 201, got $CODE: $BODY"; exit 1; }
LEASE_ID=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")

# 3. Install (broker: adb install -r -t --user 0)
APP_PKG=$(curl -sS -X POST "$BASE/lease/$LEASE_ID/dev/install" \
    -H "Authorization: Bearer $TOKEN" -F "apk=@$PB_DEV_APK" \
    | python3 -c "import json,sys; print(json.load(sys.stdin)['package'])")
echo "  installed: $APP_PKG"

# 4. Raw: dumpsys — User 0 must be installed=true
adb_cmd -s "$SERIAL" shell "dumpsys package $APP_PKG" 2>/dev/null | tr -d '\r' \
    > "$EV_DIR/t37_dumpsys_after_install.txt"
U0=$(user0_installed "$EV_DIR/t37_dumpsys_after_install.txt")
echo "  dumpsys after install: User 0 installed=$U0"
[ "$U0" = "true" ] || { echo "FAIL: expected User 0 installed=true after install (got $U0)"; exit 1; }

# 5. Raw: pm list packages --user 0 must contain the package
adb_cmd -s "$SERIAL" shell "pm list packages --user 0" 2>/dev/null | tr -d '\r' \
    > "$EV_DIR/t37_pm_list_user0_after_install.txt"
grep -qx "package:$APP_PKG" "$EV_DIR/t37_pm_list_user0_after_install.txt" \
    || { echo "FAIL: pm list packages --user 0 does not contain $APP_PKG after install"; exit 1; }
echo "  pm list --user 0 after install: package present: OK"

# 6. Uninstall via API (broker runs pm uninstall --user 0 + dumpsys post-check)
U=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LEASE_ID/dev/uninstall" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d "{\"package\":\"$APP_PKG\"}")
U_CODE=$(echo "$U" | tail -1); U_BODY=$(echo "$U" | head -n -1)
echo "  uninstall: HTTP $U_CODE"
[ "$U_CODE" = "200" ] || { echo "FAIL: uninstall expected 200, got $U_CODE: $U_BODY"; exit 1; }
# (cleanup's reinstall-guarded uninstall will 403 → || true; ownership is gone)

# 7. Raw: dumpsys — User 0 must be installed=false (or section gone)
adb_cmd -s "$SERIAL" shell "dumpsys package $APP_PKG" 2>/dev/null | tr -d '\r' \
    > "$EV_DIR/t37_dumpsys_after_uninstall.txt"
U0=$(user0_installed "$EV_DIR/t37_dumpsys_after_uninstall.txt")
echo "  dumpsys after uninstall: User 0 installed=$U0"
case "$U0" in
    false|missing) echo "  User 0 no longer installed: OK" ;;
    *) echo "FAIL: expected User 0 installed=false/missing after uninstall (got $U0)"; exit 1 ;;
esac

# 8. Raw: pm list packages --user 0 must NOT contain the package
adb_cmd -s "$SERIAL" shell "pm list packages --user 0" 2>/dev/null | tr -d '\r' \
    > "$EV_DIR/t37_pm_list_user0_after_uninstall.txt"
if grep -qx "package:$APP_PKG" "$EV_DIR/t37_pm_list_user0_after_uninstall.txt"; then
    echo "FAIL: pm list packages --user 0 still contains $APP_PKG after uninstall"; exit 1
fi
echo "  pm list --user 0 after uninstall: package absent: OK"

echo "PASS: T37 dev package ops scoped to User 0 (install/uninstall/list verified, raw in evidence/PB-NL3/)"
