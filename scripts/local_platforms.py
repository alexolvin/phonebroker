#!/usr/bin/env python3
"""Edit owner platform bindings in config/broker.local.yaml — the single source
of truth for `make platform` / `make platform-remove` / `make platforms` (PB-NL5).

The runtime config /etc/phonebroker/broker.yaml is DERIVED from this file (via
build_broker_yaml.sh), never edited directly. Before PB-NL5, `make platform`
edited the runtime file in place, so `make install` (which re-derives from the
repo config + this file) silently dropped owner platforms that only existed in
the runtime — the 2026-12-03 aukro_cz incident.

Subcommands:
    set <id> <package>   set platforms[id].package = package ("" = unbind)
    remove <id>          delete platforms[id] (no-op if absent)
    merge <json>         merge {id: {"package": pkg}, ...} into platforms

The file is created with a stable header if absent; all other keys (adb, ssh,
clients, dev, remote) are preserved on every edit.
"""
import json
import os
import sys

import yaml

HEADER = """# Local overrides — gitignored, never published.
# Merged over config/broker.yaml by scripts/install.sh into
# /etc/phonebroker/broker.yaml at install time.
#
# platforms: owner-registered platform bindings — the single source of truth
# (PB-NL5). `make platform` / `make platform-remove` / `make platforms` write
# here, then re-derive the runtime config from repo + this file.
"""


def load(path: str) -> dict:
    if os.path.isfile(path):
        with open(path) as f:
            return yaml.safe_load(f) or {}
    return {}


def save(path: str, data: dict) -> None:
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(HEADER)
        yaml.dump(data, f, default_flow_style=False, sort_keys=False)
    os.replace(tmp, path)


def platforms(data: dict) -> dict:
    if not isinstance(data.get("platforms"), dict):
        data["platforms"] = {}
    return data["platforms"]


def main() -> int:
    if len(sys.argv) < 3:
        print(
            f"usage: {sys.argv[0]} <local.yaml> <set|remove|merge> ...",
            file=sys.stderr,
        )
        return 2
    path, mode = sys.argv[1], sys.argv[2]
    data = load(path)

    if mode == "set":
        if len(sys.argv) != 5:
            print("usage: <local.yaml> set <id> <package>", file=sys.stderr)
            return 2
        pid, pkg = sys.argv[3], sys.argv[4]
        entry = dict(platforms(data).get(pid) or {})
        entry["package"] = pkg
        platforms(data)[pid] = entry
    elif mode == "remove":
        if len(sys.argv) != 4:
            print("usage: <local.yaml> remove <id>", file=sys.stderr)
            return 2
        data.get("platforms", {}).pop(sys.argv[3], None)
        if not data.get("platforms"):
            data.pop("platforms", None)
    elif mode == "merge":
        if len(sys.argv) != 4:
            print("usage: <local.yaml> merge <json>", file=sys.stderr)
            return 2
        merged = json.loads(sys.argv[3])
        for pid, pcfg in merged.items():
            entry = dict(platforms(data).get(pid) or {})
            entry.update(pcfg or {})
            platforms(data)[pid] = entry
    else:
        print(f"unknown mode: {mode}", file=sys.stderr)
        return 2

    save(path, data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
