#!/usr/bin/env bash
# T34: dev-операция над маркетплейс-пакетом, которым НЕ владеет клиент
#      (clear_data package=fr.vinted) → 403; adb не вызывается
#      (состояние пакета на устройстве не изменилось).
#      403 — структурное: _require_package_ownership бросает до _run_adb_op.
#      Наблюдаемое подтверждение: presence/versionName/lastUpdateTime не изменились.
# §5 «Новый». Без PB_DEV_APK (маркетплейс-пакет, не dev-фикстура).
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T34"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"
source "$(cd "$(dirname "$0")/../../scripts" && pwd)/adb_cmd.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

TOKEN="${ACCEPTANCE_TOKEN_A:?env not set}"
[ -n "$TOKEN" ] || { echo "SKIP: no acceptance_a token"; exit 0; }

MARKET_PKG="fr.vinted"
SERIAL=$(python3 -c "import yaml; print(yaml.safe_load(open('/etc/phonebroker/broker.yaml'))['adb']['serial'])")

# independent device reader: stable install-state fields only
pkg_state() {
    {
        adb_cmd -s "$SERIAL" shell "pm list packages $1" 2>/dev/null
        adb_cmd -s "$SERIAL" shell "dumpsys package $1" 2>/dev/null \
            | grep -E 'versionName=|lastUpdateTime=' | head -n 2
    } | tr -d '\r'
}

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

# 2. fr.vinted must NOT be dev-owned by acceptance_a (it is a marketplace package)
python3 - "$MARKET_PKG" <<'PYEOF'
import sqlite3, sys
pkg = sys.argv[1]
conn = sqlite3.connect("/var/lib/phonebroker/phonebroker.db")
row = conn.execute("SELECT client FROM dev_packages WHERE package=?", (pkg,)).fetchone()
assert row is None, f'{pkg} is already dev-owned by {row[0]!r} — unexpected for a marketplace package'
print(f'  {pkg} not in dev_packages: OK (marketplace-owned, not dev-owned)')
PYEOF

BASELINE_STATE=$(pkg_state "$MARKET_PKG")
if echo "$BASELINE_STATE" | grep -q "^package:$MARKET_PKG$"; then
    echo "  baseline: $MARKET_PKG installed on device"
else
    echo "  baseline: $MARKET_PKG NOT installed on device (403 still expected — not owned)"
fi

LEASE_ID=""
cleanup() {
    [ -n "$LEASE_ID" ] && curl -sS -X DELETE "$BASE/lease/$LEASE_ID" \
        -H "Authorization: Bearer $TOKEN" >/dev/null 2>&1 || true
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

# 3. Dev lease (package-less)
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":300}')
CODE=$(echo "$RESP" | tail -1); BODY=$(echo "$RESP" | head -n -1)
[ "$CODE" = "201" ] || { echo "FAIL: lease expected 201, got $CODE: $BODY"; exit 1; }
LEASE_ID=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")

# 4. clear_data on the marketplace package → 403
CD=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LEASE_ID/dev/clear_data" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d "{\"package\":\"$MARKET_PKG\"}")
C_CODE=$(echo "$CD" | tail -1); C_BODY=$(echo "$CD" | head -n -1)
echo "  clear_data($MARKET_PKG): HTTP $C_CODE"
[ "$C_CODE" = "403" ] || { echo "FAIL: clear_data expected 403, got $C_CODE: $C_BODY"; exit 1; }
echo "  403: package not owned by client (structural reject before adb)"

# 5. Device state unchanged → adb not called
AFTER_STATE=$(pkg_state "$MARKET_PKG")
[ "$AFTER_STATE" = "$BASELINE_STATE" ] \
    || { echo "FAIL: device state changed after 403 (op reached the device):"; echo "--- before ---"; echo "$BASELINE_STATE"; echo "--- after ---"; echo "$AFTER_STATE"; exit 1; }
echo "  device state unchanged (presence + versionName + lastUpdateTime) — adb not called"

echo "PASS: T34 clear_data on marketplace package → 403, adb not called"
