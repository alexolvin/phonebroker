#!/usr/bin/env bash
# T39 (PB-NL5): a config-changing command must validate before restarting, and
# must roll back BOTH the single source of truth (config/broker.local.yaml) and
# the re-derived runtime config when the built config is invalid.
#
#   1. Snapshot the live runtime config + the local config.
#   2. Inject a deliberately invalid entry into the SOURCE (local):
#      platforms[acceptance_latent_bad].limits = {}  (`limits` was removed in
#      PB-NL and is extra_forbidden — the 2026-12-03 incident that took the
#      broker down for all clients).
#   3. `make platform` re-derives the runtime from repo + local, so the latent
#      entry is carried into the built config → VALIDATE fails → ROLL BACK both
#      local and the runtime config → exit non-zero, WITHOUT leaving the broker
#      on the bad config.
#   4. Assert: exit != 0, /health == 200, and the runtime config is
#      byte-identical to the state captured right before `make platform` ran.
#   5. Restore the clean local config (drop the latent entry) and restart so the
#      broker is back on a valid config.
set -euo pipefail
source "$(dirname "$0")/common.sh"   # for $BASE

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BROKER_YAML="/etc/phonebroker/broker.yaml"
LOCAL_YAML="$REPO_ROOT/config/broker.local.yaml"
EV="$REPO_ROOT/evidence/PB-NL4"
mkdir -p "$EV"

CLEAN="$(mktemp)"      # clean runtime snapshot
LOCAL_CLEAN="$(mktemp)"  # clean local snapshot
PRE="$(mktemp)"        # runtime state right before `make platform`
cp "$BROKER_YAML" "$CLEAN"
cp "$LOCAL_YAML" "$LOCAL_CLEAN"

cleanup() {
    # Restore the clean runtime + local configs and bring the broker back.
    cp "$CLEAN" "$BROKER_YAML" 2>/dev/null || true
    cp "$LOCAL_CLEAN" "$LOCAL_YAML" 2>/dev/null || true
    source "$REPO_ROOT/scripts/broker_ops.sh"
    broker_restart >/dev/null 2>&1 || true
    broker_wait_ready "$BROKER_YAML" >/dev/null 2>&1 || true
    rm -f "$CLEAN" "$LOCAL_CLEAN" "$PRE" "$BROKER_YAML.bak" "$LOCAL_YAML.bak" 2>/dev/null || true
}
trap cleanup EXIT

# 2. Inject the latent invalid entry into the SOURCE (local config). `limits`
#    is extra_forbidden in the broker's PlatformConfig model.
python3 - "$LOCAL_YAML" <<'PY'
import sys, yaml
p = sys.argv[1]
cfg = yaml.safe_load(open(p)) or {}
cfg.setdefault("platforms", {})["acceptance_latent_bad"] = {"package": "", "limits": {}}
yaml.safe_dump(cfg, open(p, "w"), default_flow_style=False)
PY

# 3. Snapshot the runtime state right before `make platform`.
cp "$BROKER_YAML" "$PRE"
cp "$LOCAL_YAML" "$EV/t39_config_pre_makeplatform_local.yaml"
cp "$BROKER_YAML" "$EV/t39_config_pre_makeplatform_runtime.yaml"

# 4. Run `make platform` (bind). Expect: re-derive carries the latent entry →
#    validate -> fail -> rollback (local + runtime) -> exit != 0.
set +e
make -C "$REPO_ROOT" platform ID=acceptance_tmp PACKAGE=com.android.settings \
    >"$EV/t39_make_platform.out" 2>&1
RC=$?
set -e

HEALTH_AFTER=$(curl -s -o /dev/null -w "%{http_code}" "$BASE/health")
if cmp -s "$PRE" "$BROKER_YAML"; then
    UNCHANGED="UNCHANGED (byte-identical to pre-make-platform state)"
else
    UNCHANGED="CHANGED (differs from pre-make-platform state)"
fi

{
    echo "T39 raw evidence — config-safety rollback (PB-NL5)"
    echo "============================================="
    echo "make platform exit code: $RC   (expected: non-zero)"
    echo "/health after:           $HEALTH_AFTER   (expected: 200)"
    echo "runtime config state:    $UNCHANGED"
    echo ""
    echo "--- make platform output ---"
    cat "$EV/t39_make_platform.out"
    echo ""
    echo "--- pre-make-platform runtime platforms (clean) ---"
    python3 -c "import yaml; print(' ', sorted((yaml.safe_load(open('$PRE')).get('platforms') or {}).keys()))"
    echo "--- post-make-platform runtime platforms (rolled back) ---"
    python3 -c "import yaml; print(' ', sorted((yaml.safe_load(open('$BROKER_YAML')).get('platforms') or {}).keys()))"
} > "$EV/t39_config_safety.txt"

# Assertions.
[ "$RC" -ne 0 ] || { echo "[T39] FAIL: expected non-zero exit, got $RC"; exit 1; }
[ "$HEALTH_AFTER" = "200" ] || { echo "[T39] FAIL: /health not 200 (got $HEALTH_AFTER)"; exit 1; }
cmp -s "$PRE" "$BROKER_YAML" || { echo "[T39] FAIL: runtime config changed after failed make platform"; exit 1; }

echo "[T39] exit=$RC (non-zero) /health=200 runtime config unchanged — PASS"
