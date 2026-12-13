#!/usr/bin/env bash
# T22: Изоляция клиентов. Второй dev-клиент (B) не может clear_data/uninstall/
#      instrument пакет, которым владеет первый (A) → 403.
# TZ T18 (поправка §5: «непиннутый сертификат» → «изоляция клиентов»).
# Пакет-носитель: ADBKeyBoard (uninstall → A install via broker → owned by A).
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T22"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"
source "$(cd "$(dirname "$0")/../../scripts" && pwd)/adb_cmd.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

TOKEN_A="${ACCEPTANCE_TOKEN_A:?env not set}"
TOKEN_B="${ACCEPTANCE_TOKEN_B:?env not set}"
[ -n "$TOKEN_A" ] && [ -n "$TOKEN_B" ] || { echo "SKIP: no acceptance tokens"; exit 0; }

SERIAL=$(python3 -c "import yaml; print(yaml.safe_load(open('/etc/phonebroker/broker.yaml'))['adb']['serial'])")
APK="$(cd "$(dirname "$0")/../../assets" && pwd)/ADBKeyBoard.apk"
PKG="com.android.adbkeyboard"
[ -f "$APK" ] || { echo "FAIL: APK not found: $APK"; exit 1; }

wait_healthy

# 1. Add BOTH acceptance_a and acceptance_b to dev.allowed_clients, PRESERVING
#    real clients (PBU6). Back up + restore the original list at cleanup.
dev_clients_backup /tmp/t22_clients.json
python3 - <<'PYEOF'
import yaml
p = "/etc/phonebroker/broker.yaml"
with open(p) as f: cfg = yaml.safe_load(f) or {}
dev = cfg.setdefault("dev", {})
ac = list(dev.get("allowed_clients") or [])
for c in ("acceptance_a", "acceptance_b"):
    if c not in ac: ac.append(c)
dev["allowed_clients"] = ac
with open(p, "w") as f: yaml.safe_dump(cfg, f, default_flow_style=False)
print("  dev.allowed_clients:", dev["allowed_clients"])
PYEOF
systemctl restart phonebroker
sleep 3
wait_healthy

cleanup() {
    # Restore: A installs ownership is gone after A's uninstall below;
    # ensure ADBKeyBoard is back on the device and no dev ownership remains.
    python3 - <<'PYEOF' 2>/dev/null || true
import sqlite3
try:
    conn = sqlite3.connect("/var/lib/phonebroker/phonebroker.db")
    conn.execute("DELETE FROM dev_packages WHERE package=?", ("com.android.adbkeyboard",))
    conn.commit(); conn.close()
except Exception as e:
    print("  cleanup db:", e)
PYEOF
    dev_clients_restore /tmp/t22_clients.json
    rm -f /tmp/t22_clients.json
    # Restore ADBKeyBoard on the device if absent
    if ! adb_cmd -s "$SERIAL" shell pm list packages "$PKG" 2>/dev/null | grep -q "$PKG"; then
        adb_cmd 60 -s "$SERIAL" install -r "$APK" 2>/dev/null || true
    fi
    systemctl restart phonebroker 2>/dev/null || true
}
trap cleanup EXIT

# 2. Baseline: uninstall ADBKeyBoard so A can install it via broker (owned)
adb_cmd 60 -s "$SERIAL" uninstall "$PKG" >/dev/null 2>&1 || true
echo "  baseline: $PKG removed for broker install"

# 3. A: active lease → install → owned by A
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN_A" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":120}')
CODE=$(echo "$RESP" | tail -1); BODY=$(echo "$RESP" | head -n -1)
[ "$CODE" = "201" ] || { echo "FAIL: A lease expected 201, got $CODE: $BODY"; exit 1; }
LA=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
echo "  A lease: $LA"

INST=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LA/dev/install" \
    -H "Authorization: Bearer $TOKEN_A" -F "apk=@$APK")
I_CODE=$(echo "$INST" | tail -1); I_BODY=$(echo "$INST" | head -n -1)
echo "  A dev/install: HTTP $I_CODE"
[ "$I_CODE" = "200" ] || { echo "FAIL: A install expected 200, got $I_CODE: $I_BODY"; exit 1; }
echo "$I_BODY" | python3 -c "import json,sys; d=json.load(sys.stdin); assert d.get('package')=='com.android.adbkeyboard', f'bad package: {d}'"

# A ends lease (ownership persists in dev_packages)
curl -sS -X DELETE "$BASE/lease/$LA" -H "Authorization: Bearer $TOKEN_A" >/dev/null
echo "  A lease ended; ownership retained"

# 4. B: active lease → operate on A's package → all 403
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN_B" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":120}')
CODE=$(echo "$RESP" | tail -1); BODY=$(echo "$RESP" | head -n -1)
[ "$CODE" = "201" ] || { echo "FAIL: B lease expected 201, got $CODE: $BODY"; exit 1; }
LB=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
echo "  B lease: $LB"

check_403() {
    local op="$1"; local payload="$2"
    local out code body
    out=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LB/dev/$op" \
        -H "Authorization: Bearer $TOKEN_B" -H "Content-Type: application/json" \
        -d "$payload")
    code=$(echo "$out" | tail -1); body=$(echo "$out" | head -n -1)
    echo "  B dev/$op: HTTP $code"
    [ "$code" = "403" ] || { echo "FAIL: dev/$op expected 403, got $code: $body"; exit 1; }
}
check_403 "clear_data"  "{\"package\":\"$PKG\"}"
check_403 "uninstall"   "{\"package\":\"$PKG\"}"
check_403 "instrument"  "{\"test_package\":\"$PKG\"}"

# B ends lease
curl -sS -X DELETE "$BASE/lease/$LB" -H "Authorization: Bearer $TOKEN_B" >/dev/null

# 5. A: uninstall to release ownership + remove package from device
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN_A" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":120}')
CODE=$(echo "$RESP" | tail -1); BODY=$(echo "$RESP" | head -n -1)
[ "$CODE" = "201" ] || { echo "FAIL: A lease (2) expected 201, got $CODE: $BODY"; exit 1; }
LA=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
UN=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LA/dev/uninstall" \
    -H "Authorization: Bearer $TOKEN_A" -H "Content-Type: application/json" \
    -d "{\"package\":\"$PKG\"}")
U_CODE=$(echo "$UN" | tail -1); U_BODY=$(echo "$UN" | head -n -1)
echo "  A dev/uninstall: HTTP $U_CODE"
[ "$U_CODE" = "200" ] || { echo "FAIL: A uninstall expected 200, got $U_CODE: $U_BODY"; exit 1; }
curl -sS -X DELETE "$BASE/lease/$LA" -H "Authorization: Bearer $TOKEN_A" >/dev/null

echo "PASS: T22 client isolation (B → 403 on A's package: clear_data/uninstall/instrument)"
