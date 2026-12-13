#!/usr/bin/env bash
# T36: sync_packages после dev-установки НЕ привязывает dev-пакет к
#      маркетплейс-платформам (PBU-5). dev-пакет попадает в `unassigned`,
#      а существующие маркетплейс-привязки platform_packages не меняются.
#      Механизм: get_dev_package_names исключает dev-пакеты из keyword-match.
#      Тriggers: maintenance start→end (T12 pattern) → sync_packages.
# §5 «Новый» / PBU-5. Guard: PB_DEV_APK.
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T36"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

TOKEN="${ACCEPTANCE_TOKEN_A:?env not set}"
[ -n "$TOKEN" ] || { echo "SKIP: no acceptance_a token"; exit 0; }
[ -n "${PB_DEV_APK:-}" ] && [ -f "${PB_DEV_APK:-/nonexistent}" ] || { echo "SKIP: PB_DEV_APK not provided"; exit 0; }
OWNER_TOKEN="${PHONEBROKER_TOKEN_OWNER:-$(grep '^PHONEBROKER_TOKEN_OWNER=' /etc/phonebroker/env 2>/dev/null | cut -d= -f2-)}"
[ -n "$OWNER_TOKEN" ] || { echo "SKIP: no owner token"; exit 0; }

# read platform_packages (platform, package) pairs
pp_pairs() {
    python3 - <<'PYEOF'
import sqlite3
conn = sqlite3.connect("/var/lib/phonebroker/phonebroker.db")
for r in conn.execute("SELECT platform, package FROM platform_packages ORDER BY platform"):
    print(f"{r[0]}\t{r[1] or ''}")
PYEOF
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

# 2. Baseline marketplace bindings (before dev-install)
BASELINE_PP=$(pp_pairs)
echo "  baseline platform_packages:"
echo "$BASELINE_PP" | sed 's/^/    /'
BASELINE_PLATS=$(echo "$BASELINE_PP" | cut -f1 | sort)

LEASE_ID=""
APP_PKG=""
MAINT_ACTIVE=""
cleanup() {
    if [ "$MAINT_ACTIVE" = "1" ]; then
        curl -sS -X POST "$BASE/maintenance/end" -H "Authorization: Bearer $OWNER_TOKEN" >/dev/null 2>&1 || true
    fi
    if [ -n "$LEASE_ID" ]; then
        [ -n "$APP_PKG" ] && curl -sS -X POST "$BASE/lease/$LEASE_ID/dev/uninstall" \
            -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
            -d "{\"package\":\"$APP_PKG\"}" >/dev/null 2>&1 || true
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

# 3. Dev lease; install PB_DEV_APK (owned, installed on device)
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":300}')
CODE=$(echo "$RESP" | tail -1); BODY=$(echo "$RESP" | head -n -1)
[ "$CODE" = "201" ] || { echo "FAIL: lease expected 201, got $CODE: $BODY"; exit 1; }
LEASE_ID=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
APP_PKG=$(curl -sS -X POST "$BASE/lease/$LEASE_ID/dev/install" \
    -H "Authorization: Bearer $TOKEN" -F "apk=@$PB_DEV_APK" \
    | python3 -c "import json,sys; print(json.load(sys.stdin)['package'])")
echo "  installed dev package: $APP_PKG (owned by acceptance_a)"

# 4. maintenance start (revokes dev lease) → end (triggers sync_packages)
MAINT_ACTIVE="1"
curl_check -X POST "$BASE/maintenance/start" -H "Authorization: Bearer $OWNER_TOKEN" >/dev/null
SYNCD=$(curl_check -X POST "$BASE/maintenance/end" -H "Authorization: Bearer $OWNER_TOKEN")
MAINT_ACTIVE=""
LEASE_ID=""   # lease was revoked by maintenance.start
sleep 1

# 5. Post-sync: dev package NOT bound to any marketplace platform
POST_PP=$(pp_pairs)
echo "  post-sync platform_packages:"
echo "$POST_PP" | sed 's/^/    /'
POST_PLATS=$(echo "$POST_PP" | cut -f1 | sort)

[ "$BASELINE_PLATS" = "$POST_PLATS" ] \
    || { echo "FAIL: marketplace platform set changed after sync:"; diff <(echo "$BASELINE_PP") <(echo "$POST_PP") || true; exit 1; }
echo "  marketplace platform set unchanged: OK"

echo "$POST_PP" | cut -f2 | grep -qx "$APP_PKG" \
    && { echo "FAIL: dev package $APP_PKG got bound to a marketplace platform"; exit 1; }
echo "  dev package not bound to any marketplace platform: OK"

# 6. sync result: dev package classified as `unassigned`, never `bound`
python3 - "$APP_PKG" "$SYNCD" <<'PYEOF'
import json, sys
app_pkg, sync_raw = sys.argv[1], sys.argv[2]
d = json.loads(sync_raw)
sync = d.get('sync', d)
bound = sync.get('bound', [])
unassigned = sync.get('unassigned', [])
assert not any(app_pkg in b for b in bound), f'dev package in bound: {bound}'
assert app_pkg in unassigned, f'dev package not in unassigned: {unassigned}'
print(f'  sync.bound: {len(bound)} entries (dev pkg absent): OK')
print(f'  sync.unassigned contains {app_pkg}: OK')
PYEOF

# 7. ownership row still present (package not uninstalled at lease end)
python3 - "$APP_PKG" <<'PYEOF'
import sqlite3, sys
pkg = sys.argv[1]
conn = sqlite3.connect("/var/lib/phonebroker/phonebroker.db")
row = conn.execute("SELECT client, kind FROM dev_packages WHERE package=?", (pkg,)).fetchone()
assert row is not None, f'dev ownership row missing after lease end: {pkg}'
print(f'  dev_packages ownership persists: client={row[0]} kind={row[1]}: OK')
PYEOF

echo "PASS: T36 sync_packages does not bind dev package to marketplace platforms (PBU-5)"
