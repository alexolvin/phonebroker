#!/usr/bin/env bash
# T2: Lease without heartbeat is revoked after timeout.
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T2"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"

TOKEN="${ACCEPTANCE_TOKEN_A:?}"
PLATFORM="acceptance_test"

wait_healthy

# Request lease
RESP=$(curl_check -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -d "{\"platform\":\"$PLATFORM\",\"operation\":\"T2-test\",\"priority\":\"background\",\"max_duration_s\":30}")

LEASE_ID=$(echo "$RESP" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
STATUS=$(echo "$RESP" | python3 -c "import json,sys; print(json.load(sys.stdin)['status'])")

[ "$STATUS" = "active" ] || { echo "FAIL: expected active" >&2; exit 1; }

# Do NOT send heartbeat. Wait for timeout (heartbeat_timeout_s=60 + margin)
echo "Waiting for heartbeat timeout (65s)..."
sleep 65

# Check lease status
RESP=$(curl_check "$BASE/lease/$LEASE_ID" -H "Authorization: Bearer $TOKEN")
STATUS=$(echo "$RESP" | python3 -c "import json,sys; print(json.load(sys.stdin)['status'])")

[ "$STATUS" = "revoked" ] || { echo "FAIL: expected revoked, got $STATUS" >&2; exit 1; }

echo "PASS: T2 no-heartbeat revoke (status=$STATUS)"
