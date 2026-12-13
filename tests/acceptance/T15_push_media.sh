#!/usr/bin/env bash
# T15: push_media — push 2 files, verify visible in the media library,
#      then after lease end verify the directory + media entries are gone.
# Run as root: sudo make acceptance
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T15"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"
source "$(cd "$(dirname "$0")/../../scripts" && pwd)/adb_cmd.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

TOKEN="${ACCEPTANCE_TOKEN_A:?}"
OWNER_TOKEN="${PHONEBROKER_TOKEN_OWNER:?}"
PLATFORM="acceptance_test"
LEASE_ID=""
TMPDIR=""
MEDIA_ROOT="/sdcard/DCIM/Camera/phonebroker"
SERIAL=$(python3 -c "import yaml; print(yaml.safe_load(open('/etc/phonebroker/broker.yaml'))['adb']['serial'])")

cleanup() {
    if [ -n "$TMPDIR" ]; then
        rm -rf "$TMPDIR"
    fi
    if [ -n "$LEASE_ID" ]; then
        curl -sS -X DELETE "$BASE/lease/$LEASE_ID" \
            -H "Authorization: Bearer $TOKEN" >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

wait_healthy

# Get an active lease
RESP=$(curl_check -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -d "{\"platform\":\"$PLATFORM\",\"operation\":\"T15-test\",\"priority\":\"background\",\"max_duration_s\":120}")
LEASE_ID=$(echo "$RESP" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
STATUS=$(echo "$RESP" | python3 -c "import json,sys; print(json.load(sys.stdin)['status'])")
[ "$STATUS" = "active" ] || { echo "FAIL: no active lease (got $STATUS)" >&2; exit 1; }

MEDIA_DIR="$MEDIA_ROOT/$LEASE_ID"

# Create 2 small valid test images (1x1 JPEG + PNG)
TMPDIR=$(mktemp -d)
python3 - "$TMPDIR" <<'PYEOF'
import base64, sys
d = sys.argv[1]
png = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)
jpg = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q=="
)
open(f"{d}/a.jpg", "wb").write(jpg)
open(f"{d}/b.png", "wb").write(png)
PYEOF

# 1. Push 2 files (registration is synchronous — the response reports the method)
PUSH_RESP=$(curl_check -X POST "$BASE/lease/$LEASE_ID/ops/push_media" \
    -H "Authorization: Bearer $TOKEN" \
    -F "files=@$TMPDIR/a.jpg" \
    -F "files=@$TMPDIR/b.png")
echo "$PUSH_RESP" | python3 -c "
import json, sys
data = json.load(sys.stdin)
assert sorted(data['pushed']) == ['a.jpg', 'b.png'], f'bad pushed: {data[\"pushed\"]}'
print(f'  pushed: {sorted(data[\"pushed\"])}')
print(f'  registered via method: {data[\"method\"]}')
"
METHOD=$(echo "$PUSH_RESP" | python3 -c "import json,sys; print(json.load(sys.stdin)['method'])")

# 2. Verify visible in the media library (registered synchronously — short wait)
COUNT=0
for _ in $(seq 1 20); do
    COUNT=$(curl_check "$BASE/diagnostics/media?path=$MEDIA_DIR" \
        -H "Authorization: Bearer $OWNER_TOKEN" \
        | python3 -c "import json,sys; print(len(json.load(sys.stdin)['entries']))")
    [ "$COUNT" -ge 2 ] && break
    sleep 1
done
[ "$COUNT" -ge 2 ] || { echo "FAIL: files not in media library after 20s (count=$COUNT)" >&2; exit 1; }
curl_check "$BASE/diagnostics/media?path=$MEDIA_DIR" \
    -H "Authorization: Bearer $OWNER_TOKEN" | python3 -c "
import json, sys
names = sorted(e['_display_name'] for e in json.load(sys.stdin)['entries'])
assert names == ['a.jpg', 'b.png'], f'bad media entries: {names}'
print(f'  media library: {names}')
"

# 3. End the lease (triggers media cleanup)
curl -sS -X DELETE "$BASE/lease/$LEASE_ID" -H "Authorization: Bearer $TOKEN" >/dev/null
LEASE_ID=""

# 4. Verify directory + media entries are gone (re-scan is async — wait up to 20s)
COUNT=999
for _ in $(seq 1 20); do
    COUNT=$(curl_check "$BASE/diagnostics/media?path=$MEDIA_ROOT" \
        -H "Authorization: Bearer $OWNER_TOKEN" \
        | python3 -c "import json,sys; print(len(json.load(sys.stdin)['entries']))")
    [ "$COUNT" -eq 0 ] && break
    sleep 1
done
[ "$COUNT" -eq 0 ] || { echo "FAIL: media entries still present after lease end (count=$COUNT)" >&2; exit 1; }
echo "  media library after lease end: empty"

# 5. Verify the media directory is removed from the phone
DIR_GONE=0
for _ in $(seq 1 5); do
    if ! adb_cmd -s "$SERIAL" shell "ls -d $MEDIA_DIR" 2>/dev/null | grep -q "$MEDIA_DIR"; then
        DIR_GONE=1
        break
    fi
    sleep 1
done
[ "$DIR_GONE" -eq 1 ] || { echo "FAIL: media directory still present after lease end: $MEDIA_DIR" >&2; exit 1; }
echo "  media directory after lease end: removed"

echo "PASS: T15 push_media (push → visible in media library → cleanup) [method=$METHOD]"
