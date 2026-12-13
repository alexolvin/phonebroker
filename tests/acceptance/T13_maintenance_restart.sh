#!/usr/bin/env bash
# T13: Maintenance state survives broker restart (SQLite-persisted).
#   1. Start maintenance → restart broker → project lease gets 423.
#   2. Start maintenance → broker down past renew deadline → broker start
#      ends maintenance with result=broker_restart, queue resumed.
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T13"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"

TOKEN="${ACCEPTANCE_TOKEN_A:?}"
OWNER_TOKEN="${PHONEBROKER_TOKEN_OWNER:?}"
PLATFORM="acceptance_test"
DB_PATH="/var/lib/phonebroker/phonebroker.db"
LEASE_ID=""

cleanup() {
    if [ -n "$LEASE_ID" ]; then
        curl -sS -X DELETE "$BASE/lease/$LEASE_ID" -H "Authorization: Bearer $TOKEN" >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

request_lease() {
    curl -sS -o /dev/null -w "%{http_code}" -X POST "$BASE/lease" \
        -H "Authorization: Bearer $TOKEN" \
        -H "Content-Type: application/json" \
        -d "{\"platform\":\"$PLATFORM\",\"operation\":\"T13-test\",\"priority\":\"background\",\"max_duration_s\":30}"
}

wait_healthy

# ─── Part 1: maintenance survives broker restart ──────────────────────────

curl_check -X POST "$BASE/maintenance/start" \
    -H "Authorization: Bearer $OWNER_TOKEN" >/dev/null

sysctl restart phonebroker
wait_healthy

HTTP_CODE=$(request_lease)
[ "$HTTP_CODE" = "423" ] || { echo "FAIL: part1 expected 423 after restart, got $HTTP_CODE" >&2; exit 1; }

# ─── Part 2: expired renew deadline → broker_restart on startup ──────────

# Broker is down: renew cannot happen, deadline (60s) expires while stopped
sysctl stop phonebroker
sleep 65
sysctl start phonebroker
wait_healthy

HTTP_CODE=$(request_lease)
case "$HTTP_CODE" in
    201|202) : ;;
    *) echo "FAIL: part2 queue not resumed, got $HTTP_CODE" >&2; exit 1 ;;
esac

# Clean up the resumed lease (201 → active)
if [ "$HTTP_CODE" = "201" ]; then
    LEASE_ID=$(curl_check "$BASE/leases" -H "Authorization: Bearer $TOKEN" | \
        python3 -c "import json,sys; leases=json.load(sys.stdin); print([l['id'] for l in leases if l['status']=='active'][0])" 2>/dev/null || echo "")
fi

RESULT=$(python3 - "$DB_PATH" <<'EOF'
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
row = conn.execute(
    "SELECT result FROM journal WHERE action='maintenance_end' ORDER BY id DESC LIMIT 1"
).fetchone()
print(row[0] if row else "")
EOF
)
[ "$RESULT" = "broker_restart" ] || { echo "FAIL: expected maintenance_end result=broker_restart, got '$RESULT'" >&2; exit 1; }

echo "PASS: T13 maintenance restart"
