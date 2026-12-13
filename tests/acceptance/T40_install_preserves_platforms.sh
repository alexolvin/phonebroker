#!/usr/bin/env bash
# T40 (PB-NL5): `make install` must not drop platforms that were registered
# locally (config/broker.local.yaml, the single source of truth). This is the
# owner's point 3 and the direct regression test for the 2026-12-03 aukro_cz
# incident (a real client client_a got 422 because `make install` dropped the
# owner-registered platform).
#
# Lifecycle under test:
#   1. `make platform ID=acceptance_tmp PACKAGE=…` → exit 0, /health lists it.
#   2. `make install` (full, inside acceptance the tree is clean so it is safe)
#      → exit 0.
#   3. /health STILL lists acceptance_tmp, and every baseline platform survives.
#   4. `make platform-remove ID=acceptance_tmp` → exit 0, /health no longer lists
#      it; the non-acceptance baseline is untouched.
set -euo pipefail
source "$(dirname "$0")/common.sh"   # for $BASE, $BROKER_YAML

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BROKER_YAML="/etc/phonebroker/broker.yaml"
ETC_BROKER="$BROKER_YAML"
EV="$REPO_ROOT/evidence/PB-NL5"
mkdir -p "$EV"

PLATFORM_ID="acceptance_tmp"
HEALTH_JSON="$(mktemp)"

cleanup() {
    # If a partial failure left the temporary platform behind, remove it so the
    # acceptance run starts/ends on the baseline config.
    python3 - "$ETC_BROKER" "$PLATFORM_ID" <<'PY' 2>/dev/null || true
import sys, yaml
p, pid = sys.argv[1], sys.argv[2]
cfg = yaml.safe_load(open(p))
if pid in ((cfg or {}).get("platforms") or {}):
    cfg["platforms"].pop(pid, None)
    yaml.safe_dump(cfg, open(p, "w"), default_flow_style=False)
PY
    [ -f "$ETC_BROKER" ] && { source "$REPO_ROOT/scripts/broker_ops.sh"; broker_restart >/dev/null 2>&1 || true; broker_wait_ready "$ETC_BROKER" >/dev/null 2>&1 || true; } 2>/dev/null || true
    rm -f "$HEALTH_JSON" 2>/dev/null || true
}
trap cleanup EXIT

health_platforms() {
    curl -s "$BASE/health" -o "$HEALTH_JSON" 2>/dev/null || true
    python3 -c "import json; d=json.load(open('$HEALTH_JSON')); print('\n'.join(sorted(p.get('platform') for p in (d.get('platforms') or []) if isinstance(p,dict) and p.get('platform'))))" 2>/dev/null || true
}

baseline_before=$(health_platforms)
echo "T40 baseline /health platforms (before): $baseline_before" | tee "$EV/t40_baseline_before.txt"

# --- 1. Register the temporary platform via `make platform` (single-source flow) ---
make -C "$REPO_ROOT" platform ID="$PLATFORM_ID" PACKAGE=com.android.settings \
    >"$EV/t40_make_platform.out" 2>&1 \
    || { echo "[T40] FAIL: make platform exited non-zero"; cat "$EV/t40_make_platform.out"; exit 1; }

H1=$(health_platforms)
[ "$H1" = "$(printf '%s\n' "$H1" | grep -v "^$")" ] || true
echo "$H1" | grep -qx "$PLATFORM_ID" \
    || { echo "[T40] FAIL: $PLATFORM_ID missing from /health after make platform"; echo "$H1"; exit 1; }
echo "[T40] make platform: $PLATFORM_ID present in /health"

# --- 2. Full `make install` (the action that historically dropped local platforms) ---
make -C "$REPO_ROOT" install >"$EV/t40_make_install.out" 2>&1 \
    || { echo "[T40] FAIL: make install exited non-zero"; cat "$EV/t40_make_install.out"; exit 1; }
echo "[T40] make install: exit 0"

# --- 3. After install the temporary platform must survive, and so must the baseline ---
H2=$(health_platforms)
echo "$H2" | grep -qx "$PLATFORM_ID" \
    || { echo "[T40] FAIL: $PLATFORM_ID dropped by make install"; echo "after install: $H2"; exit 1; }
while IFS= read -r p; do
    [ -n "$p" ] || continue
    echo "$H2" | grep -qx "$p" \
        || { echo "[T40] FAIL: baseline platform '$p' dropped by make install"; echo "after install: $H2"; exit 1; }
done <<< "$baseline_before"
echo "[T40] make install preserved $PLATFORM_ID and all baseline platforms"

# --- 4. Remove the temporary platform; baseline must be untouched ---
make -C "$REPO_ROOT" platform-remove ID="$PLATFORM_ID" \
    >"$EV/t40_make_platform_remove.out" 2>&1 \
    || { echo "[T40] FAIL: make platform-remove exited non-zero"; cat "$EV/t40_make_platform_remove.out"; exit 1; }

H3=$(health_platforms)
echo "$H3" | grep -qx "$PLATFORM_ID" \
    && { echo "[T40] FAIL: $PLATFORM_ID still present after platform-remove"; echo "$H3"; exit 1; }
while IFS= read -r p; do
    [ -n "$p" ] || continue
    echo "$H3" | grep -qx "$p" \
        || { echo "[T40] FAIL: baseline platform '$p' touched by platform-remove"; echo "$H3"; exit 1; }
done <<< "$baseline_before"

{
    echo "T40 raw evidence — install preserves local platforms (PB-NL5)"
    echo "============================================================"
    echo "baseline (before):    $baseline_before"
    echo "after make platform:  $H1"
    echo "after make install:   $H2"
    echo "after remove:         $H3"
    echo ""
    echo "--- make platform (tail) ---"
    tail -n 8 "$EV/t40_make_platform.out"
    echo ""
    echo "--- make install (tail) ---"
    tail -n 8 "$EV/t40_make_install.out"
    echo ""
    echo "--- make platform-remove (tail) ---"
    tail -n 8 "$EV/t40_make_platform_remove.out"
} > "$EV/t40_install_preserves.txt"

echo "[T40] $PLATFORM_ID created by make platform, survived make install, removed by platform-remove, baseline untouched — PASS"
