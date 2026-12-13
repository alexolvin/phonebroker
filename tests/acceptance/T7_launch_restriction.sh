#!/usr/bin/env bash
# T7: launch starts the bound package in the foreground.
# The acceptance_test platform is bound in turn to the package of each of
# the 6 real platforms; launch must bring exactly that package to the
# foreground (broker verifies mResumedActivity; the test double-checks via
# dumpsys). Platform counters are NOT consumed: all leases are on
# acceptance_test.
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T7"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
source "$REPO_ROOT/scripts/adb_cmd.sh"

TOKEN="${ACCEPTANCE_TOKEN_A:?}"
PLATFORM="acceptance_test"
ETC_BROKER="/etc/phonebroker/broker.yaml"
SERIAL=$(python3 -c "import yaml; print(yaml.safe_load(open('$ETC_BROKER'))['adb']['serial'])")
LEASE_ID=""

cleanup() {
    if [ -n "$LEASE_ID" ]; then
        curl -sS -X DELETE "$BASE/lease/$LEASE_ID" -H "Authorization: Bearer $TOKEN" >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

# The 6 real platforms (canonical list from the repo config)
mapfile -t PLATFORMS < <(python3 -c "
import yaml
cfg = yaml.safe_load(open('$REPO_ROOT/config/broker.yaml'))
for p in cfg['platforms']:
    print(p)
")

# Packages from /health — the same source the broker uses
# (manual yaml binding or SQLite auto binding)
declare -A PKG
for p in "${PLATFORMS[@]}"; do
    PKG[$p]=$(curl -sS "$BASE/health" | python3 -c "
import json, sys
d = json.load(sys.stdin)
for plat in d.get('platforms', []):
    if plat['platform'] == '$p':
        print(plat['package'])
        break
")
    [ -n "${PKG[$p]}" ] || { echo "FAIL: platform '$p' has no package in /health" >&2; exit 1; }
done

bind_platform() {  # $1=package — bind acceptance_test to it and restart
    python3 - "$ETC_BROKER" "$1" << 'PYEOF'
import sys, yaml
path, pkg = sys.argv[1], sys.argv[2]
with open(path) as f:
    cfg = yaml.safe_load(f)
cfg["platforms"]["acceptance_test"]["package"] = pkg
with open(path, "w") as f:
    yaml.dump(cfg, f, default_flow_style=False, sort_keys=False)
PYEOF
    sysctl restart phonebroker
    wait_healthy
}

foreground_package() {
    # Same forms the broker parses (Android 12–15):
    # dumpsys activity activities: topResumedActivity=/ResumedActivity:/mResumedActivity:
    # dumpsys window: mFocusedApp= (mCurrentFocus= is a window name like
    # NotificationShade, not package/activity).
    # NOTE: capture the dump into a variable first — `grep -m1` on a piped
    # large input SIGPIPEs the writer, and with pipefail the pipeline
    # "fails" despite having produced the result.
    local out line pkg
    out=$(adb_cmd -s "$SERIAL" shell dumpsys activity activities 2>/dev/null) || true
    line=$(printf '%s\n' "$out" | grep -m1 -E 'topResumedActivity=|ResumedActivity:|mResumedActivity:' || true)
    pkg=$(printf '%s\n' "$line" | grep -oP 'u\d+\s+\K[\w.]+' | head -1 || true)
    if [ -z "$pkg" ]; then
        out=$(adb_cmd -s "$SERIAL" shell dumpsys window 2>/dev/null) || true
        line=$(printf '%s\n' "$out" | grep -m1 'mFocusedApp=' || true)
        pkg=$(printf '%s\n' "$line" | grep -oP 'u\d+\s+\K[\w.]+' | head -1 || true)
    fi
    if [ -n "$pkg" ]; then
        printf '%s\n' "$pkg"
    else
        echo "(none)"
    fi
}

echo "Площадка                 Пакет                        Activity                       Передний план"
echo "────────────────────────  ───────────────────────────  ──────────────────────────────  ───────────────────────────"

for p in "${PLATFORMS[@]}"; do
    pkg="${PKG[$p]}"
    bind_platform "$pkg"

    RESP=$(curl_check -X POST "$BASE/lease" \
        -H "Authorization: Bearer $TOKEN" \
        -H "Content-Type: application/json" \
        -d "{\"platform\":\"$PLATFORM\",\"operation\":\"T7-launch-$p\",\"priority\":\"interactive\",\"max_duration_s\":60}")
    LEASE_ID=$(echo "$RESP" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
    STATUS=$(echo "$RESP" | python3 -c "import json,sys; print(json.load(sys.stdin)['status'])")
    [ "$STATUS" = "active" ] || { echo "FAIL: no active lease for $p" >&2; exit 1; }

    HTTP_CODE=$(curl -sS -o /tmp/t7_resp.json -w "%{http_code}" \
        -X POST "$BASE/lease/$LEASE_ID/ops/launch" \
        -H "Authorization: Bearer $TOKEN")
    if [ "$HTTP_CODE" != "200" ]; then
        echo "FAIL: launch for $p: HTTP $HTTP_CODE: $(cat /tmp/t7_resp.json)" >&2
        exit 1
    fi
    ACTIVITY=$(python3 -c "import json; print(json.load(open('/tmp/t7_resp.json'))['activity'])")
    FG=$(foreground_package)
    [ "$FG" = "$pkg" ] || { echo "FAIL: $p foreground is $FG, expected $pkg" >&2; exit 1; }

    printf "%-24s %-26s %-32s %s\n" "$p" "$pkg" "$ACTIVITY" "$FG"

    curl -sS -X DELETE "$BASE/lease/$LEASE_ID" -H "Authorization: Bearer $TOKEN" >/dev/null
    LEASE_ID=""
done

# Restore the default test package
bind_platform "com.android.settings"

echo "PASS: T7 launch restriction (6 platforms, foreground verified)"
