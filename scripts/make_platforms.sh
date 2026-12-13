#!/usr/bin/env bash
# Detect platform packages on phone and write bindings to the local config
# (single source of truth, PB-NL5), then re-derive the runtime config via
# broker_apply_rederived (validate → restart → poll /health; on any failure both
# local and runtime are rolled back). For unmatched platforms: interactive
# selection from unbound packages. Preserves local entries that have no keyword
# match (e.g. owner platforms like aukro_cz). Run as root: sudo make platforms
set -euo pipefail

DRY_RUN=0
if [ "${1:-}" = "--dry-run" ]; then
    DRY_RUN=1
fi

LOG="/tmp/phonebroker-platforms.log"
install -m 644 /dev/null "$LOG"
exec > >(tee -a "$LOG") 2>&1

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
source "$SCRIPT_DIR/adb_cmd.sh"
source "$SCRIPT_DIR/broker_ops.sh"

LOCAL_CONFIG="$REPO_ROOT/config/broker.local.yaml"
REPO_CONFIG="$REPO_ROOT/config/broker.yaml"
ETC_BROKER="/etc/phonebroker/broker.yaml"

[ -f "$ETC_BROKER" ] || { echo "ERROR: $ETC_BROKER not found — run 'sudo make install' first" >&2; exit 1; }
[ -f "$REPO_CONFIG" ] || { echo "ERROR: $REPO_CONFIG not found" >&2; exit 1; }

if [ "$DRY_RUN" -eq 1 ]; then
    echo "[DRY-RUN] Would read packages from phone and match platforms."
    echo "[DRY-RUN] Would update $LOCAL_CONFIG (source of truth)."
    echo "[DRY-RUN] Would re-derive $ETC_BROKER and restart phonebroker."
    exit 0
fi

SERIAL=$(python3 -c "import yaml; print(yaml.safe_load(open('$ETC_BROKER'))['adb']['serial'])")

echo "[platforms] Reading third-party packages from phone..."
PACKAGES=$(adb_cmd -s "$SERIAL" shell pm list packages -3 2>/dev/null | \
    sed 's/^package://' | sort)

[ -n "$PACKAGES" ] || { echo "ERROR: no packages found (phone connected?)" >&2; exit 1; }

echo "[platforms] Matching against platform keywords..."

# Match packages to platforms by repo keywords (+ interactive for unmatched).
# Writes the matched bindings as JSON to MATCH_JSON (the source of truth is
# updated afterwards); the human report goes to stdout/log.
MATCH_JSON="$(mktemp)"
PACKAGES="$PACKAGES" REPO_CONFIG="$REPO_CONFIG" ETC_BROKER="$ETC_BROKER" MATCH_JSON="$MATCH_JSON" python3 << 'PYEOF'
import json
import os

import yaml

repo_config = os.environ["REPO_CONFIG"]
etc_broker = os.environ["ETC_BROKER"]
match_json = os.environ["MATCH_JSON"]
packages = [p.strip() for p in os.environ["PACKAGES"].splitlines() if p.strip()]

with open(repo_config) as f:
    repo_cfg = yaml.safe_load(f)
with open(etc_broker) as f:
    cfg = yaml.safe_load(f)

platforms_cfg = repo_cfg.get("platforms", {})
keyword_map = {}
for platform, pcfg in platforms_cfg.items():
    kws = pcfg.get("keywords", [])
    if kws:
        keyword_map[platform] = kws

# Match packages to platforms by keywords
found = {}
not_found = []
bound_packages = set()

for platform, keywords in keyword_map.items():
    matched = None
    for pkg in packages:
        pkg_lower = pkg.lower()
        if any(kw in pkg_lower for kw in keywords):
            matched = pkg
            break
    if matched:
        found[platform] = matched
        bound_packages.add(matched)
    else:
        not_found.append(platform)

# Already-bound packages from current runtime config
for platform, pcfg in cfg.get("platforms", {}).items():
    pkg = pcfg.get("package", "")
    if pkg:
        bound_packages.add(pkg)

# Unbound: installed but not matched by keyword and not already bound
unbound = [p for p in packages if p not in bound_packages]

# Interactive: assign unbound packages to unmatched platforms
if not_found and unbound:
    print(f"\nНе найдены по ключевым словам: {', '.join(not_found)}")
    print("Установленные сторонние пакеты, ещё не привязанные:")
    for i, pkg in enumerate(unbound, 1):
        print(f"  {i}. {pkg}")

    for platform in list(not_found):
        if not unbound:
            break
        print(f"\n[{platform}] Введите номер пакета (Enter — пропустить): ", end="", flush=True)
        try:
            choice = input().strip()
        except (EOFError, KeyboardInterrupt):
            choice = ""
        if choice and choice.isdigit() and 1 <= int(choice) <= len(unbound):
            idx = int(choice) - 1
            pkg = unbound.pop(idx)
            found[platform] = pkg
            bound_packages.add(pkg)
            not_found.remove(platform)
            print(f"  → {pkg}")

# Emit the matched bindings (local config is updated from this afterwards).
with open(match_json, "w") as f:
    json.dump({p: {"package": pkg} for p, pkg in found.items()}, f)

# Report table
print(f"\n{'Площадка':<25s} {'Пакет':<45s}")
print(f"{'─' * 25:<25s} {'─' * 45:<45s}")
for platform in keyword_map:
    if platform in found:
        print(f"{platform:<25s} {found[platform]:<45s}")
    else:
        print(f"{platform:<25s} {'(не привязан)':<45s}")

if not_found:
    print(f"\nНе привязаны: {', '.join(not_found)}")
    print("Привязать вручную: sudo make platform ID=<площадка> PACKAGE=<пакет>")
PYEOF

# --- PB-NL5: write matched bindings into the local source of truth, then re-derive ---
python3 "$SCRIPT_DIR/local_platforms.py" "$LOCAL_CONFIG" merge "$(cat "$MATCH_JSON")"
rm -f "$MATCH_JSON"

# Re-derive the runtime from repo + local (IME preserved; unmatched local
# entries such as aukro_cz are kept). On any failure both configs roll back.
if broker_apply_rederived "$LOCAL_CONFIG" "$REPO_CONFIG" "$ETC_BROKER"; then
    if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then
        [ -f "$LOCAL_CONFIG" ] && chown "$SUDO_USER:$SUDO_USER" "$LOCAL_CONFIG"
    fi
    echo "[platforms] Done — source: $LOCAL_CONFIG → re-derived $ETC_BROKER. Log: $LOG"
else
    if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then
        [ -f "$LOCAL_CONFIG" ] && chown "$SUDO_USER:$SUDO_USER" "$LOCAL_CONFIG"
    fi
    echo "ERROR: re-derive failed — runtime and local config rolled back, broker on previous config" >&2
    exit 1
fi
