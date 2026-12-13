#!/usr/bin/env bash
# Remove a platform binding: sudo make platform-remove ID=<name>
#
# PB-NL5 single source of truth: the platform is removed from
# config/broker.local.yaml (gitignored), then the runtime config is re-derived
# from repo + local via broker_apply_rederived (validate → restart → poll
# /health; on any failure both local and runtime are rolled back). Owner-only
# platforms (absent from the repo config) vanish from /health; repo platforms
# keep their repo default but lose any local override. Idempotent: exit 0 if the
# platform is absent from both local and runtime.
set -euo pipefail

ID="${1:?Usage: make platform-remove ID=<name>}"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
source "$SCRIPT_DIR/broker_ops.sh"

LOCAL_CONFIG="$REPO_ROOT/config/broker.local.yaml"
REPO_CONFIG="$REPO_ROOT/config/broker.yaml"
ETC_BROKER="/etc/phonebroker/broker.yaml"
[ -f "$ETC_BROKER" ] || { echo "ERROR: $ETC_BROKER not found" >&2; exit 1; }

# Idempotent: absent from both the local source and the runtime → nothing to do.
PRESENT=$(LOCAL_CONFIG="$LOCAL_CONFIG" ETC_BROKER="$ETC_BROKER" ID="$ID" python3 -c "
import os, yaml
def has(path, pid):
    try:
        with open(path) as f:
            return pid in ((yaml.safe_load(f) or {}).get('platforms') or {})
    except (FileNotFoundError, yaml.YAMLError):
        return False
pid = os.environ['ID']
print(1 if (has(os.environ['LOCAL_CONFIG'], pid) or has(os.environ['ETC_BROKER'], pid)) else 0)
")
if [ "$PRESENT" = "0" ]; then
    echo "[platform-remove] Platform '$ID' not present (local or runtime) — nothing to remove."
    exit 0
fi

# Remove from the single source of truth (local); no-op if it was runtime-only.
python3 "$SCRIPT_DIR/local_platforms.py" "$LOCAL_CONFIG" remove "$ID"

# Re-derive the runtime from repo + local (owner-only/stale entries drop; repo
# platforms keep their repo default). On any failure both configs roll back.
if broker_apply_rederived "$LOCAL_CONFIG" "$REPO_CONFIG" "$ETC_BROKER"; then
    if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then
        [ -f "$LOCAL_CONFIG" ] && chown "$SUDO_USER:$SUDO_USER" "$LOCAL_CONFIG"
    fi
    # Report whether the platform still remains (repo platforms persist by default).
    STILL=$(ETC_BROKER="$ETC_BROKER" ID="$ID" python3 -c "
import os, yaml
with open(os.environ['ETC_BROKER']) as f:
    print(1 if os.environ['ID'] in ((yaml.safe_load(f) or {}).get('platforms') or {}) else 0)
")
    if [ "$STILL" = "1" ]; then
        echo "[platform-remove] Local override removed; platform '$ID' persists from repo config."
    else
        echo "[platform-remove] Done — platform '$ID' removed (source: $LOCAL_CONFIG)."
    fi
else
    if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then
        [ -f "$LOCAL_CONFIG" ] && chown "$SUDO_USER:$SUDO_USER" "$LOCAL_CONFIG"
    fi
    echo "ERROR: re-derive failed — runtime and local config rolled back, broker on previous config" >&2
    exit 1
fi
