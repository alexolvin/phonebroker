#!/usr/bin/env bash
# T3: interactive beats background in queue.
# Occupy the phone, queue one background and one interactive request,
# release the occupier — the interactive request must be promoted first,
# then the background one.
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T3"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"

TOKEN_A="${ACCEPTANCE_TOKEN_A:?}"
TOKEN_B="${ACCEPTANCE_TOKEN_B:?}"
PLATFORM="acceptance_test"

OCCUPY_ID=""
BG_ID=""
INT_ID=""

cleanup() {
    for id in "$INT_ID" "$BG_ID" "$OCCUPY_ID"; do
        [ -n "$id" ] || continue
        curl -sS -X DELETE "$BASE/lease/$id" -H "Authorization: Bearer $TOKEN_A" >/dev/null 2>&1 || \
        curl -sS -X DELETE "$BASE/lease/$id" -H "Authorization: Bearer $TOKEN_B" >/dev/null 2>&1 || true
    done
}
trap cleanup EXIT

wait_healthy

# Occupy the phone
RESP=$(curl_check -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN_A" \
    -H "Content-Type: application/json" \
    -d "{\"platform\":\"$PLATFORM\",\"operation\":\"T3-occupy\",\"priority\":\"background\",\"max_duration_s\":30}")
OCCUPY_ID=$(echo "$RESP" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
[ "$(echo "$RESP" | python3 -c "import json,sys; print(json.load(sys.stdin)['status'])")" = "active" ] || {
    echo "FAIL: occupier not active: $RESP" >&2; exit 1; }

# Queue a background lease
RESP=$(curl -sS -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN_B" \
    -H "Content-Type: application/json" \
    -d "{\"platform\":\"$PLATFORM\",\"operation\":\"T3-bg\",\"priority\":\"background\",\"max_duration_s\":30}")
BG_ID=$(echo "$RESP" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
[ "$(echo "$RESP" | python3 -c "import json,sys; print(json.load(sys.stdin)['status'])")" = "waiting" ] || {
    echo "FAIL: bg lease not waiting: $RESP" >&2; exit 1; }

sleep 1

# Queue an interactive lease (should go before bg)
RESP=$(curl -sS -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN_B" \
    -H "Content-Type: application/json" \
    -d "{\"platform\":\"$PLATFORM\",\"operation\":\"T3-int\",\"priority\":\"interactive\",\"max_duration_s\":60}")
INT_ID=$(echo "$RESP" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
[ "$(echo "$RESP" | python3 -c "import json,sys; print(json.load(sys.stdin)['status'])")" = "waiting" ] || {
    echo "FAIL: int lease not waiting: $RESP" >&2; exit 1; }

# Release the occupier → the interactive lease must be promoted first
curl -sS -X DELETE "$BASE/lease/$OCCUPY_ID" -H "Authorization: Bearer $TOKEN_A" >/dev/null
OCCUPY_ID=""

STATUS=""
for _ in $(seq 1 15); do
    STATUS=$(curl -sS "$BASE/lease/$INT_ID" -H "Authorization: Bearer $TOKEN_B" \
        | python3 -c "import json,sys; print(json.load(sys.stdin)['status'])" 2>/dev/null || echo "")
    [ "$STATUS" = "active" ] && break
    sleep 1
done
[ "$STATUS" = "active" ] || { echo "FAIL: interactive lease not promoted (status=$STATUS)" >&2; exit 1; }
echo "OK: interactive promoted before background"

# Release the interactive lease → the background one must be promoted
curl -sS -X DELETE "$BASE/lease/$INT_ID" -H "Authorization: Bearer $TOKEN_B" >/dev/null
INT_ID=""

STATUS=""
for _ in $(seq 1 15); do
    STATUS=$(curl -sS "$BASE/lease/$BG_ID" -H "Authorization: Bearer $TOKEN_B" \
        | python3 -c "import json,sys; print(json.load(sys.stdin)['status'])" 2>/dev/null || echo "")
    [ "$STATUS" = "active" ] && break
    sleep 1
done
[ "$STATUS" = "active" ] || { echo "FAIL: background lease not promoted (status=$STATUS)" >&2; exit 1; }
echo "OK: background promoted after interactive"

curl -sS -X DELETE "$BASE/lease/$BG_ID" -H "Authorization: Bearer $TOKEN_B" >/dev/null
BG_ID=""

echo "PASS: T3 priority test (interactive before background, both promoted)"
