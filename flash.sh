#!/bin/bash
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Excited hippo
# flash.sh <example> [v3f|v5f]
#   Flashes the build of <example> (name or path, as for build.sh) with a WCH-LinkE, both cores by default.
#
#   Both cores are written in this order: erase the whole chip and write the V5F, then write the V3F.
#   The V3F boots first and wakes the V5F, so while the V3F flash is empty no firmware runs, and nothing can
#   switch SWD off between the two steps.
#
#   Each step is retried up to FLASH_TRIES times (default 30). If the firmware on the chip switches SWD off
#   (e.g. it uses USB HS, which shares PB8/PB9 with the debug pins), press reset while it retries.
set -e
REPO="$(cd "$(dirname "$0")" && pwd)"
. "$REPO/cmake/find_example.sh"

EX="$1"
WHICH="${2:-both}"
TRIES="${FLASH_TRIES:-30}"

[ -n "$EX" ] || { echo "Usage: $0 <example> [v3f|v5f]"; list_examples; exit 1; }
find_example "$EX"

# toolchain: WCH_TOOLCHAIN from the environment, else from .MRS_PATH (see README: Quick start)
[ -n "$WCH_TOOLCHAIN" ] || [ ! -f "$REPO/.MRS_PATH" ] || . "$REPO/.MRS_PATH"
[ -n "$WCH_TOOLCHAIN" ] || { echo "ERROR: set WCH_TOOLCHAIN or write it to .MRS_PATH (see README)"; exit 1; }
OPENOCD_DIR="$WCH_TOOLCHAIN/OpenOCD/OpenOCD/bin"

[ -d "$EX_BUILD" ] || { echo "ERROR: ${EX_BUILD#"$REPO/"} not found: ./build.sh $EX first"; exit 1; }
V3F_HEX="$EX_BUILD/${EX_FILE}_V3F.hex"
V5F_HEX="$EX_BUILD/${EX_FILE}_V5F.hex"

# run_openocd <hex> <erase>: one attempt; erase = "all" (whole chip) or "pages" (only the pages written)
run_openocd() {
    local hex="$1" erase_opt=(-c page_erase)
    [ "$2" = all ] && erase_opt=()
    cd "$OPENOCD_DIR" && timeout 90 ./openocd -f wch-dual-core.cfg "${erase_opt[@]}" \
        -c init -c reset -c halt -c "program \"$hex\" verify reset exit" 2>&1
}

# flash_hex <hex> <erase>: retry until "Verified OK"
flash_hex() {
    local hex="$1" erase="$2" try out
    [ -f "$hex" ] || { echo "ERROR: $hex not found"; exit 1; }

    echo "==> $(basename "$hex") (erase $erase; up to $TRIES tries, reset the board if it cannot connect)"
    for try in $(seq "$TRIES"); do
        out="$(run_openocd "$hex" "$erase")" || true
        if echo "$out" | grep -q "Verified OK"; then
            echo "    verified (try $try)"
            return 0
        fi
        echo "    try $try: $(echo "$out" | grep -m1 -E "Error|failed" | sed 's/^ *//')"
        sleep 0.5
    done

    echo "ERROR: flashing $(basename "$hex") failed: WCH-LinkE connected? Reset the board while it retries,"
    echo "       or power-cycle it."
    exit 1
}

case "$WHICH" in
    both)
        flash_hex "$V5F_HEX" all
        flash_hex "$V3F_HEX" pages
        ;;
    v3f|V3F) flash_hex "$V3F_HEX" pages ;;
    v5f|V5F) flash_hex "$V5F_HEX" pages ;;
    *)       echo "ERROR: unknown target '$WHICH' (v3f, v5f)"; exit 1 ;;
esac
echo "==> Flash complete"
