#!/usr/bin/env bash
# Flash ESP32 firmware over GPIO serial FROM the Raspberry Pi.
#
# Wiring (3 wires, ESP32 powered separately — not from Pi pin 2/4):
#   ESP32 TX  →  Pi pin 10 (GPIO15 / RX)
#   ESP32 RX  →  Pi pin 8  (GPIO14 / TX)
#   ESP32 GND →  Pi pin 6  (GND)
#
# Pi setup (once):
#   sudo raspi-config → Interface Options → Serial Port
#     → login shell: No, serial hardware: Yes
#   sudo reboot
#
# Boot mode: hold BOOT on CYD, tap RESET, release BOOT, then run this script.

set -euo pipefail

FLASH_DIR="${1:-$HOME/esp32_flash}"
PORT="${ESP32_SERIAL_PORT:-/dev/serial0}"

for f in bootloader.bin partitions.bin firmware.bin; do
  if [[ ! -f "$FLASH_DIR/$f" ]]; then
    echo "Missing $FLASH_DIR/$f"
    echo "Copy build artifacts from your Mac first (see deploy_firmware.sh)."
    exit 1
  fi
done

if [[ ! -e "$PORT" ]]; then
  for try in /dev/serial0 /dev/ttyAMA0 /dev/ttyS0; do
    if [[ -e "$try" ]]; then PORT="$try"; break; fi
  done
fi

if [[ ! -e "$PORT" ]]; then
  echo "No serial port found for the ESP32 wires."
  echo ""
  echo "On the Pi, turn on the serial port (one-time setup):"
  echo "  sudo raspi-config"
  echo "  → Interface Options → Serial Port"
  echo "  → Login shell over serial: No"
  echo "  → Serial port hardware: Yes"
  echo "  → Finish, then reboot"
  echo ""
  echo "Or run:  sudo raspi-config nonint do_serial 2 && sudo reboot"
  exit 1
fi

if ! command -v esptool.py >/dev/null 2>&1 && ! python3 -m esptool version >/dev/null 2>&1; then
  echo "Install esptool:  pip3 install --user esptool"
  exit 1
fi

ESPTOOL=(python3 -m esptool)
if command -v esptool.py >/dev/null 2>&1; then
  ESPTOOL=(esptool.py)
fi

echo "Port: $PORT"
echo "Put ESP32 in boot mode (BOOT held, tap RESET, release BOOT)."
read -r -p "Press Enter when ready..."

"${ESPTOOL[@]}" --chip esp32 --port "$PORT" --baud 460800 \
  write_flash -z \
  0x1000 "$FLASH_DIR/bootloader.bin" \
  0x8000 "$FLASH_DIR/partitions.bin" \
  0x10000 "$FLASH_DIR/firmware.bin"

echo "Done. Reset the ESP32 (RESET button)."
