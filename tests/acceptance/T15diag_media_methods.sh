#!/usr/bin/env bash
# T15-diag: Media library registration methods diagnostic.
# Each method is checked on a file uploaded IMMEDIATELY before it, so the
# result is not contaminated by auto-indexing during a long initial wait.
# Run separately (not in every acceptance run): sudo make acceptance-diag
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T15-diag"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"
source "$(cd "$(dirname "$0")/../../scripts" && pwd)/adb_cmd.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

SERIAL=$(python3 -c "import yaml; print(yaml.safe_load(open('/etc/phonebroker/broker.yaml'))['adb']['serial'])")
MEDIA_ROOT="/sdcard/Pictures/phonebroker"
RUN_ID="t15diag-$$"
MEDIA_DIR="$MEDIA_ROOT/$RUN_ID"
REL_PREFIX="Pictures/phonebroker/$RUN_ID"

# Test files dir: owned by phonebroker, 700
TMPDIR="/var/lib/phonebroker/tmp/$RUN_ID"
mkdir -p "$TMPDIR"
chown phonebroker:phonebroker "$TMPDIR"
chmod 700 "$TMPDIR"

cleanup() {
    adb_cmd -s "$SERIAL" shell "rm -rf $MEDIA_DIR" 2>/dev/null || true
    adb_cmd -s "$SERIAL" shell "content delete --uri content://media/external/images/media --where \"relative_path LIKE '$REL_PREFIX/%'\"" 2>/dev/null || true
    rm -rf "$TMPDIR"
}
trap cleanup EXIT

wait_healthy

# Create test images (one per method)
python3 - "$TMPDIR" <<'PYEOF'
import base64, sys
d = sys.argv[1]
jpg = base64.b64decode("/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAAAP/EABQQAQAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q==")
png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAAABJRU5ErkJggg==")
open(f"{d}/a_auto.jpg", "wb").write(jpg)
open(f"{d}/b2_component.png", "wb").write(png)
open(f"{d}/b1_broadcast.png", "wb").write(png)
PYEOF

# check_file NAME: 1 if the media library has a file named NAME under our prefix.
check_file() {
    adb_cmd -s "$SERIAL" shell \
        "content query --uri content://media/external/images/media --projection _display_name --where \"relative_path LIKE '$REL_PREFIX/%'\"" 2>&1 \
        | grep -q "$1"
}

# ─── Method auto: upload, wait 15 s, check ────────────────────────────────
echo "=== auto: auto-indexing (wait 15 s) ==="
adb_cmd -s "$SERIAL" shell "mkdir -p $MEDIA_DIR/auto"
adb_cmd -s "$SERIAL" push "$TMPDIR/a_auto.jpg" "$MEDIA_DIR/auto/"
echo "uploaded a_auto.jpg, waiting 15 s..."
sleep 15
if check_file "a_auto.jpg"; then RESULT_AUTO="found"; else RESULT_AUTO="not found"; fi

# ─── Method b2: upload, am broadcast -n pkg/MediaReceiver, check ─────────
echo ""
echo "=== b2: am broadcast with explicit component ==="
MEDIA_PKG=$(adb_cmd -s "$SERIAL" shell "pm list packages" 2>&1 | grep "providers.media" | head -1 | sed 's/^package://' || true)
echo "media package: $MEDIA_PKG"
adb_cmd -s "$SERIAL" shell "mkdir -p $MEDIA_DIR/b2"
adb_cmd -s "$SERIAL" push "$TMPDIR/b2_component.png" "$MEDIA_DIR/b2/"
B2_PATH="$MEDIA_DIR/b2/b2_component.png"
echo "uploaded b2_component.png, broadcasting..."
OUT_B2=$(adb_cmd -s "$SERIAL" shell \
    "am broadcast -n $MEDIA_PKG/com.android.providers.media.MediaReceiver -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d file://$B2_PATH" 2>&1)
echo "cmd: am broadcast -n $MEDIA_PKG/.../MediaReceiver -d file://$B2_PATH"
echo "$OUT_B2"
sleep 5
if check_file "b2_component.png"; then RESULT_B2="found"; else RESULT_B2="not found"; fi

# ─── Method b1: upload, am broadcast -a, check ────────────────────────────
echo ""
echo "=== b1: am broadcast MEDIA_SCANNER_SCAN_FILE ==="
adb_cmd -s "$SERIAL" shell "mkdir -p $MEDIA_DIR/b1"
adb_cmd -s "$SERIAL" push "$TMPDIR/b1_broadcast.png" "$MEDIA_DIR/b1/"
B1_PATH="$MEDIA_DIR/b1/b1_broadcast.png"
echo "uploaded b1_broadcast.png, broadcasting..."
OUT_B1=$(adb_cmd -s "$SERIAL" shell \
    "am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d file://$B1_PATH" 2>&1)
echo "cmd: am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d file://$B1_PATH"
echo "$OUT_B1"
sleep 5
if check_file "b1_broadcast.png"; then RESULT_B1="found"; else RESULT_B1="not found"; fi

# ─── Summary ─────────────────────────────────────────────────────────────
echo ""
echo "=== Summary ==="
printf "%-6s %-55s %s\n" "method" "command" "result"
printf "%-6s %-55s %s\n" "auto" "auto-indexing (wait 15 s)" "$RESULT_AUTO"
printf "%-6s %-55s %s\n" "b2" "am broadcast -n <pkg>/MediaReceiver" "$RESULT_B2"
printf "%-6s %-55s %s\n" "b1" "am broadcast MEDIA_SCANNER_SCAN_FILE" "$RESULT_B1"

echo ""
echo "PASS: T15-diag media methods diagnostic"
