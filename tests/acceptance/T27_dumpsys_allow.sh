#!/usr/bin/env bash
# T27: dumpsys — разрешённый сервис (power) → непустой ответ;
#      неразрешённый (surfaceflinger) → 422.
# TZ T23. Пакет не нужен (power — package-less).
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T27"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

TOKEN="${ACCEPTANCE_TOKEN_A:?env not set}"
[ -n "$TOKEN" ] || { echo "SKIP: no acceptance_a token"; exit 0; }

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

LEASE_ID=""
cleanup() {
    if [ -n "$LEASE_ID" ]; then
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

# 2. A: device lease (package-less)
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":120}')
CODE=$(echo "$RESP" | tail -1); BODY=$(echo "$RESP" | head -n -1)
[ "$CODE" = "201" ] || { echo "FAIL: lease expected 201, got $CODE: $BODY"; exit 1; }
LEASE_ID=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
echo "  device lease: $LEASE_ID"

# 3. Allowed service (power) → 200, non-empty raw
DS=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LEASE_ID/dev/dumpsys" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"service":"power"}')
D_CODE=$(echo "$DS" | tail -1); D_BODY=$(echo "$DS" | head -n -1)
echo "  dumpsys power: HTTP $D_CODE"
[ "$D_CODE" = "200" ] || { echo "FAIL: dumpsys power expected 200, got $D_CODE: $D_BODY"; exit 1; }
echo "$D_BODY" | python3 -c "
import json,sys
d=json.load(sys.stdin)
assert d.get('service')=='power', f'bad service: {d}'
raw = d.get('raw') or ''
assert len(raw) > 0, 'empty raw for dumpsys power'
print(f'  dumpsys power: {len(raw)} chars (non-empty)')
"

# 4. Disallowed service (surfaceflinger) → 422
DS2=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LEASE_ID/dev/dumpsys" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"service":"surfaceflinger"}')
S_CODE=$(echo "$DS2" | tail -1); S_BODY=$(echo "$DS2" | head -n -1)
echo "  dumpsys surfaceflinger: HTTP $S_CODE"
[ "$S_CODE" = "422" ] || { echo "FAIL: dumpsys surfaceflinger expected 422, got $S_CODE: $S_BODY"; exit 1; }

echo "PASS: T27 dumpsys allowed (power non-empty) / disallowed (422)"
