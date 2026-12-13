#!/usr/bin/env bash
# Direct platform binding: sudo make platform ID=<name> PACKAGE=<package>
# Unbind: sudo make platform ID=<name> PACKAGE=-
#
# PB-NL5 single source of truth: the binding is written into
# config/broker.local.yaml (gitignored), then the runtime config
# /etc/phonebroker/broker.yaml is re-derived from repo + local via
# broker_apply_rederived (validate → restart → poll /health; on any failure both
# local and runtime are rolled back). This is what makes `make platform`
# survive `make install` (before PB-NL5 the runtime file was edited in place, so
# `make install` dropped owner-only platforms — the 2026-12-03 aukro_cz incident).
set -euo pipefail

ID="${1:?Usage: make platform ID=<name> PACKAGE=<package>}"
PACKAGE="${2:?Usage: make platform ID=<name> PACKAGE=<package>}"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
source "$SCRIPT_DIR/adb_cmd.sh"
source "$SCRIPT_DIR/broker_ops.sh"

LOCAL_CONFIG="$REPO_ROOT/config/broker.local.yaml"
REPO_CONFIG="$REPO_ROOT/config/broker.yaml"
ETC_BROKER="/etc/phonebroker/broker.yaml"

[ -f "$ETC_BROKER" ] || { echo "ERROR: $ETC_BROKER not found — run 'sudo make install' first" >&2; exit 1; }

SERIAL=$(python3 -c "import yaml; print(yaml.safe_load(open('$ETC_BROKER'))['adb']['serial'])")

# Verify package is installed (skip for unbind)
if [ "$PACKAGE" != "-" ]; then
    echo "[platform] Verifying package '$PACKAGE' on phone..."
    PM_PATH=$(adb_cmd -s "$SERIAL" shell pm path "$PACKAGE" 2>/dev/null || true)
    if [ -z "$PM_PATH" ]; then
        echo "ERROR: package '$PACKAGE' not found on phone (pm path returned empty)" >&2
        exit 1
    fi
    echo "[platform] Found: $PM_PATH"
fi

# --- PB-NL5: write the binding into the single source of truth (local config) ---
PACKAGE_ARG="$PACKAGE"
[ "$PACKAGE_ARG" = "-" ] && PACKAGE_ARG=""
python3 "$SCRIPT_DIR/local_platforms.py" "$LOCAL_CONFIG" set "$ID" "$PACKAGE_ARG"
echo "[platform] Local config updated: platforms.$ID.package = '${PACKAGE_ARG}'"

# Re-derive the runtime from repo + local; validate → restart → poll /health.
# On any failure, both the runtime and the local config are rolled back and the
# broker is brought back on the previous runtime config.
if broker_apply_rederived "$LOCAL_CONFIG" "$REPO_CONFIG" "$ETC_BROKER"; then
    # The local config was written by root — hand it back to the invoking user.
    if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then
        chown "$SUDO_USER:$SUDO_USER" "$LOCAL_CONFIG"
    fi
    echo "[platform] Done — '$ID' → '${PACKAGE_ARG}' (source: $LOCAL_CONFIG)."
else
    if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then
        [ -f "$LOCAL_CONFIG" ] && chown "$SUDO_USER:$SUDO_USER" "$LOCAL_CONFIG"
    fi
    echo "ERROR: re-derive failed — runtime and local config rolled back, broker on previous config" >&2
    exit 1
fi
