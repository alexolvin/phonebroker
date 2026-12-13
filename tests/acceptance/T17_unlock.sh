#!/usr/bin/env bash
# T17: lease start dismisses the keyguard (screen lock released).
# The phone is put to sleep (screen off); acquiring a lease makes
# reset_before_lease wake the phone and dismiss the keyguard. The keyguard
# state is verified via dumpsys window (mDreamingLockscreen).
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T17"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
source "$REPO_ROOT/scripts/adb_cmd.sh"

TOKEN="${ACCEPTANCE_TOKEN_A:?}"
PLATFORM="acceptance_test"
ETC_BROKER="/etc/phonebroker/broker.yaml"
SERIAL=$(python3 -c "import yaml; print(yaml.safe_load(open('$ETC_BROKER'))['adb']['serial'])")
LEASE_ID=""

cleanup() {
    if [ -n "$LEASE_ID" ]; then
        curl -sS -X DELETE "$BASE/lease/$LEASE_ID" -H "Authorization: Bearer $TOKEN" >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

keyguard_state() {
    adb_cmd -s "$SERIAL" shell "dumpsys window | grep mDreamingLockscreen" 2>/dev/null | head -1
}

wait_healthy

# 1. Verify the phone shows the keyguard on wake (test precondition)
adb_cmd -s "$SERIAL" shell input keyevent 223  # SLEEP
sleep 1
adb_cmd -s "$SERIAL" shell input keyevent 224  # WAKEUP
sleep 1
BEFORE=$(keyguard_state)
echo "[T17] before lease: $BEFORE"
echo "$BEFORE" | grep -q 'mDreamingLockscreen=true' || {
    echo "FAIL: keyguard not shown after WAKEUP (phone lock changed?): $BEFORE" >&2
    exit 1
}

# 2. Screen off again → the keyguard will re-appear when the lease wakes
#    the phone (this is the scenario reset_before_lease must handle)
adb_cmd -s "$SERIAL" shell input keyevent 223  # SLEEP
sleep 1

# 3. Acquire the lease: reset_before_lease wakes the phone (HOME/WAKEUP)
#    and must dismiss the keyguard
RESP=$(curl_check -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -d "{\"platform\":\"$PLATFORM\",\"operation\":\"T17-unlock\",\"priority\":\"interactive\",\"max_duration_s\":60}")
LEASE_ID=$(echo "$RESP" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
STATUS=$(echo "$RESP" | python3 -c "import json,sys; print(json.load(sys.stdin)['status'])")
[ "$STATUS" = "active" ] || { echo "FAIL: no active lease" >&2; exit 1; }

# 3. Verify: keyguard released after lease start
AFTER=$(keyguard_state)
echo "[T17] after lease: $AFTER"
echo "$AFTER" | grep -q 'mDreamingLockscreen=false' || {
    echo "FAIL: keyguard still shown after lease start: $AFTER" >&2
    exit 1
}

# 4. Release the lease
curl -sS -X DELETE "$BASE/lease/$LEASE_ID" -H "Authorization: Bearer $TOKEN" >/dev/null
LEASE_ID=""

echo "PASS: T17 keyguard dismissed at lease start (mDreamingLockscreen=false)"
