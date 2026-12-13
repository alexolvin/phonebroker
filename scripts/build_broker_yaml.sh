#!/usr/bin/env bash
# Rebuild a broker.yaml from repo defaults + local overrides + phone IME.
#
# Usage: build_broker_yaml.sh REPO_BROKER LOCAL_BROKER OUT_BROKER [IME_TMP] [PROFILE_FILE]
set -euo pipefail

REPO_BROKER="${1:?}"
LOCAL_BROKER="${2:?}"
OUT_BROKER="${3:?}"
IME_TMP="${4:-}"

# Build broker.yaml (repo defaults + local overrides + phone IME).
#
# PB-NL5 single source of truth: `config/broker.local.yaml` (gitignored) is the
# source for owner platforms, clients and dev.allowed_clients. The runtime file
# (out_path) is the OUTPUT of this merge, never an input for platform data — the
# old "preserve package from out_path for repo platforms only" logic dropped
# owner platforms added via `make platform` that were absent from the repo config
# (the 2026-12-03 aukro_cz incident).
python3 - "$REPO_BROKER" "$LOCAL_BROKER" "$OUT_BROKER" "$IME_TMP" << 'PYEOF'
import os, sys, yaml

public_path, local_path, out_path, ime_tmp = sys.argv[1:5]
with open(public_path) as f:
    cfg = yaml.safe_load(f)
try:
    with open(local_path) as f:
        local = yaml.safe_load(f) or {}
except (FileNotFoundError, yaml.YAMLError):
    local = {}

serial = (local.get("adb") or {}).get("serial", "")
if serial and serial != "YOUR_ADB_SERIAL":
    cfg.setdefault("adb", {})["serial"] = serial

# Merge platforms: repo defaults (keywords, max_duration_s) overlaid by local
# overrides (owner package bindings + owner-added platforms such as aukro_cz).
# Local wins per key; local may add platforms that are not in the repo config.
merged_platforms = {}
for pid, pcfg in (cfg.get("platforms") or {}).items():
    merged_platforms[pid] = dict(pcfg or {})
for pid, pcfg in (local.get("platforms") or {}).items():
    entry = dict(merged_platforms.get(pid) or {})
    entry.update(pcfg or {})
    merged_platforms[pid] = entry
cfg["platforms"] = merged_platforms

# Merge clients: repo defaults (diag) + local overrides (local wins)
merged_clients = dict(cfg.get("clients") or {})
for name, ccfg in (local.get("clients") or {}).items():
    entry = dict(merged_clients.get(name) or {})
    entry.update(ccfg or {})
    merged_clients[name] = entry
cfg["clients"] = merged_clients

# Merge remote section (local wins)
local_remote = local.get("remote") or {}
if local_remote:
    cfg.setdefault("remote", {}).update(local_remote)

# Merge dev section (local allowed_clients wins)
local_dev = local.get("dev") or {}
if local_dev.get("allowed_clients") is not None:
    cfg.setdefault("dev", {})["allowed_clients"] = local_dev["allowed_clients"]

# IME: use the freshly-read phone value (install) when provided; otherwise
# preserve the existing ime.system_default from the runtime (out_path) so a
# mid-run rebuild (`make platform`) does not wipe the broker's IME.
if os.path.isfile(ime_tmp):
    with open(ime_tmp) as f:
        ime = f.read().strip()
    if ime and ime != "null":
        cfg.setdefault("ime", {})["system_default"] = ime
        print(f"[install]   IME written: {ime}")
else:
    try:
        with open(out_path) as f:
            old_cfg = yaml.safe_load(f) or {}
        old_ime = (old_cfg.get("ime") or {}).get("system_default", "")
        if old_ime:
            cfg.setdefault("ime", {})["system_default"] = old_ime
    except (FileNotFoundError, yaml.YAMLError):
        pass

with open(out_path, "w") as f:
    yaml.dump(cfg, f, default_flow_style=False, sort_keys=False)
PYEOF
