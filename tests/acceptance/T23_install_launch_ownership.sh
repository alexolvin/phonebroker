#!/usr/bin/env bash
# T23: install app + test APK (Clientb), ops/launch, запись в dev_packages.
#      Имя пакета берётся из APK (androguard), не из параметра клиента.
# TZ T19. Guard: PB_DEV_APK / PB_DEV_TEST_APK (Clientb P0).
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T23"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"
source "$(cd "$(dirname "$0")/../../scripts" && pwd)/adb_cmd.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

TOKEN="${ACCEPTANCE_TOKEN_A:?env not set}"
[ -n "$TOKEN" ] || { echo "SKIP: no acceptance_a token"; exit 0; }
[ -n "${PB_DEV_APK:-}" ] && [ -f "${PB_DEV_APK:-/nonexistent}" ] || { echo "SKIP: PB_DEV_APK not provided"; exit 0; }
[ -n "${PB_DEV_TEST_APK:-}" ] && [ -f "${PB_DEV_TEST_APK:-/nonexistent}" ] || { echo "SKIP: PB_DEV_TEST_APK not provided"; exit 0; }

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

APP_PKG=""
TEST_PKG=""
LEASE_ID=""
cleanup() {
    # Uninstall both packages via broker to clear ownership
    if [ -n "$LEASE_ID" ]; then
        for p in "$APP_PKG" "$TEST_PKG"; do
            if [ -n "$p" ]; then
                curl -sS -X POST "$BASE/lease/$LEASE_ID/dev/uninstall" \
                    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
                    -d "{\"package\":\"$p\"}" >/dev/null 2>&1 || true
            fi
        done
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

# 2. A: active lease
RESP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"platform":"device","operation":"test","priority":"interactive","max_duration_s":120}')
CODE=$(echo "$RESP" | tail -1); BODY=$(echo "$RESP" | head -n -1)
[ "$CODE" = "201" ] || { echo "FAIL: lease expected 201, got $CODE: $BODY"; exit 1; }
LEASE_ID=$(echo "$BODY" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
echo "  device lease: $LEASE_ID"

# 3. Install app APK → 200, kind=app, package parsed from APK
APP=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LEASE_ID/dev/install" \
    -H "Authorization: Bearer $TOKEN" -F "apk=@$PB_DEV_APK")
A_CODE=$(echo "$APP" | tail -1); A_BODY=$(echo "$APP" | head -n -1)
echo "  install app: HTTP $A_CODE"
[ "$A_CODE" = "200" ] || { echo "FAIL: app install expected 200, got $A_CODE: $A_BODY"; exit 1; }
APP_PKG=$(echo "$A_BODY" | python3 -c "import json,sys; d=json.load(sys.stdin); print(d['package'])")
echo "$A_BODY" | python3 -c "
import json,sys
d=json.load(sys.stdin)
assert d.get('kind')=='app', f'expected kind=app, got {d.get(\"kind\")}: {d}'
assert d.get('package'), f'no package parsed from APK: {d}'
assert d.get('apk_sha256'), f'no apk_sha256: {d}'
print(f'  app: pkg={d[\"package\"]} version_code={d.get(\"version_code\")} kind={d.get(\"kind\")}')
"

# 4. Install test APK → 200, kind=test, target_package = app package
TEST=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LEASE_ID/dev/install" \
    -H "Authorization: Bearer $TOKEN" -F "apk=@$PB_DEV_TEST_APK")
T_CODE=$(echo "$TEST" | tail -1); T_BODY=$(echo "$TEST" | head -n -1)
echo "  install test: HTTP $T_CODE"
[ "$T_CODE" = "200" ] || { echo "FAIL: test install expected 200, got $T_CODE: $T_BODY"; exit 1; }
TEST_PKG=$(echo "$T_BODY" | python3 -c "import json,sys; d=json.load(sys.stdin); print(d['package'])")
echo "$T_BODY" | python3 -c "
import json,sys
d=json.load(sys.stdin)
assert d.get('kind')=='test', f'expected kind=test, got {d.get(\"kind\")}: {d}'
assert d.get('package'), f'no package parsed from test APK: {d}'
print(f'  test: pkg={d[\"package\"]} target={d.get(\"target_package\")} kind={d.get(\"kind\")}')
"

# 5. ops/launch the app package → 200, launched
LAUNCH=$(curl -sS -w '\n%{http_code}' -X POST "$BASE/lease/$LEASE_ID/ops/launch" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d "{\"package\":\"$APP_PKG\"}")
L_CODE=$(echo "$LAUNCH" | tail -1); L_BODY=$(echo "$LAUNCH" | head -n -1)
echo "  ops/launch: HTTP $L_CODE"
[ "$L_CODE" = "200" ] || { echo "FAIL: launch expected 200, got $L_CODE: $L_BODY"; exit 1; }
echo "$L_BODY" | python3 -c "import json,sys; d=json.load(sys.stdin); assert d.get('launched'), f'not launched: {d}'; print(f'  launched: {d[\"launched\"]} activity={d.get(\"activity\")}')"

# 6. Verify dev_packages DB records (app + test), client=acceptance_a
python3 - "$APP_PKG" "$TEST_PKG" <<'PYEOF'
import sqlite3, sys
app_pkg, test_pkg = sys.argv[1], sys.argv[2]
conn = sqlite3.connect("/var/lib/phonebroker/phonebroker.db")
conn.row_factory = sqlite3.Row
rows = {r["package"]: r for r in conn.execute(
    "SELECT package, client, kind, target_package, apk_sha256 FROM dev_packages WHERE package IN (?, ?)",
    (app_pkg, test_pkg))}
conn.close()
assert app_pkg in rows, f'app package {app_pkg} not in dev_packages: {list(rows)}'
assert test_pkg in rows, f'test package {test_pkg} not in dev_packages: {list(rows)}'
a = rows[app_pkg]; t = rows[test_pkg]
assert a["client"] == "acceptance_a", f'app owner {a["client"]} != acceptance_a'
assert t["client"] == "acceptance_a", f'test owner {t["client"]} != acceptance_a'
assert a["kind"] == "app", f'app kind {a["kind"]} != app'
assert t["kind"] == "test", f'test kind {t["kind"]} != test'
assert t["target_package"] == app_pkg, f'test target {t["target_package"]} != {app_pkg}'
assert a["apk_sha256"], f'no apk_sha256 for app'
print(f'  dev_packages: app={app_pkg}(app) test={test_pkg}(test,target={t["target_package"]}) owner=acceptance_a')
PYEOF

echo "PASS: T23 install app+test + ops/launch + dev_packages records"
