#!/usr/bin/env bash
# T26: logcat — каждая строка имеет uid пакета; строк других uid — 0.
# TZ T22. Guard: PB_DEV_APK (нужен брокер-владельческий пакет).
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T26"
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

# 2. A: active lease; install app
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":300}')
CODE=$(echo "$RESP" | tail -1); BODY=$(echo "$RESP" | head -n -1)
[ "$CODE" = "201" ] || { echo "FAIL: lease expected 201, got $CODE: $BODY"; exit 1; }
LEASE_ID=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
APP_PKG=$(curl -sS -X POST "$BASE/lease/$LEASE_ID/dev/install" \
    -H "Authorization: Bearer $TOKEN" -F "apk=@$PB_DEV_APK" \
    | python3 -c "import json,sys; print(json.load(sys.stdin)['package'])")
echo "  installed app: $APP_PKG"

# 3. Launch the app so it emits log lines; wait
curl -sS -X POST "$BASE/lease/$LEASE_ID/ops/launch" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d "{\"package\":\"$APP_PKG\"}" >/dev/null
sleep 2

# 4. Fetch logcat; retry a few times if empty
RAW=""
for _ in 1 2 3; do
    LC=$(curl -sS -X POST "$BASE/lease/$LEASE_ID/dev/logcat" \
        -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
        -d "{\"package\":\"$APP_PKG\"}")
    RAW=$(echo "$LC" | python3 -c "import json,sys; print(json.load(sys.stdin).get('raw',''))")
    [ -n "$RAW" ] && break
    adb_cmd -s "$SERIAL" shell am force-stop "$APP_PKG" 2>/dev/null || true
    curl -sS -X POST "$BASE/lease/$LEASE_ID/ops/launch" \
        -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
        -d "{\"package\":\"$APP_PKG\"}" >/dev/null 2>&1 || true
    sleep 2
done
[ -n "$RAW" ] || { echo "FAIL: logcat raw empty after retries"; exit 1; }

# 5. Independently compute the package uid + verify scoping
echo "$RAW" | python3 -c "
import sys
raw = sys.stdin.read()
open('/tmp/_t26_raw.txt','w').write(raw)
lines = [l for l in raw.splitlines() if l.strip()]
print(f'  logcat lines: {len(lines)}')
"
PKG_UID=$(adb_cmd -s "$SERIAL" shell dumpsys package "$APP_PKG" 2>/dev/null \
    | python3 -c "
import sys, re
out = sys.stdin.read()
for pat in (r'appId=(\d+)', r'userId=(\d+)'):
    m = re.search(pat, out)
    if m:
        print(m.group(1)); break
")
[ -n "$PKG_UID" ] || { echo "FAIL: could not compute package uid"; exit 1; }

# Broker-reported uid must equal the independent uid
BROKER_UID=$(curl -sS -X POST "$BASE/lease/$LEASE_ID/dev/logcat" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d "{\"package\":\"$APP_PKG\"}" | python3 -c "import json,sys; print(json.load(sys.stdin)['uid'])")
[ "$BROKER_UID" = "$PKG_UID" ] || { echo "FAIL: broker uid $BROKER_UID != independent $PKG_UID"; exit 1; }
echo "  uid match: broker=$BROKER_UID independent=$PKG_UID"

# Every PID present in the raw log must belong to the package uid (0 foreign-uid lines)
adb_cmd -s "$SERIAL" shell ps -A -o PID=,UID= > /tmp/_t26_ps.txt 2>/dev/null || true
python3 - /tmp/_t26_raw.txt "$PKG_UID" /tmp/_t26_ps.txt <<'PYEOF'
import re, sys
raw = open(sys.argv[1]).read()
pkg_uid = int(sys.argv[2])
# Map live PIDs -> UID
pid_uid = {}
for line in open(sys.argv[3]):
    parts = line.split()
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
        pid_uid[int(parts[0])] = int(parts[1])
# threadtime format: MM-DD HH:MM:SS.mmm PID TID LEVEL TAG: msg
raw_pids = set()
for line in raw.splitlines():
    f = line.split()
    # threadtime: MM-DD HH:MM:SS.mmm PID TID LEVEL TAG: msg  -> PID is f[2]
    if len(f) >= 4 and f[2].isdigit():
        raw_pids.add(int(f[2]))
verified = 0
foreign = []
for pid in raw_pids:
    if pid in pid_uid:
        verified += 1
        if pid_uid[pid] != pkg_uid:
            foreign.append((pid, pid_uid[pid]))
print(f'  distinct PIDs in log: {len(raw_pids)}, verified against ps: {verified}')
assert not foreign, f'foreign-uid PIDs present: {foreign}'
assert verified > 0, 'no live PID verified (all PIDs gone); scoping not proven'
print(f'  PASS: 0 foreign-uid lines (all verified PIDs == uid {pkg_uid})')
PYEOF

echo "PASS: T26 logcat uid scoping (broker uid == independent; 0 foreign-uid lines)"
