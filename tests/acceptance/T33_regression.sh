#!/usr/bin/env bash
# T33: Регрессия — существующие маркетплейс-клиенты не затронуты dev-операциями.
#      После всех dev-тестов (T19–T32) платформы из /health цела: acceptance_test
#      (маркетплейс-платформа, добавленная run_all.sh setup) присутствует и
#      корректно описана. T1–T14 уже прошли до T19+ в run_all.sh (abort on fail).
# TZ T29. Без лиза, неразрушающий.
set -euo pipefail

# shellcheck disable=SC2034
TEST_NAME="T33"
source "$(cd "$(dirname "$0")" && pwd)/common.sh"

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

wait_healthy

# 1. /health — брокер жив, device подключён, платформы описаны корректно
HEALTH=$(curl_check "$BASE/health")
echo "$HEALTH" | python3 -c "
import json, sys
d = json.load(sys.stdin)
assert 'platforms' in d, f'No platforms in /health: {list(d.keys())}'
plats = d['platforms']
assert len(plats) > 0, f'No platforms listed: {d}'
for p in plats:
    assert 'platform' in p and 'package' in p and 'available' in p, f'Bad platform entry: {p}'
    print(f'  {p[\"platform\"]}: pkg={p[\"package\"] or \"(none)\"} available={p[\"available\"]}')

# 2. acceptance_test (маркетплейс-платформа из setup) присутствует и привязана
names = {p['platform'] for p in plats}
assert 'acceptance_test' in names, f'acceptance_test platform missing — marketplace machinery broken: {names}'
at = next(p for p in plats if p['platform'] == 'acceptance_test')
assert at['package'] == 'com.android.settings', f'acceptance_test binding changed: {at}'
print(f'  acceptance_test intact: pkg={at[\"package\"]} available={at[\"available\"]}')
print(f'  platforms total: {len(plats)} — existing marketplace clients unaffected')
"

echo "PASS: T33 regression — marketplace platforms intact after dev tests"
