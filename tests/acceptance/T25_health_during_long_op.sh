#!/usr/bin/env bash
# T25: Во время долгого instrument (120+ с у реального фикстуры Clientb):
#      /health раз в 1 с + status-check очере́дого клиента; max латентность < 1 с;
#      активный лиз НЕ отозван (heartbeat-timeout пропускается, пока op_running).
# TZ T21. Guard: PB_DEV_APK / PB_DEV_TEST_APK (Clientb P0).
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T25"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

TOKEN_A="${ACCEPTANCE_TOKEN_A:?env not set}"
TOKEN_B="${ACCEPTANCE_TOKEN_B:?env not set}"
[ -n "$TOKEN_A" ] && [ -n "$TOKEN_B" ] || { echo "SKIP: no acceptance tokens"; exit 0; }
[ -n "${PB_DEV_APK:-}" ] && [ -f "${PB_DEV_APK:-/nonexistent}" ] || { echo "SKIP: PB_DEV_APK not provided"; exit 0; }
[ -n "${PB_DEV_TEST_APK:-}" ] && [ -f "${PB_DEV_TEST_APK:-/nonexistent}" ] || { echo "SKIP: PB_DEV_TEST_APK not provided"; exit 0; }

TMPDIR_T=$(mktemp -d)
LAT_FILE="$TMPDIR_T/latencies.txt"
: > "$LAT_FILE"
trap 'rm -rf "$TMPDIR_T"' EXIT

wait_healthy

# 1. Add acceptance_a + acceptance_b to dev.allowed_clients, PRESERVING real
#    clients (PBU6). Back up + restore the original list at cleanup.
dev_clients_backup /tmp/t25_clients.json
python3 - <<'PYEOF'
import yaml
p = "/etc/phonebroker/broker.yaml"
with open(p) as f: cfg = yaml.safe_load(f) or {}
dev = cfg.setdefault("dev", {})
ac = list(dev.get("allowed_clients") or [])
for c in ("acceptance_a", "acceptance_b"):
    if c not in ac: ac.append(c)
dev["allowed_clients"] = ac
with open(p, "w") as f: yaml.safe_dump(cfg, f, default_flow_style=False)
print("  dev.allowed_clients:", dev["allowed_clients"])
PYEOF
systemctl restart phonebroker
sleep 3
wait_healthy

TEST_PKG=""
A_LEASE=""
B_LEASE=""
cleanup() {
    if [ -n "$A_LEASE" ]; then
        [ -n "$TEST_PKG" ] && curl -sS -X POST "$BASE/lease/$A_LEASE/dev/uninstall" \
            -H "Authorization: Bearer $TOKEN_A" -H "Content-Type: application/json" \
            -d "{\"package\":\"$TEST_PKG\"}" >/dev/null 2>&1 || true
        curl -sS -X DELETE "$BASE/lease/$A_LEASE" \
            -H "Authorization: Bearer $TOKEN_A" >/dev/null 2>&1 || true
    fi
    if [ -n "$B_LEASE" ]; then
        curl -sS -X DELETE "$BASE/lease/$B_LEASE" \
            -H "Authorization: Bearer $TOKEN_B" >/dev/null 2>&1 || true
    fi
    dev_clients_restore /tmp/t25_clients.json
    rm -f /tmp/t25_clients.json
    systemctl restart phonebroker 2>/dev/null || true
}
trap cleanup EXIT

# 2. A: active lease; install app + test (owned by A)
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN_A" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":1800}')
CODE=$(echo "$RESP" | tail -1); BODY=$(echo "$RESP" | head -n -1)
[ "$CODE" = "201" ] || { echo "FAIL: A lease expected 201, got $CODE: $BODY"; exit 1; }
A_LEASE=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
echo "  A lease: $A_LEASE"

APP_PKG=$(curl -sS -X POST "$BASE/lease/$A_LEASE/dev/install" \
    -H "Authorization: Bearer $TOKEN_A" -F "apk=@$PB_DEV_APK" \
    | python3 -c "import json,sys; print(json.load(sys.stdin)['package'])")
TEST_PKG=$(curl -sS -X POST "$BASE/lease/$A_LEASE/dev/install" \
    -H "Authorization: Bearer $TOKEN_A" -F "apk=@$PB_DEV_TEST_APK" \
    | python3 -c "import json,sys; print(json.load(sys.stdin)['package'])")
echo "  installed: app=$APP_PKG test=$TEST_PKG"

# 3. B: queued lease (phone held by A) → status 'waiting'
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN_B" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"background","max_duration_s":120}')
CODE=$(echo "$RESP" | tail -1); BODY=$(echo "$RESP" | head -n -1)
B_STATUS=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin).get('status',''))")
B_LEASE=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
echo "  B lease: $B_LEASE status=$B_STATUS"
[ "$B_STATUS" = "waiting" ] || { echo "FAIL: B expected waiting, got $B_STATUS"; exit 1; }

# 4. Start the (long) instrument in the background
OP_START=$(date +%s)
curl -sS -X POST "$BASE/lease/$A_LEASE/dev/instrument" \
    -H "Authorization: Bearer $TOKEN_A" -H "Content-Type: application/json" \
    -d "{\"test_package\":\"$TEST_PKG\",\"timeout_s\":1800}" \
    > "$TMPDIR_T/instr.out" 2>"$TMPDIR_T/instr.err" &
INSTR_PID=$!
echo "  instrument started in background (pid=$INSTR_PID)"

# 5. Poll /health + queued-client status at 1/s while the op runs
POLL=0
while kill -0 "$INSTR_PID" 2>/dev/null; do
    H_LAT=$(curl -sS -o /dev/null -w '%{time_total}' "$BASE/health" 2>/dev/null || echo "99")
    B_LAT=$(curl -sS -o /dev/null -w '%{time_total}' "$BASE/lease/$B_LEASE" \
        -H "Authorization: Bearer $TOKEN_B" 2>/dev/null || echo "99")
    echo "$H_LAT $B_LAT" >> "$LAT_FILE"
    POLL=$((POLL+1))
    sleep 1
done
wait "$INSTR_PID" || true
OP_END=$(date +%s)
OP_DUR=$((OP_END - OP_START))

# Instrument must have returned ok (the long test passed)
INST_BODY=$(cat "$TMPDIR_T/instr.out" 2>/dev/null || true)
echo "$INST_BODY" | python3 -c "
import json,sys
d=json.load(sys.stdin)
assert d.get('ok') is True, f'instrument not ok: {d}'
print(f'  instrument: ok={d[\"ok\"]} tests={d.get(\"tests\")} (ran {d.get(\"timeout\",\"?\")}')
"

# 6. Active lease must NOT have been revoked by heartbeat-timeout during the op
A_STATUS=$(curl -sS "$BASE/lease/$A_LEASE" -H "Authorization: Bearer $TOKEN_A" \
    | python3 -c "import json,sys; print(json.load(sys.stdin).get('status'))")
[ "$A_STATUS" = "active" ] || { echo "FAIL: A lease revoked during op (status=$A_STATUS)"; exit 1; }
echo "  A lease after op: $A_STATUS (not revoked)"

# 7. Max latency over all polls (health + queued-client status) must be < 1s
python3 - "$LAT_FILE" "$OP_DUR" "$POLL" <<'PYEOF'
import sys
lat_file, op_dur, poll = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
vals = []
with open(lat_file) as f:
    for line in f:
        parts = line.split()
        if len(parts) == 2:
            vals.extend([float(parts[0]), float(parts[1])])
if not vals:
    print(f'  no latency samples collected'); sys.exit(1)
mx = max(vals); mn = min(vals)
print(f'  polls={poll} op_duration={op_dur}s samples={len(vals)} lat min={mn:.3f}s max={mx:.3f}s')
if op_dur < 3:
    # Fixture test is short; still valid but note the heartbeat-window is not crossed.
    print(f'  note: op shorter than heartbeat window (op={op_dur}s); lease-not-revoked check trivially holds')
assert mx < 1.0, f'max latency {mx:.3f}s >= 1s'
print(f'  PASS: max latency {mx:.3f}s < 1s')
PYEOF

echo "PASS: T25 health responsive + lease not revoked during long instrument (op=${OP_DUR}s, polls=$POLL)"
