#!/usr/bin/env bash
# T9: ADB server restart — broker stays active (Wants=, not Requires=),
#     PID unchanged, phone_available false → true.
# Run as root: sudo make acceptance
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T9"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

wait_healthy

# Before: broker active, record PID, phone_available=true
BROKER_ACTIVE_BEFORE=$(systemctl is-active phonebroker)
[ "$BROKER_ACTIVE_BEFORE" = "active" ] || { echo "FAIL: broker not active before restart" >&2; exit 1; }
BROKER_PID_BEFORE=$(systemctl show -p MainPID --value phonebroker)
PHONE_BEFORE=$(curl_check "$BASE/health" | python3 -c "import json,sys; print(json.load(sys.stdin)['phone_available'])")
[ "$PHONE_BEFORE" = "True" ] || { echo "FAIL: phone_available not true before restart" >&2; exit 1; }
echo "before: broker=$BROKER_ACTIVE_BEFORE pid=$BROKER_PID_BEFORE phone_available=$PHONE_BEFORE"

# Restart ADB server (broker must stay active)
sysctl restart phonebroker-adb

# After: broker still active, same PID
BROKER_ACTIVE_AFTER=$(systemctl is-active phonebroker)
[ "$BROKER_ACTIVE_AFTER" = "active" ] || { echo "FAIL: broker not active after ADB restart" >&2; exit 1; }
BROKER_PID_AFTER=$(systemctl show -p MainPID --value phonebroker)
[ "$BROKER_PID_BEFORE" = "$BROKER_PID_AFTER" ] || { echo "FAIL: broker PID changed ($BROKER_PID_BEFORE → $BROKER_PID_AFTER)" >&2; exit 1; }
echo "after: broker=$BROKER_ACTIVE_AFTER pid=$BROKER_PID_AFTER"

# Wait for phone_available=true (up to 30 s)
PHONE_AFTER="False"
for _ in $(seq 1 30); do
    PHONE_AFTER=$(curl_check "$BASE/health" | python3 -c "import json,sys; print(json.load(sys.stdin)['phone_available'])")
    [ "$PHONE_AFTER" = "True" ] && break
    sleep 1
done
[ "$PHONE_AFTER" = "True" ] || { echo "FAIL: phone_available not true after ADB restart" >&2; exit 1; }

echo "PASS: T9 ADB restart (broker active, pid unchanged, phone_available=$PHONE_AFTER)"
