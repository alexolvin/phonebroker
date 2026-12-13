#!/usr/bin/env bash
# T21: dev-установка настоящего ADBKeyBoard.apk (пакет установлен для User 0,
#      но НЕ через брокер) → 409 package_not_owned; версия не изменилась.
#      Устройство с XSpace (user 999): «установлен» определяется для User 0
#      по `dumpsys package` (секция Users), НЕ по `pm list packages` (на этом
#      устройстве pm без --user отражает вызывающего пользователя, а не User 0).
#      Если пакет не установлен для User 0 (дрейф per-user состояния) — тест
#      сначала нормализует состояние raw-установкой `install --user 0`.
#      Сырые выводы dumpsys / pm list — в evidence/PB-NL3/.
# TZ T17 (поправка §5: 422 → 409).
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T21"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"
source "$(cd "$(dirname "$0")/../../scripts" && pwd)/adb_cmd.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

TOKEN="${ACCEPTANCE_TOKEN_A:?env not set}"
[ -n "$TOKEN" ] || { echo "SKIP: no acceptance_a token"; exit 0; }

SERIAL=$(python3 -c "import yaml; print(yaml.safe_load(open('/etc/phonebroker/broker.yaml'))['adb']['serial'])")
APK="$(cd "$(dirname "$0")/../../assets" && pwd)/ADBKeyBoard.apk"
PKG="com.android.adbkeyboard"
REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
EV_DIR="$REPO_ROOT/evidence/PB-NL3"
mkdir -p "$EV_DIR"
[ -f "$APK" ] || { echo "FAIL: APK not found: $APK"; exit 1; }

# user0_installed <dumpsys_file>: print "true"/"false"/"missing" from the User 0
# per-user state. On this XSpace (HyperOS 15) device the per-user state is
# INLINE on the "User 0:" line (`User 0: ... installed=true ...`); read
# `installed=` from that line. A later bare "User 0:" detail header carries no
# `installed=`, so `User 0:.*installed=` skips it.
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

version_name() {
    python3 -c "
import sys
vn = ''
for line in sys.stdin:
    if 'versionName=' in line:
        vn = line.strip().split('versionName=')[1].split()[0]
        break
print(vn)
" < "$1"
}

wait_healthy

# 1. Add acceptance_a to dev.allowed_clients (restart)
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
cleanup() {
    if [ -n "$LEASE_ID" ]; then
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

# 2. Baseline: raw dumpsys + pm list --user 0 → evidence; User 0 state is authoritative
adb_cmd -s "$SERIAL" shell "dumpsys package $PKG" 2>/dev/null | tr -d '\r' \
    > "$EV_DIR/t21_dumpsys_before.txt"
adb_cmd -s "$SERIAL" shell "pm list packages --user 0" 2>/dev/null | tr -d '\r' \
    > "$EV_DIR/t21_pm_list_user0_before.txt"
BEFORE_U0=$(user0_installed "$EV_DIR/t21_dumpsys_before.txt")
BEFORE_VN=$(version_name "$EV_DIR/t21_dumpsys_before.txt")
echo "  baseline: User 0 installed=$BEFORE_U0 versionName=$BEFORE_VN"

# 3. Normalize per-user state: if not installed for User 0 → raw install --user 0.
#    adb runs as the phonebroker user (cannot read the invoking user's home dir, 0750), so stage a
#    world-readable APK copy; and the MIUI "Install via USB" dialog needs a tap,
#    so wake + unlock + HOME, then tap the Install button while the install runs
#    (mirrors the broker's install_apk_autoconfirm).
if [ "$BEFORE_U0" != "true" ]; then
    echo "  User 0 not installed (XSpace per-user drift) → raw install --user 0"
    # .apk suffix is required: adb install rejects files whose name does not end
    # in .apk/.apex ("filename doesn't end .apk or .apex").
    APK_TMP=$(mktemp -t pb-nl3-adbkb.XXXXXX.apk)
    cp "$APK" "$APK_TMP" && chmod 644 "$APK_TMP"
    adb_cmd -s "$SERIAL" shell input keyevent 224 || true   # WAKEUP
    sleep 1
    SWIPE=$(python3 -c "import yaml; s=(yaml.safe_load(open('/etc/phonebroker/broker.yaml')) or {}).get('unlock_swipe',{}); print('%s %s %s %s' % (s.get('x1',540), s.get('y1',2000), s.get('x2',540), s.get('y2',500)))" 2>/dev/null) || SWIPE="540 2000 540 500"
    adb_cmd -s "$SERIAL" shell input swipe $SWIPE || true
    sleep 1
    adb_cmd -s "$SERIAL" shell input keyevent 3 || true      # HOME
    sleep 1
    NORM_OUT=$(mktemp -t pb-nl3-adbkb.out.XXXXXX)
    ( adb_cmd 120 -s "$SERIAL" install -r -t --user 0 "$APK_TMP" > "$NORM_OUT" 2>&1 ) &
    NORM_PID=$!
    sleep 1.5
    adb_cmd -s "$SERIAL" shell input tap 160 1980 || true    # "Remember my choice"
    for _ in $(seq 1 24); do
        adb_cmd -s "$SERIAL" shell input tap 306 2100 || true   # "Install"
        adb_cmd -s "$SERIAL" shell input keyevent 224 || true   # keep screen awake
        sleep 0.5
        kill -0 "$NORM_PID" 2>/dev/null || break
    done
    wait "$NORM_PID" || true
    if ! grep -q "Success" "$NORM_OUT"; then
        echo "FAIL: normalization install failed: $(cat "$NORM_OUT")"
        rm -f "$APK_TMP" "$NORM_OUT"
        exit 1
    fi
    rm -f "$APK_TMP"
    adb_cmd -s "$SERIAL" shell "dumpsys package $PKG" 2>/dev/null | tr -d '\r' \
        > "$EV_DIR/t21_dumpsys_after_normalize.txt"
    rm -f "$NORM_OUT"
    BEFORE_U0=$(user0_installed "$EV_DIR/t21_dumpsys_after_normalize.txt")
    BEFORE_VN=$(version_name "$EV_DIR/t21_dumpsys_after_normalize.txt")
    [ "$BEFORE_U0" = "true" ] || { echo "FAIL: User 0 still not installed after normalization"; exit 1; }
    echo "  normalized: User 0 installed=true versionName=$BEFORE_VN"
fi

# 4. Create a device lease
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":120}')
CODE=$(echo "$RESP" | tail -1)
BODY=$(echo "$RESP" | head -n -1)
[ "$CODE" = "201" ] || { echo "FAIL: lease expected 201, got $CODE: $BODY"; exit 1; }
LEASE_ID=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
echo "  device lease: $LEASE_ID"

# 5. Install ADBKeyBoard.apk → 409 package_not_owned (installed for User 0, not broker-owned)
INST=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LEASE_ID/dev/install" \
    -H "Authorization: Bearer $TOKEN" \
    -F "apk=@$APK")
I_CODE=$(echo "$INST" | tail -1)
I_BODY=$(echo "$INST" | head -n -1)
echo "  dev/install: HTTP $I_CODE: $(mask_auth "$I_BODY")"
[ "$I_CODE" = "409" ] || { echo "FAIL: expected 409, got $I_CODE: $I_BODY"; exit 1; }
echo "$I_BODY" | python3 -c "import json,sys; d=json.load(sys.stdin); assert 'package_not_owned' in str(d).lower(), f'missing package_not_owned: {d}'"

# 6. Verify: raw dumpsys after — User 0 still installed, version unchanged
adb_cmd -s "$SERIAL" shell "dumpsys package $PKG" 2>/dev/null | tr -d '\r' \
    > "$EV_DIR/t21_dumpsys_after.txt"
AFTER_U0=$(user0_installed "$EV_DIR/t21_dumpsys_after.txt")
AFTER_VN=$(version_name "$EV_DIR/t21_dumpsys_after.txt")
[ "$AFTER_U0" = "true" ] || { echo "FAIL: User 0 installed changed: true -> $AFTER_U0"; exit 1; }
[ "$AFTER_VN" = "$BEFORE_VN" ] || { echo "FAIL: versionName changed: $BEFORE_VN -> $AFTER_VN"; exit 1; }
echo "  after 409: User 0 installed=true, versionName unchanged ($AFTER_VN)"

echo "PASS: T21 install not-owned → 409 (User 0 dumpsys + version unchanged, raw in evidence/PB-NL3/)"
