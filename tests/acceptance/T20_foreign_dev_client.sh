#!/usr/bin/env bash
# T20: клиент не из dev.allowed_clients → POST /lease platform=device → 403.
# TZ T16.
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T20"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

TOKEN_B="${ACCEPTANCE_TOKEN_B:?env not set}"
[ -n "$TOKEN_B" ] || { echo "SKIP: no acceptance_b token"; exit 0; }

wait_healthy

# 1. Manage dev.allowed_clients: ensure acceptance_a is allowed and acceptance_b
#    is NOT (foreign), while PRESERVING real clients (PBU6). Back up the original
#    list and restore it verbatim at cleanup so real clients are never lost.
dev_clients_backup /tmp/t20_clients.json
python3 - <<'PYEOF'
import yaml
p = "/etc/phonebroker/broker.yaml"
with open(p) as f: cfg = yaml.safe_load(f) or {}
dev = cfg.setdefault("dev", {})
ac = [c for c in (dev.get("allowed_clients") or []) if c != "acceptance_b"]
if "acceptance_a" not in ac: ac.append("acceptance_a")
dev["allowed_clients"] = ac
with open(p, "w") as f: yaml.safe_dump(cfg, f, default_flow_style=False)
print("  dev.allowed_clients:", dev["allowed_clients"])
PYEOF
systemctl restart phonebroker
sleep 3
wait_healthy

cleanup() {
    dev_clients_restore /tmp/t20_clients.json
    systemctl restart phonebroker 2>/dev/null || true
    rm -f /tmp/t20_clients.json
}
trap cleanup EXIT

# 2. Foreign client (acceptance_b) POST /lease platform=device → 403
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN_B" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":120}')
CODE=$(echo "$RESP" | tail -1)
BODY=$(echo "$RESP" | head -n -1)
echo "  foreign dev lease: HTTP $CODE: $(mask_auth "$BODY")"
[ "$CODE" = "403" ] || { echo "FAIL: expected 403, got $CODE: $BODY"; exit 1; }

echo "PASS: T20 foreign dev client → 403"
