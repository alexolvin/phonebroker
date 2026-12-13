#!/usr/bin/env bash
# T24: instrument SmokeTest → ok=true, tests=1, raw содержит «OK (1 test)».
# TZ T20. Guard: PB_DEV_APK / PB_DEV_TEST_APK (Clientb P0).
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T24"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

TOKEN="${ACCEPTANCE_TOKEN_A:?env not set}"
[ -n "$TOKEN" ] || { echo "SKIP: no acceptance_a token"; exit 0; }
[ -n "${PB_DEV_APK:-}" ] && [ -f "${PB_DEV_APK:-/nonexistent}" ] || { echo "SKIP: PB_DEV_APK not provided"; exit 0; }
[ -n "${PB_DEV_TEST_APK:-}" ] && [ -f "${PB_DEV_TEST_APK:-/nonexistent}" ] || { echo "SKIP: PB_DEV_TEST_APK not provided"; exit 0; }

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
TEST_PKG=""
LEASE_ID=""
cleanup() {
    if [ -n "$LEASE_ID" ]; then
        for p in "$TEST_PKG" "$APP_PKG"; do
            if [ -n "$p" ]; then
                curl -sS -X POST "$BASE/lease/$LEASE_ID/dev/uninstall" \
                    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
                    -d "{\"package\":\"$p\"}" >/dev/null 2>&1 || true
            fi
        done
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

# 2. A: active lease
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":120}')
CODE=$(echo "$RESP" | tail -1); BODY=$(echo "$RESP" | head -n -1)
[ "$CODE" = "201" ] || { echo "FAIL: lease expected 201, got $CODE: $BODY"; exit 1; }
LEASE_ID=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
echo "  device lease: $LEASE_ID"

# 3. Install app + test
APP=$(curl -sS -X POST "$BASE/lease/$LEASE_ID/dev/install" \
    -H "Authorization: Bearer $TOKEN" -F "apk=@$PB_DEV_APK")
APP_PKG=$(echo "$APP" | python3 -c "import json,sys; print(json.load(sys.stdin)['package'])")
TEST=$(curl -sS -X POST "$BASE/lease/$LEASE_ID/dev/install" \
    -H "Authorization: Bearer $TOKEN" -F "apk=@$PB_DEV_TEST_APK")
TEST_PKG=$(echo "$TEST" | python3 -c "import json,sys; print(json.load(sys.stdin)['package'])")
echo "  installed: app=$APP_PKG test=$TEST_PKG"

# 4. instrument the test package (whole runner → the single SmokeTest)
INST=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LEASE_ID/dev/instrument" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d "{\"test_package\":\"$TEST_PKG\"}")
I_CODE=$(echo "$INST" | tail -1); I_BODY=$(echo "$INST" | head -n -1)
echo "  instrument: HTTP $I_CODE"
[ "$I_CODE" = "200" ] || { echo "FAIL: instrument expected 200, got $I_CODE: $I_BODY"; exit 1; }
echo "$I_BODY" | python3 -c "
import json,sys
d=json.load(sys.stdin)
assert d.get('ok') is True, f'ok != true: {d}'
assert d.get('tests') == 1, f'tests != 1: {d}'
assert 'OK (1 test)' in (d.get('raw') or ''), f'raw missing OK (1 test): {d.get(\"raw\")!r}'
print(f'  ok={d[\"ok\"]} tests={d[\"tests\"]} failures={d.get(\"failures\")}')
"

echo "PASS: T24 instrument SmokeTest → ok=true, tests=1"
