#!/usr/bin/env bash
# broker_ops.sh — shared helpers for safe broker config deployment.
#
# Source this file (do not execute directly):
#     source "$(cd "$(dirname "$0")" && pwd)/broker_ops.sh"
#
# Every command that rewrites /etc/phonebroker/broker.yaml (make platform,
# make platforms, make platform-remove, make token, ...) must:
#   1. validate the new file with the SAME Pydantic model the service loads
#      (python -m phonebroker.config --check, run under the /opt venv python
#      so it is the exact code the service runs);
#   2. on validation failure, roll the file back to the previous version,
#      exit non-zero, and let the broker keep running on its old config;
#   3. on success, restart the broker and poll /health until HTTP 200, using
#      restart_readiness_timeout_s from the config (no fixed sleep).
#
# A bad config must never take the broker down for all clients, and a command
# must never report success before /health actually returns 200 (the old
# `sleep 2; curl` produced `curl: (7) Connection refused` during startup).

# The broker interpreter: /opt/phonebroker/.venv/bin/python (the code the
# service runs). Fall back to the repo venv in development.
BROKER_OPS_PY="/opt/phonebroker/.venv/bin/python"
if [ ! -x "$BROKER_OPS_PY" ]; then
    BROKER_OPS_PY="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/.venv/bin/python"
fi

# broker_restart: restart the phonebroker service.
broker_restart() {
    echo "[broker] Restarting phonebroker..."
    # Clear any accumulated start-failure state first. A prior failed restart
    # within systemd's StartLimitInterval would otherwise make this restart
    # refuse with "start of the service was attempted too often" (e.g. right
    # after T39's rollback restart). We always intend to (re)start here, so
    # resetting the counter is the correct behavior, not a mask of a real fault.
    systemctl reset-failed phonebroker 2>/dev/null || true
    systemctl restart phonebroker
}

# broker_wait_ready <config_path>: poll /health until HTTP 200.
# The timeout is restart_readiness_timeout_s from <config_path> (default 30).
# Returns 0 once healthy, 1 on timeout.
broker_wait_ready() {
    local cfg="${1:-/etc/phonebroker/broker.yaml}"
    local port timeout deadline code
    port=$("$BROKER_OPS_PY" -c "import yaml; print(yaml.safe_load(open('$cfg'))['port'])")
    timeout=$("$BROKER_OPS_PY" -c "import yaml; print(int(yaml.safe_load(open('$cfg')).get('restart_readiness_timeout_s', 30)))")
    deadline=$(( $(date +%s) + timeout ))
    echo "[broker] Waiting up to ${timeout}s for /health 200 on 127.0.0.1:${port} ..."
    while :; do
        code=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:${port}/health" 2>/dev/null) || code=000
        if [ "$code" = "200" ]; then
            echo "[broker] /health: OK (200)"
            return 0
        fi
        if [ "$(date +%s)" -ge "$deadline" ]; then
            echo "[broker] ERROR: /health did not return 200 within ${timeout}s (last code: ${code:-000})" >&2
            return 1
        fi
        sleep 1
    done
}

# broker_validate <config_path>: validate a config with the broker's own model.
# Returns 0 on valid, 1 on invalid (pydantic prints each error).
broker_validate() {
    local cfg="$1"
    echo "[broker] Validating $cfg with the broker's own config model..."
    "$BROKER_OPS_PY" -m phonebroker.config --check "$cfg"
}

# broker_validate_or_rollback <config_path>:
#   validate <config_path>; on failure restore <config_path>.bak and return 1.
# The caller MUST create <config_path>.bak (cp) before rewriting the file.
# On failure the broker is left untouched (it keeps its in-memory config).
broker_validate_or_rollback() {
    local cfg="$1"
    if ! broker_validate "$cfg"; then
        echo "[broker] CONFIG INVALID — rolling back $cfg to $cfg.bak" >&2
        if [ -f "$cfg.bak" ]; then
            cp "$cfg.bak" "$cfg"
            echo "[broker] Restored $cfg from $cfg.bak" >&2
        else
            echo "[broker] WARNING: no $cfg.bak to restore; broker keeps its in-memory config" >&2
        fi
        echo "[broker] Broker keeps running on the previous config." >&2
        return 1
    fi
    return 0
}

# broker_apply_config <config_path>: the full safe cycle for a config the
# caller has just rewritten (with <config_path>.bak created first):
#   validate (rollback + return 1 on error) → restart → wait for /health 200.
# Returns the non-zero status of the first failing step.
broker_apply_config() {
    local cfg="$1"
    broker_validate_or_rollback "$cfg" || return 1
    broker_restart
    broker_wait_ready "$cfg"
}

# _broker_rederived_rollback: restore the runtime AND local config to their
# pre-re-derivation state, then bring the broker back on the restored runtime.
_broker_rederived_rollback() {
    local local_cfg="$1" local_bak="$2" etc_cfg="$3" etc_bak="$4" local_existed="$5"
    echo "[broker] Rolling back re-derivation (runtime + local config)..."
    cp -f "$etc_bak" "$etc_cfg"
    if [ "$local_existed" = "1" ]; then
        cp -f "$local_bak" "$local_cfg"
    else
        rm -f "$local_cfg"
    fi
    rm -f "$etc_bak" "$local_bak"
    chown root:phonebroker "$etc_cfg" 2>/dev/null || true
    chmod 640 "$etc_cfg" 2>/dev/null || true
    systemctl restart phonebroker 2>/dev/null || true
    broker_wait_ready "$etc_cfg" 2>/dev/null || true
}

# broker_apply_rederived <local_config> <repo_config> <etc_config>:
# Re-derive <etc_config> from <repo_config> + <local_config>, then apply it
# safely: validate the re-derived config with the broker's own model → restart →
# poll /health to 200. On ANY failure (build, validation, or readiness) restore
# BOTH the runtime config AND the local config to their pre-call state and bring
# the broker back on the restored runtime.
#
# The caller must have already edited <local_config> (the single source of truth)
# before calling this — this is the PB-NL5 single-source flow used by
# `make platform` / `make platform-remove` / `make platforms`.
broker_apply_rederived() {
    local local_cfg="$1" repo_cfg="$2" etc_cfg="$3"
    local local_bak="${local_cfg}.bak" etc_bak="${etc_cfg}.bak"
    local local_existed=0 build_script
    build_script="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/build_broker_yaml.sh"

    [ -f "$local_cfg" ] && { cp -f "$local_cfg" "$local_bak"; local_existed=1; }
    cp -f "$etc_cfg" "$etc_bak"

    # Re-derive the runtime config from repo + local (IME preserved from runtime).
    if ! bash "$build_script" "$repo_cfg" "$local_cfg" "$etc_cfg" ""; then
        _broker_rederived_rollback "$local_cfg" "$local_bak" "$etc_cfg" "$etc_bak" "$local_existed"
        return 1
    fi

    if ! broker_validate "$etc_cfg"; then
        _broker_rederived_rollback "$local_cfg" "$local_bak" "$etc_cfg" "$etc_bak" "$local_existed"
        return 1
    fi

    # Restart + readiness (we manage our own backups, so no broker_apply_config
    # .bak juggling).
    if ! { broker_restart; broker_wait_ready "$etc_cfg"; }; then
        _broker_rederived_rollback "$local_cfg" "$local_bak" "$etc_cfg" "$etc_bak" "$local_existed"
        return 1
    fi

    rm -f "$etc_bak" "$local_bak"
    return 0
}
