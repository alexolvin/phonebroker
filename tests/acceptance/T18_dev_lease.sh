#!/usr/bin/env bash
# T18: dev-lease without installed package → 201.
# Verifies that a dev client can acquire a lease on the "device"
# pseudo-platform even when no package is installed (install is the goal).
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T18"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"

ETC_BROKER="/etc/phonebroker/broker.yaml"
DEV_PLATFORM="device"
TOKEN="${ACCEPTANCE_TOKEN_A:?}"

LEASE_ID=""
cleanup() {
    # Complete the lease. T18 acquires a device lease and runs NO op, so without
    # an explicit end it stays active until heartbeat timeout (~60s) and jams the
    # single phone, causing every later test's lease to queue -> 404 "Lease not
    # found" on its dev op.
    if [ -n "$LEASE_ID" ]; then
        curl -sS -X DELETE "$BASE/lease/$LEASE_ID" \
            -H "Authorization: Bearer $TOKEN" >/dev/null 2>&1 || true
    fi
    # Remove acceptance_a from dev.allowed_clients
    python3 -c "
import yaml
with open('$ETC_BROKER') as f:
    cfg = yaml.safe_load(f)
clients = cfg.get('dev', {}).get('allowed_clients', [])
if 'acceptance_a' in clients:
    clients.remove('acceptance_a')
    cfg.setdefault('dev', {})['allowed_clients'] = clients
with open('$ETC_BROKER', 'w') as f:
    yaml.dump(cfg, f, default_flow_style=False, sort_keys=False)
" 2>/dev/null || true
    systemctl restart phonebroker 2>/dev/null || true
}
trap cleanup EXIT

wait_healthy

# Add acceptance_a to dev.allowed_clients
python3 -c "
import yaml
with open('$ETC_BROKER') as f:
    cfg = yaml.safe_load(f)
dev = cfg.setdefault('dev', {})
clients = dev.setdefault('allowed_clients', [])
if 'acceptance_a' not in clients:
    clients.append('acceptance_a')
with open('$ETC_BROKER', 'w') as f:
    yaml.dump(cfg, f, default_flow_style=False, sort_keys=False)
"
echo "[T18] Added acceptance_a to dev.allowed_clients"
systemctl restart phonebroker
sleep 3
wait_healthy

# Request a lease on the device pseudo-platform — expect 201
RESP=$(curl_check -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -d "{\"platform\":\"$DEV_PLATFORM\",\"operation\":\"install\",\"priority\":\"interactive\",\"max_duration_s\":3600}")
LEASE_ID=$(echo "$RESP" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")

echo "CONTROL: lease_id=$LEASE_ID"
echo "CONTROL: operation_label=install platform=$DEV_PLATFORM (lease created, no op executed)"

echo "PASS: T18 dev-lease without package → 201"
