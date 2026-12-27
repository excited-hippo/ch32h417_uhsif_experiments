#!/bin/bash
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Excited hippo
# flash.sh <example> [v3f|v5f]
#   Flashes the build of <example> (name or path, as for build.sh) with a WCH-LinkE (both cores by default),
#   with retries.
#   Note: firmware that enables USB HS shares PB8/PB9 with the debug pins; if connecting fails, hold the
#   board in reset while starting, or power-cycle it.
set -e
REPO="$(cd "$(dirname "$0")" && pwd)"
. "$REPO/cmake/find_example.sh"
EX="$1"; WHICH="${2:-both}"
[ -n "$EX" ] || { echo "Usage: $0 <example> [v3f|v5f]"; list_examples; exit 1; }
find_example "$EX"
[ -n "$WCH_TOOLCHAIN" ] || [ ! -f "$REPO/.MRS_PATH" ] || . "$REPO/.MRS_PATH"   # see README: Quick start
[ -n "$WCH_TOOLCHAIN" ] || { echo "ERROR: set WCH_TOOLCHAIN or write it to .MRS_PATH (see README)"; exit 1; }
OCD_DIR="$WCH_TOOLCHAIN/OpenOCD/OpenOCD/bin"
B="$EX_BUILD"; N="$EX_FILE"
[ -d "$B" ] || { echo "ERROR: ${B#"$REPO/"} not found: ./build.sh $EX first"; exit 1; }

flash_hex() {   # flash_hex <file>: up to 4 tries, success = "Verified OK"
    local f="$1" i out
    [ -f "$f" ] || { echo "ERROR: $f not found"; exit 1; }
    for i in 1 2 3 4; do
        echo "==> $(basename "$f") (try $i)"
        out=$(cd "$OCD_DIR" && timeout 90 ./openocd -f wch-dual-core.cfg -c page_erase -c init -c reset -c halt \
              -c "program \"$f\" verify reset exit" 2>&1) || true
        if echo "$out" | grep -q "Verified OK"; then echo "    verified"; return 0; fi
        echo "$out" | grep -E "Error|failed" | head -3 | sed 's/^/    /'
        sleep 1
    done
    echo "ERROR: flashing $(basename "$f") failed (WCH-LinkE connected?)"; exit 1
}

case "$WHICH" in
    both)    flash_hex "$B/${N}_V3F.hex"; flash_hex "$B/${N}_V5F.hex" ;;
    v3f|V3F) flash_hex "$B/${N}_V3F.hex" ;;
    v5f|V5F) flash_hex "$B/${N}_V5F.hex" ;;
    *)       echo "ERROR: unknown target '$WHICH' (v3f, v5f)"; exit 1 ;;
esac
echo "==> Flash complete"
