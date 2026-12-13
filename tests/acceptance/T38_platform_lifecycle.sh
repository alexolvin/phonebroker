#!/usr/bin/env bash
# T38 (PB-NL4 R4): make platform lifecycle.
#   1. make platform ID=acceptance_tmp PACKAGE=<installed> -> exit 0, /health lists it
#   2. make platform-remove ID=acceptance_tmp -> exit 0, /health no longer lists it
# Uses an installed system package (com.android.settings) — a real client's
# marketplace package is not touched. Self-cleaning: removes acceptance_tmp if
# a partial failure leaks it, so the live config is never left with a stray.
set -euo pipefail
source "$(dirname "$0")/common.sh"   # for $BASE

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BROKER_YAML="/etc/phonebroker/broker.yaml"
EV="$REPO_ROOT/evidence/PB-NL4"
PKG="com.android.settings"
mkdir -p "$EV"

cleanup() {
    # Remove acceptance_tmp if a partial failure leaked it.
    if python3 - "$BROKER_YAML" -c "
import sys, yaml
sys.exit(0 if 'acceptance_tmp' in (yaml.safe_load(open(sys.argv[1])).get('platforms') or {}) else 1)
" 2>/dev/null; then
        make -C "$REPO_ROOT" platform-remove ID=acceptance_tmp >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

echo "[T38] make platform ID=acceptance_tmp PACKAGE=$PKG"
make -C "$REPO_ROOT" platform ID=acceptance_tmp PACKAGE="$PKG"

curl -sS "$BASE/health" | python3 -c "
import json, sys
h = json.load(sys.stdin)
plats = [p['platform'] for p in h.get('platforms', [])]
assert 'acceptance_tmp' in plats, f'acceptance_tmp not in /health platforms: {plats}'
print('[T38] /health lists acceptance_tmp')
"

echo "[T38] make platform-remove ID=acceptance_tmp"
make -C "$REPO_ROOT" platform-remove ID=acceptance_tmp

curl -sS "$BASE/health" | python3 -c "
import json, sys
h = json.load(sys.stdin)
plats = [p['platform'] for p in h.get('platforms', [])]
assert 'acceptance_tmp' not in plats, f'acceptance_tmp still in /health platforms: {plats}'
print('[T38] /health no longer lists acceptance_tmp')
"

{
    echo "T38 raw evidence — make platform lifecycle (PB-NL4 R4)"
    echo "make platform / make platform-remove stdout+stderr: see the acceptance log."
    echo "final /health platforms:"
    curl -sS "$BASE/health" | python3 -c "import json,sys; print(' ', [p['platform'] for p in json.load(sys.stdin).get('platforms',[])])"
} > "$EV/t38_platform_lifecycle.txt"

echo "[T38] PASS"
