# Flashing the ESP32 display

The CYD is **not** wired to the Pi for display data — only Wi-Fi for runtime.
For **initial firmware** (or if OTA is not yet installed), use **GPIO serial**
from the Pi, or USB from a laptop if available.

## Wiring for Pi GPIO serial flash (3 wires)

| ESP32 | Raspberry Pi | Physical pin |
|-------|--------------|--------------|
| **TX** | RX (GPIO15) | **10** |
| **RX** | TX (GPIO14) | **8** |
| **GND** | GND | **6** |

Power the ESP32 separately (its own USB/5V). Do **not** use Pi pins 2/4 if they
are already used.

### Pi serial setup (once)

```bash
sudo raspi-config
# Interface Options → Serial Port → login shell: No, hardware serial: Yes
sudo reboot
```

After reboot the port is usually `/dev/serial0`.

### Flash from your Mac via the Pi

Build on Mac, copy to Pi, flash over GPIO serial:

```bash
cd display-firmware
./deploy_firmware.sh
```

When prompted, put the CYD in boot mode: **hold BOOT → tap RESET → release BOOT**.

On the Pi directly:

```bash
pip3 install --user esptool
bash ~/esp32_flash/flash_from_pi.sh ~/esp32_flash
```

## Wi-Fi OTA (after OTA-capable firmware is installed once)

No USB or GPIO needed for updates:

```bash
pio run -e cyd_vocab_ota -t upload
```

Target hostname: `esp32-vocab-display.local` (same Wi-Fi as the Pi).

---

## USB flash from laptop (optional)

If the board is temporarily on USB-C:

```bash
pio run -e cyd_vocab -t upload
```

Set `upload_port` in `platformio.ini` after `ls /dev/cu.usbserial*`.

---

**If the screen is blank or garbled**: rotation might be off — try changing `tft.setRotation(3)` in `src/main.cpp`'s `setup()` to `0`, `1`, or `2` (and keep `touch.setRotation()` in sync with it).

**If text is upside down but otherwise fine**: same fix, try a different rotation value.

**If colors look inverted/wrong**: flip `TFT_RGB_ORDER` in `platformio.ini`'s `build_flags` from `TFT_BGR` to `TFT_RGB`.
