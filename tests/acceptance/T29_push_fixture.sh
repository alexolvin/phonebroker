#!/usr/bin/env bash
# T29: push_fixture (audio + image) → sha256_host == sha256_device, файл виден в content query;
#      clear_fixtures → outside_files_before == outside_files_after (scoping), файл не виден.
# TZ T25. Пакет не нужен (package-less dev-лиз).
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T29"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"
source "$(cd "$(dirname "$0")/../../scripts" && pwd)/adb_cmd.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

TOKEN="${ACCEPTANCE_TOKEN_A:?env not set}"
[ -n "$TOKEN" ] || { echo "SKIP: no acceptance_a token"; exit 0; }

SERIAL=$(python3 -c "import yaml; print(yaml.safe_load(open('/etc/phonebroker/broker.yaml'))['adb']['serial'])")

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

# 2. Generate small host fixtures: a 1x1 PNG and a tiny WAV
TMPF=$(mktemp -d)
python3 - "$TMPF" <<'PYEOF'
import sys, struct, wave, base64
d = sys.argv[1]
# 1x1 transparent PNG
png = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+M9QDwADhgGAWjR9"
    "awAAAABJRU5ErkJggg==")
open(f"{d}/t29_img.png", "wb").write(png)
# Tiny valid WAV (8 kHz, 8-bit mono, ~0.1 s of silence)
with wave.open(f"{d}/t29_aud.wav", "wb") as w:
    w.setnchannels(1); w.setsampwidth(1); w.setframerate(8000)
    w.writeframes(b"\x80" * 800)
print("  fixtures written:", d)
PYEOF

LEASE_ID=""
IMG_NAME="t29_img.png"
AUD_NAME="t29_aud.wav"
cleanup() {
    if [ -n "$LEASE_ID" ]; then
        curl -sS -X POST "$BASE/lease/$LEASE_ID/dev/clear_fixtures" \
            -H "Authorization: Bearer $TOKEN" >/dev/null 2>&1 || true
        curl -sS -X DELETE "$BASE/lease/$LEASE_ID" \
            -H "Authorization: Bearer $TOKEN" >/dev/null 2>&1 || true
    fi
    rm -rf "$TMPF"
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

# 3. A: device lease (package-less)
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":300}')
CODE=$(echo "$RESP" | tail -1); BODY=$(echo "$RESP" | head -n -1)
[ "$CODE" = "201" ] || { echo "FAIL: lease expected 201, got $CODE: $BODY"; exit 1; }
LEASE_ID=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
echo "  device lease: $LEASE_ID"

# Helper: assert a fixture was pushed with matching sha256
push_and_check() {
    local kind="$1" file="$2" name="$3"
    local resp rcode rbody
    resp=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LEASE_ID/dev/push_fixture" \
        -H "Authorization: Bearer $TOKEN" \
        -F "file=@$file" -F "kind=$kind" -F "name=$name")
    rcode=$(echo "$resp" | tail -1); rbody=$(echo "$resp" | head -n -1)
    echo "  push_fixture $kind/$name: HTTP $rcode"
    [ "$rcode" = "200" ] || { echo "FAIL: push_fixture $name expected 200, got $rcode: $rbody"; return 1; }
    echo "$rbody" | python3 -c "
import json,sys
d=json.load(sys.stdin)
assert d.get('sha256_host') == d.get('sha256_device') and d.get('sha256_host'), \
    f'sha256 mismatch: host={d.get(\"sha256_host\")} device={d.get(\"sha256_device\")}'
print(f'  sha256 host==device: {d[\"sha256_host\"][:16]}…')
"
}

push_and_check image "$TMPF/$IMG_NAME" "$IMG_NAME"
push_and_check audio "$TMPF/$AUD_NAME" "$AUD_NAME"

# 4. Independent content query: the pushed names must be visible in MediaStore (retry: scan is async)
ms_visible() {  # $1 = uri_type, $2 = name
    local uri_type="$1" name="$2" out
    # Note: `content query --where "_display_name='...'"` is unreliable via
    # `adb shell` (the shell mangles the WHERE clause). Use a full-list query
    # + grep, which is quoting-robust and finds the row by _display_name.
    for _ in 1 2 3 4 5 6; do
        out=$(adb_cmd -s "$SERIAL" shell content query \
            --uri "content://media/external/$uri_type/media" \
            --projection _display_name 2>/dev/null || true)
        if echo "$out" | grep -qF "$name"; then return 0; fi
        sleep 2
    done
    return 1
}

ms_visible images "$IMG_NAME" || { echo "FAIL: $IMG_NAME not visible in MediaStore content query after push"; exit 1; }
echo "  independent: $IMG_NAME visible in MediaStore"

# 5. clear_fixtures → scoping proof (outside unchanged) + names no longer in MediaStore
CL=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LEASE_ID/dev/clear_fixtures" \
    -H "Authorization: Bearer $TOKEN")
C_CODE=$(echo "$CL" | tail -1); C_BODY=$(echo "$CL" | head -n -1)
echo "  clear_fixtures: HTTP $C_CODE"
[ "$C_CODE" = "200" ] || { echo "FAIL: clear_fixtures expected 200, got $C_CODE: $C_BODY"; exit 1; }
echo "$C_BODY" | python3 -c "
import json,sys
d=json.load(sys.stdin)
assert d['outside_files_before'] == d['outside_files_after'], \
    f'outside files changed: {d[\"outside_files_before\"]} != {d[\"outside_files_after\"]}'
assert d['mediastore_remaining'] == 0, f'mediastore remaining: {d[\"mediastore_remaining\"]}'
print(f'  deleted={d[\"deleted\"]} outside {d[\"outside_files_before\"]}->{d[\"outside_files_after\"]} (unchanged)')
"

# 6. Independent content query: names gone (allow brief async lag)
ms_gone() {  # $1 = uri_type, $2 = name
    local uri_type="$1" name="$2" out
    # Full-list query + grep (same quoting-robust approach as ms_visible).
    for _ in 1 2 3 4 5; do
        out=$(adb_cmd -s "$SERIAL" shell content query \
            --uri "content://media/external/$uri_type/media" \
            --projection _display_name 2>/dev/null || true)
        if ! echo "$out" | grep -qF "$name"; then return 0; fi
        sleep 2
    done
    return 1
}
ms_gone images "$IMG_NAME" || { echo "FAIL: $IMG_NAME still visible in MediaStore after clear"; exit 1; }
echo "  independent: $IMG_NAME gone from MediaStore"

echo "PASS: T29 push_fixture sha256 match + MediaStore visible; clear_fixtures scoped + clean"
