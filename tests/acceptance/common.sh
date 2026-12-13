#!/usr/bin/env bash
# Common helpers for acceptance tests. Source this from each test script.
# Requires: set -euo pipefail, TEST_NAME set before use.

BASE="${BASE:-http://127.0.0.1:$(python3 -c "import yaml; print(yaml.safe_load(open('/etc/phonebroker/broker.yaml'))['port'])" 2>/dev/null || python3 -c "import yaml; print(yaml.safe_load(open('config/broker.yaml'))['port'])")}"

# wait_healthy: wait up to 30 s for /health 200 and phone=device.
# Usage: wait_healthy
wait_healthy() {
    local last=""
    for _ in $(seq 1 30); do
        last=$(curl -sS --max-time 2 "$BASE/health" 2>/dev/null) || true
        if [ -n "$last" ] && echo "$last" | python3 -c "
import json, sys
h = json.load(sys.stdin)
assert h.get('broker') == 'ok'
assert h.get('phone') == 'device'
" 2>/dev/null; then
            return 0
        fi
        sleep 1
    done
    echo "FAIL [$TEST_NAME]: broker not healthy after 30 s (last: ${last:-empty})" >&2
    return 1
}

# sysctl: systemctl wrapper with timestamp.
# Usage: sysctl restart phonebroker
# Prints: [T13 22:32:09] systemctl restart phonebroker
sysctl() {
    local ts
    ts=$(date +%H:%M:%S)
    echo "[$TEST_NAME $ts] systemctl $*"
    systemctl "$@"
}

# mask_auth: replace "Bearer <token>" with "Bearer ***" so tokens never leak
# into test output or logs.
# Usage: mask_auth "some -H Authorization: Bearer SECRET cmd"
mask_auth() {
    printf '%s' "$*" | sed -E 's/(Bearer[[:space:]]+)[^[:space:]"]+/\1***/g'
}

# dev_clients_backup <file>: save the current dev.allowed_clients list (JSON)
# so a test can restore it verbatim at cleanup (PBU6: never lose real clients
# such as 'client_b' while a test manages only the acceptance_* temp clients).
dev_clients_backup() {
    python3 - "$1" <<'PY'
import sys, yaml, json
p = "/etc/phonebroker/broker.yaml"
cfg = yaml.safe_load(open(p))
orig = list((cfg.get("dev") or {}).get("allowed_clients") or [])
json.dump(orig, open(sys.argv[1], "w"))
PY
}

# dev_clients_restore <file>: restore dev.allowed_clients from a backup file.
dev_clients_restore() {
    python3 - "$1" <<'PY' 2>/dev/null || true
import sys, yaml, json
p = "/etc/phonebroker/broker.yaml"
orig = json.load(open(sys.argv[1]))
cfg = yaml.safe_load(open(p))
cfg.setdefault("dev", {})["allowed_clients"] = orig
yaml.safe_dump(cfg, open(p, "w"), default_flow_style=False)
PY
}

# curl_check: curl -sS with response-code check; prints body on success.
# Usage: body=$(curl_check -X POST "$BASE/lease" -H "Authorization: Bearer $TOKEN")
# On curl error or HTTP >= 400: prints reason (token masked) and returns 1.
curl_check() {
    local resp http_code body
    resp=$(curl -sS -w $'\n%{http_code}' "$@" 2>&1) || {
        echo "FAIL [$TEST_NAME]: curl error: $(mask_auth "$resp")" >&2
        return 1
    }
    http_code=$(printf '%s' "$resp" | tail -1)
    body=$(printf '%s' "$resp" | sed '$d')
    if [ "$http_code" -ge 400 ] 2>/dev/null; then
        echo "FAIL [$TEST_NAME]: HTTP $http_code from $(mask_auth "$@"): $body" >&2
        return 1
    fi
    printf '%s' "$body"
}
