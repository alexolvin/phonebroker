#!/usr/bin/env bash
# T19: dev-операция на не-dev (маркетплейс) платформе → 403.
# Лиз маркетплейс-платформы не даёт dev-операций.
# TZ T15.
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T19"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

TOKEN="${ACCEPTANCE_TOKEN_A:?env not set}"
[ -n "$TOKEN" ] || { echo "SKIP: no acceptance_a token"; exit 0; }

TMPDIR_T=$(mktemp -d)
trap 'rm -rf "$TMPDIR_T"' EXIT

wait_healthy

# 1. Add acceptance_a to dev.allowed_clients (restart)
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

# 2. Create a marketplace lease (platform=vinted)
LEASE_RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"platform":"vinted","operation":"test","priority":"interactive","max_duration_s":120}')
CODE=$(echo "$LEASE_RESP" | tail -1)
BODY=$(echo "$LEASE_RESP" | head -n -1)
[ "$CODE" = "201" ] || { echo "FAIL: expected 201, got $CODE: $BODY"; exit 1; }
LEASE_ID=$(echo "$BODY" | python3 -c "import sys,json; print(json.load(sys.stdin)['id'])")
echo "  marketplace lease: $LEASE_ID"

# 3. dev/device_info on a marketplace lease → 403 (non-dev platform)
DIAG=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LEASE_ID/dev/device_info" \
    -H "Authorization: Bearer $TOKEN")
D_CODE=$(echo "$DIAG" | tail -1)
D_BODY=$(echo "$DIAG" | head -n -1)
echo "  dev/device_info: HTTP $D_CODE: $(mask_auth "$D_BODY")"
[ "$D_CODE" = "403" ] || { echo "FAIL: expected 403, got $D_CODE: $D_BODY"; exit 1; }

echo "PASS: T19 dev-op on non-dev platform → 403"
