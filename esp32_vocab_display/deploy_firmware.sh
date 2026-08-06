#!/usr/bin/env bash
# Build on Mac, copy to Pi, flash over GPIO serial (no USB on laptop needed).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PIO="${HOME}/.platformio/penv/bin/pio"
PI_HOST="${PI_HOST:-akash}"
BUILD_DIR="$SCRIPT_DIR/.pio/build/cyd_vocab"

if [[ ! -x "$PIO" ]]; then
  echo "PlatformIO not found at $PIO"
  exit 1
fi

echo "==> Building firmware..."
"$PIO" run -e cyd_vocab -d "$SCRIPT_DIR"

echo "==> Copying to $PI_HOST:~/esp32_flash/ ..."
ssh "$PI_HOST" "mkdir -p ~/esp32_flash"
scp "$BUILD_DIR/bootloader.bin" "$BUILD_DIR/partitions.bin" "$BUILD_DIR/firmware.bin" \
  "$PI_HOST:~/esp32_flash/"
scp "$SCRIPT_DIR/flash_from_pi.sh" "$PI_HOST:~/esp32_flash/"

echo "==> Flashing from Pi over GPIO serial..."
ssh -t "$PI_HOST" "bash ~/esp32_flash/flash_from_pi.sh ~/esp32_flash"

echo ""
echo "After this one-time flash, future updates can use Wi-Fi OTA:"
echo "  $PIO run -e cyd_vocab_ota -t upload -d \"$SCRIPT_DIR\""
