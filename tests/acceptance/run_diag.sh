#!/usr/bin/env bash
# Run the media-registration diagnostic (T15-diag) only.
# Separate from `make acceptance` — the diagnostic is slow and not needed
# on every run. Run as: sudo make acceptance-diag
set -euo pipefail

[ "$(id -u)" = "0" ] || { echo "ERROR: must run as root"; exit 1; }

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
bash "$SCRIPT_DIR/T15diag_media_methods.sh"
