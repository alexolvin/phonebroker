#!/usr/bin/env python3
"""Gate: `make install` / `make platform` (build_broker_yaml.sh) must apply the
local config into the deployed broker.yaml without losing owner data. PBU6 + PB-NL5.

Asserts two things, in one throwaway build:

1. (PBU6) `dev.allowed_clients` from the local config survives into the produced
   file — the mechanism that keeps a real client (e.g. 'client_b') across
   `sudo make install`.

2. (PB-NL5) `platforms` from the local config are carried into the produced file:
   - an OWNER-ONLY platform (absent from the repo config) must appear — this is
     the 2026-12-03 aukro_cz regression (owner platforms added by `make platform`
     were silently dropped because the merge only preserved packages for
     platforms already present in the repo config);
   - a REPO platform overridden locally must keep its repo keywords/limits AND
     pick up the local package (local wins per-key, not whole-entry).

Builds a throwaway broker.yaml from the repo defaults + a synthetic local config
and asserts the produced file matches.
"""
import pathlib
import subprocess
import sys
import tempfile

import yaml

REPO = pathlib.Path(__file__).resolve().parent.parent
BUILD = REPO / "scripts" / "build_broker_yaml.sh"
REPO_BROKER = REPO / "config" / "broker.yaml"

EXPECTED_ALLOWED = ["client_b", "extra_check"]
OWNER_PLATFORM = "owner_only_platform"          # absent from the repo config
OWNER_PACKAGE = "com.example.owner"
REPO_PLATFORM = "vinted"                         # present in the repo config
REPO_PACKAGE = "com.vinted.app"


def main() -> int:
    local_cfg = {
        "dev": {"allowed_clients": EXPECTED_ALLOWED},
        "platforms": {
            OWNER_PLATFORM: {"package": OWNER_PACKAGE},
            REPO_PLATFORM: {"package": REPO_PACKAGE},
        },
    }
    with tempfile.TemporaryDirectory() as td:
        d = pathlib.Path(td)
        local = d / "local.yaml"
        local.write_text(yaml.dump(local_cfg))
        out = d / "out.yaml"
        r = subprocess.run(
            ["bash", str(BUILD), str(REPO_BROKER), str(local), str(out), ""],
            capture_output=True, text=True)
        if r.returncode != 0:
            print(f"build_broker_yaml.sh failed (rc={r.returncode}):\n{r.stdout}\n{r.stderr}",
                  file=sys.stderr)
            return 1
        produced = yaml.safe_load(out.read_text()) or {}
        platforms = produced.get("platforms") or {}

        # 1. (PBU6) dev.allowed_clients survives.
        got_allowed = (produced.get("dev") or {}).get("allowed_clients")
        print(f"  local dev.allowed_clients   = {EXPECTED_ALLOWED}")
        print(f"  produced dev.allowed_clients = {got_allowed}")
        if got_allowed != EXPECTED_ALLOWED:
            print("FAIL: `make install` lost/overwrote local dev.allowed_clients", file=sys.stderr)
            return 1

        # 2a. (PB-NL5) owner-only platform (absent from repo) is carried through.
        owner = platforms.get(OWNER_PLATFORM) or {}
        print(f"  produced platforms.{OWNER_PLATFORM} = {owner}")
        if owner.get("package") != OWNER_PACKAGE:
            print(f"FAIL: owner-only platform '{OWNER_PLATFORM}' dropped/changed "
                  f"(got {owner.get('package')!r}, want {OWNER_PACKAGE!r})", file=sys.stderr)
            return 1

        # 2b. (PB-NL5) repo platform: local package wins, repo keywords/limits kept.
        repo = platforms.get(REPO_PLATFORM) or {}
        print(f"  produced platforms.{REPO_PLATFORM} = {repo}")
        if repo.get("package") != REPO_PACKAGE:
            print(f"FAIL: local package override lost for '{REPO_PLATFORM}' "
                  f"(got {repo.get('package')!r}, want {REPO_PACKAGE!r})", file=sys.stderr)
            return 1
        if repo.get("keywords") != ["vinted"]:
            print(f"FAIL: repo keywords clobbered for '{REPO_PLATFORM}' "
                  f"(got {repo.get('keywords')!r}, want ['vinted'])", file=sys.stderr)
            return 1

        print("build_broker_yaml check passed: local dev.allowed_clients + platforms "
              "(owner-only + repo override) applied to deployed broker.yaml")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
