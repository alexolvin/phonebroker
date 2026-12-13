#!/usr/bin/env bash
# T31: screenrecord 5 c → mp4-артефакт; ffprobe длительность 5 ± 1 с.
# TZ T27. Пакет не нужен (package-less dev-лиз).
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T31"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"
source "$(cd "$(dirname "$0")/../../scripts" && pwd)/adb_cmd.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

TOKEN="${ACCEPTANCE_TOKEN_A:?env not set}"
[ -n "$TOKEN" ] || { echo "SKIP: no acceptance_a token"; exit 0; }
command -v ffprobe >/dev/null 2>&1 || { echo "SKIP: ffprobe not found"; exit 0; }

SERIAL=$(python3 -c "import yaml; print(yaml.safe_load(open('/etc/phonebroker/broker.yaml'))['adb']['serial'])")
ORIG_STO=""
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

TMPF=$(mktemp)
LEASE_ID=""
cleanup() {
    if [ -n "$LEASE_ID" ]; then
        curl -sS -X DELETE "$BASE/lease/$LEASE_ID" \
            -H "Authorization: Bearer $TOKEN" >/dev/null 2>&1 || true
    fi
    if [ -n "$ORIG_STO" ]; then
        adb_cmd -s "$SERIAL" shell settings put system screen_off_timeout "$ORIG_STO" >/dev/null 2>&1 || true
    fi
    rm -f "$TMPF"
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

# 2. A: device lease (package-less)
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":120}')
CODE=$(echo "$RESP" | tail -1); BODY=$(echo "$RESP" | head -n -1)
[ "$CODE" = "201" ] || { echo "FAIL: lease expected 201, got $CODE: $BODY"; exit 1; }
LEASE_ID=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
echo "  device lease: $LEASE_ID"

# 3. screenrecord 5s
# This device's screenrecord is motion-adaptive: a static screen yields only
# 1-2 frames and a broken/variable ffprobe duration. Keep the screen awake and
# inject continuous motion during the recording so it captures a full 5s.
ORIG_STO=$(adb_cmd -s "$SERIAL" shell settings get system screen_off_timeout 2>/dev/null | tr -d '\r')
adb_cmd -s "$SERIAL" shell settings put system screen_off_timeout 600000 >/dev/null 2>&1
adb_cmd -s "$SERIAL" shell input keyevent 224 >/dev/null 2>&1
_motion() { for _ in $(seq 1 90); do adb_cmd -s "$SERIAL" shell input swipe 540 1500 540 1000 80 >/dev/null 2>&1 || true; sleep 0.05; done; }
_motion & MOTION_PID=$!
SC=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LEASE_ID/dev/screenrecord" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"seconds":5}')
kill "$MOTION_PID" 2>/dev/null || true
wait "$MOTION_PID" 2>/dev/null || true
S_CODE=$(echo "$SC" | tail -1); S_BODY=$(echo "$SC" | head -n -1)
echo "  screenrecord: HTTP $S_CODE"
[ "$S_CODE" = "200" ] || { echo "FAIL: screenrecord expected 200, got $S_CODE: $S_BODY"; exit 1; }
ART=$(echo "$S_BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['artifact'])")
SIZE=$(echo "$S_BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['size'])")
echo "  artifact: $ART size=${SIZE}B"
[ "$SIZE" != "0" ] || { echo "FAIL: artifact size is 0"; exit 1; }

# 4. Download artifact and check duration with ffprobe
curl -sS "$BASE/lease/$LEASE_ID/dev/artifacts/$ART" \
    -H "Authorization: Bearer $TOKEN" -o "$TMPF"
DUR=$(ffprobe -v error -show_entries format=duration -of default=noprint_wrappers=1:nokey=1 "$TMPF")
echo "  ffprobe duration: $DUR s"
python3 -c "
d = float('$DUR')
assert 4.0 <= d <= 6.0, f'duration {d}s not in [4,6]'
print(f'  duration {d}s within 5±1s')
"

echo "PASS: T31 screenrecord mp4 (${SIZE}B) duration ${DUR}s (5±1s)"
