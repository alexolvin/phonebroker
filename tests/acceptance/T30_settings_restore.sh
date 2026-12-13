#!/usr/bin/env bash
# T30: screen_timeout + media_volume + app_locale — после КАЖДОГО пути завершения
#      лиза (DELETE; heartbeat-таймаут; старт maintenance) все три значения восстановлены.
# TZ T26. Guard: PB_DEV_APK (app_locale требует владение пакетом).
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T30"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"
source "$(cd "$(dirname "$0")/../../scripts" && pwd)/adb_cmd.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

TOKEN="${ACCEPTANCE_TOKEN_A:?env not set}"
[ -n "$TOKEN" ] || { echo "SKIP: no acceptance_a token"; exit 0; }
[ -n "${PB_DEV_APK:-}" ] && [ -f "${PB_DEV_APK:-/nonexistent}" ] || { echo "SKIP: PB_DEV_APK not provided"; exit 0; }
OWNER_TOKEN="${PHONEBROKER_TOKEN_OWNER:-$(grep '^PHONEBROKER_TOKEN_OWNER=' /etc/phonebroker/env 2>/dev/null | cut -d= -f2-)}"
[ -n "$OWNER_TOKEN" ] || { echo "SKIP: no owner token"; exit 0; }

SERIAL=$(python3 -c "import yaml; print(yaml.safe_load(open('/etc/phonebroker/broker.yaml'))['adb']['serial'])")

# --- independent device readers ---
get_st()  { adb_cmd -s "$SERIAL" shell settings get system screen_off_timeout 2>/dev/null | tr -d '\r'; }
get_vol() { adb_cmd -s "$SERIAL" shell cmd media_session volume --stream 3 --get 2>/dev/null \
    | python3 -c 'import sys,re; s=sys.stdin.read(); m=re.search(r"volume is (\d+) in range", s) or re.search(r"current=(\d+)", s); print(m.group(1) if m else "")'; }
get_maxvol() { adb_cmd -s "$SERIAL" shell cmd media_session volume --stream 3 --get 2>/dev/null \
    | python3 -c 'import sys,re; s=sys.stdin.read(); m=re.search(r"range \[(\d+)\.\.(\d+)\]", s) or re.search(r"max=(\d+)", s); print(m.group(2) if m and m.lastindex==2 else m.group(1))'; }
get_locale() { adb_cmd -s "$SERIAL" shell cmd locale get-app-locales "$1" 2>/dev/null | tr -d '\r'; }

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

# --- helpers to set the 3 values via the broker on a given lease ---
set3() {  # $1 = lease_id
    local L="$1"
    curl -sS -X POST "$BASE/lease/$L/dev/screen_timeout" \
        -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
        -d "{\"ms\":$NEW_ST}" >/dev/null
    curl -sS -X POST "$BASE/lease/$L/dev/media_volume" \
        -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
        -d "{\"index\":$NEW_VOL}" >/dev/null
    curl -sS -X POST "$BASE/lease/$L/dev/app_locale" \
        -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
        -d "{\"package\":\"$APP_PKG\",\"locale\":\"$NEW_LOCALE\"}" >/dev/null
}

# verify the 3 values were actually changed (set took effect)
assert_changed() {
    local st vol loc
    st=$(get_st); vol=$(get_vol); loc=$(get_locale "$APP_PKG")
    [ "$st" != "$ORIG_ST" ]  || { echo "FAIL: screen_timeout not changed (still $st)"; exit 1; }
    [ "$vol" != "$ORIG_VOL" ] || { echo "FAIL: media_volume not changed (still $vol)"; exit 1; }
    echo "$loc" | grep -qF "$NEW_LOCALE" || { echo "FAIL: app_locale not changed (still: $loc)"; exit 1; }
    echo "  changed: st=$st vol=$vol locale=$loc"
}

# verify all 3 restored to originals (independent read)
assert_restored() {  # $1 = label
    local st vol loc
    st=$(get_st); vol=$(get_vol); loc=$(get_locale "$APP_PKG")
    [ "$st" = "$ORIG_ST" ]   || { echo "FAIL [$1]: screen_timeout $st != orig $ORIG_ST"; exit 1; }
    [ "$vol" = "$ORIG_VOL" ] || { echo "FAIL [$1]: media_volume $vol != orig $ORIG_VOL"; exit 1; }
    [ "$loc" = "$ORIG_LOCALE" ] || { echo "FAIL [$1]: app_locale '$loc' != orig '$ORIG_LOCALE'"; exit 1; }
    echo "  restored [$1]: st=$st vol=$vol locale=$loc (== originals)"
}

LEASE_ID=""
APP_PKG=""
MAINT_ACTIVE=""
cleanup() {
    if [ "$MAINT_ACTIVE" = "1" ]; then
        curl -sS -X POST "$BASE/maintenance/end" -H "Authorization: Bearer $OWNER_TOKEN" >/dev/null 2>&1 || true
    fi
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

# 2. Create a lease, install the debug app (ownership), capture baseline values
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":900}')
CODE=$(echo "$RESP" | tail -1); BODY=$(echo "$RESP" | head -n -1)
[ "$CODE" = "201" ] || { echo "FAIL: lease expected 201, got $CODE: $BODY"; exit 1; }
LEASE_ID=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
APP_PKG=$(curl -sS -X POST "$BASE/lease/$LEASE_ID/dev/install" \
    -H "Authorization: Bearer $TOKEN" -F "apk=@$PB_DEV_APK" \
    | python3 -c "import json,sys; print(json.load(sys.stdin)['package'])")
echo "  installed debug app: $APP_PKG (owned)"

# Baseline (original) values + choose different target values
ORIG_ST=$(get_st)
ORIG_VOL=$(get_vol)
ORIG_LOCALE=$(get_locale "$APP_PKG")
[ -n "$ORIG_ST" ]  || { echo "FAIL: could not read baseline screen_off_timeout"; exit 1; }
[ -n "$ORIG_VOL" ] || { echo "FAIL: could not read baseline media volume"; exit 1; }
echo "  baseline: st=$ORIG_ST vol=$ORIG_VOL locale='$ORIG_LOCALE'"

MAX_VOL=$(get_maxvol)
NEW_ST=600000;  [ "$ORIG_ST" = "600000" ] && NEW_ST=120000
NEW_VOL=0;      [ "$ORIG_VOL" = "0" ] && NEW_VOL="$MAX_VOL"
NEW_LOCALE="en-US"; echo "$ORIG_LOCALE" | grep -qi "en" && NEW_LOCALE="ru-RU"
echo "  targets:  st=$NEW_ST vol=$NEW_VOL locale=$NEW_LOCALE"

# release this install-lease (no settings were set; ownership persists)
curl -sS -X DELETE "$BASE/lease/$LEASE_ID" -H "Authorization: Bearer $TOKEN" >/dev/null
LEASE_ID=""
sleep 1

# ===== PATH A: DELETE =====
echo "=== PATH A: DELETE lease ==="
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":900}')
LEASE_ID=$(echo "$RESP" | head -n -1 | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
set3 "$LEASE_ID"
assert_changed
curl -sS -X DELETE "$BASE/lease/$LEASE_ID" -H "Authorization: Bearer $TOKEN" >/dev/null
LEASE_ID=""
assert_restored "DELETE"

# ===== PATH B: heartbeat-timeout (no heartbeat, ~60s) =====
echo "=== PATH B: heartbeat-timeout (~65s wait) ==="
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":900}')
LEASE_ID=$(echo "$RESP" | head -n -1 | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
set3 "$LEASE_ID"
assert_changed
ST=""
end_ts=$((SECONDS + 90))
while [ "$SECONDS" -lt "$end_ts" ]; do
    ST=$(curl -sS "$BASE/lease/$LEASE_ID" -H "Authorization: Bearer $TOKEN" \
        | python3 -c 'import json,sys; print(json.load(sys.stdin).get("status",""))' 2>/dev/null || true)
    [ "$ST" = "revoked" ] && break
    sleep 2
done
[ "$ST" = "revoked" ] || { echo "FAIL: lease not revoked by heartbeat-timeout (status=$ST)"; exit 1; }
echo "  lease revoked (heartbeat-timeout)"
assert_restored "heartbeat"

# ===== PATH C: maintenance-start =====
echo "=== PATH C: maintenance-start ==="
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":900}')
LEASE_ID=$(echo "$RESP" | head -n -1 | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
set3 "$LEASE_ID"
assert_changed
MAINT_ACTIVE="1"
curl -sS -X POST "$BASE/maintenance/start" -H "Authorization: Bearer $OWNER_TOKEN" >/dev/null
# lease is revoked by maintenance-start; settings restored synchronously
assert_restored "maintenance"
curl -sS -X POST "$BASE/maintenance/end" -H "Authorization: Bearer $OWNER_TOKEN" >/dev/null
MAINT_ACTIVE=""
LEASE_ID=""
sleep 1

echo "PASS: T30 all 3 settings restored after DELETE / heartbeat-timeout / maintenance-start"
