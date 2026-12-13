#!/usr/bin/env bash
# T28: pull_app_file — валидный путь: sha256 == `run-as <pkg> sha256sum` на устройстве;
#      обход пути (files/../../x, /abs) → 422.
# TZ T24. Guard: PB_DEV_APK (debuggable пакет, владение через install).
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T28"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"
source "$(cd "$(dirname "$0")/../../scripts" && pwd)/adb_cmd.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

TOKEN="${ACCEPTANCE_TOKEN_A:?env not set}"
[ -n "$TOKEN" ] || { echo "SKIP: no acceptance_a token"; exit 0; }
[ -n "${PB_DEV_APK:-}" ] && [ -f "${PB_DEV_APK:-/nonexistent}" ] || { echo "SKIP: PB_DEV_APK not provided"; exit 0; }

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

APP_PKG=""
LEASE_ID=""
cleanup() {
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

# 2. A: active lease; install debug app
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":300}')
CODE=$(echo "$RESP" | tail -1); BODY=$(echo "$RESP" | head -n -1)
[ "$CODE" = "201" ] || { echo "FAIL: lease expected 201, got $CODE: $BODY"; exit 1; }
LEASE_ID=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
APP_PKG=$(curl -sS -X POST "$BASE/lease/$LEASE_ID/dev/install" \
    -H "Authorization: Bearer $TOKEN" -F "apk=@$PB_DEV_APK" \
    | python3 -c "import json,sys; print(json.load(sys.stdin)['package'])")
echo "  installed debug app: $APP_PKG"

# 3. Seed a known file in the app's files/ dir and compute its sha256 independently on the device
PROBE="t28_probe_$$.txt"
CONTENT="phonebroker-t28-probe-content"
# files/ is created lazily on first app run; the app is not launched here, so
# ensure the directory exists before seeding (a fresh install has no files/).
adb_cmd -s "$SERIAL" shell "run-as $APP_PKG mkdir -p files" >/dev/null 2>&1
adb_cmd -s "$SERIAL" shell "run-as $APP_PKG sh -c 'echo $CONTENT > files/$PROBE'" >/dev/null 2>&1
DEV_SHA=$(adb_cmd -s "$SERIAL" shell "run-as $APP_PKG sha256sum files/$PROBE" 2>/dev/null | awk '{print $1}')
[ -n "$DEV_SHA" ] || { echo "FAIL: could not compute device sha256 of seeded file"; exit 1; }
echo "  seeded files/$PROBE device sha256=$DEV_SHA"

# 4. pull_app_file valid path → 200; broker sha256 == device sha256; size consistent
PL=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LEASE_ID/dev/pull_app_file" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d "{\"package\":\"$APP_PKG\",\"path\":\"files/$PROBE\"}")
P_CODE=$(echo "$PL" | tail -1); P_BODY=$(echo "$PL" | head -n -1)
echo "  pull_app_file: HTTP $P_CODE"
[ "$P_CODE" = "200" ] || { echo "FAIL: pull_app_file expected 200, got $P_CODE: $P_BODY"; exit 1; }
echo "$P_BODY" | python3 -c "
import json,sys
d=json.load(sys.stdin)
dev_sha = '$DEV_SHA'.strip()
assert d.get('sha256') == dev_sha, f'broker sha256 {d.get(\"sha256\")} != device {dev_sha}'
assert d.get('size', 0) > 0, f'bad size: {d.get(\"size\")}'
print(f'  sha256 match: {d[\"sha256\"]} size={d[\"size\"]}B')
"

# 5. Path traversal (files/../../x matches regex but contains ..) → 422
PT=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LEASE_ID/dev/pull_app_file" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d "{\"package\":\"$APP_PKG\",\"path\":\"files/../../x\"}")
PT_CODE=$(echo "$PT" | tail -1)
echo "  pull_app_file files/../../x: HTTP $PT_CODE"
[ "$PT_CODE" = "422" ] || { echo "FAIL: traversal path expected 422, got $PT_CODE"; exit 1; }

# 6. Absolute path → 422
PA=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LEASE_ID/dev/pull_app_file" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d "{\"package\":\"$APP_PKG\",\"path\":\"/abs/path\"}")
PA_CODE=$(echo "$PA" | tail -1)
echo "  pull_app_file /abs/path: HTTP $PA_CODE"
[ "$PA_CODE" = "422" ] || { echo "FAIL: absolute path expected 422, got $PA_CODE"; exit 1; }

echo "PASS: T28 pull_app_file sha256 match + path-traversal/absolute → 422"
