#!/usr/bin/env bash
# Test that mask_auth masks Bearer tokens (point 3: token masking).
set -euo pipefail

source "$(cd "$(dirname "$0")/acceptance" && pwd)/common.sh"

# A fake bearer value (not a real credential) to verify masking.
FAKE_BEARER="SUPER_SECRET_VALUE_123"

OUT=$(mask_auth "-H Authorization: Bearer $FAKE_BEARER -d data")
if printf '%s' "$OUT" | grep -q "$FAKE_BEARER"; then
    echo "FAIL: token leaked in mask_auth output: $OUT" >&2
    exit 1
fi
if ! printf '%s' "$OUT" | grep -q "Bearer \*\*\*"; then
    echo "FAIL: token not masked: $OUT" >&2
    exit 1
fi

# Multiple tokens in one string are all masked.
OUT2=$(mask_auth "Bearer $FAKE_BEARER and Bearer ANOTHER456")
if printf '%s' "$OUT2" | grep -qE "$FAKE_BEARER|ANOTHER456"; then
    echo "FAIL: token leaked: $OUT2" >&2
    exit 1
fi

echo "PASS: mask_auth masks Bearer tokens"
