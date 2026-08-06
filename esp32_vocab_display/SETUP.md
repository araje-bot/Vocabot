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
cd esp32_vocab_display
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

## Arduino IDE (legacy)

## 1. Install Arduino IDE
Download from arduino.cc if not already installed.

## 2. Add ESP32 board support
Arduino IDE → Settings → "Additional Boards Manager URLs" → add:
`https://raw.githubusercontent.com/espressif/arduino-esp32/gh-pages/package_esp32_index.json`
Then Tools → Board → Boards Manager → search "esp32" → install the one by Espressif.

## 3. Install libraries
Tools → Manage Libraries → install:
- `TFT_eSPI` (by Bodmer)
- `XPT2046_Touchscreen` (by Paul Stoffregen)

## 4. Configure TFT_eSPI for this exact board
Copy `User_Setup.h` (in this folder) to:
`<Arduino sketchbook location>/libraries/TFT_eSPI/User_Setup.h`
— overwriting the default one TFT_eSPI ships with. (Find your sketchbook location: Arduino IDE → Settings → "Sketchbook location".)

## 5. Fill in your Wi-Fi credentials
Open `esp32_vocab_display.ino`, edit near the top:
```cpp
const char *WIFI_SSID = "FILL_ME_IN";
const char *WIFI_PASSWORD = "FILL_ME_IN";
```
Use whatever network the Pi is currently on (check with me if unsure — it changes as we've been moving between networks).

## 6. Select the board and port
Tools → Board → ESP32 Arduino → "ESP32 Dev Module"
Tools → Port → select the USB-C serial port that appears once the board is plugged in.

## 7. Upload
Click Upload (→). Some CYD boards need you to hold the "BOOT" button while it starts uploading — if it hangs at "Connecting...", try that.

## 8. Check the Serial Monitor
Tools → Serial Monitor, 115200 baud — you should see it connect to Wi-Fi and print its IP. The screen should show "connected. waiting for pi..." then start showing whatever the Pi's `/display_state` endpoint returns.

---

**If the screen is blank or garbled**: rotation might be off — try changing `tft.setRotation(1)` to `0`, `2`, or `3` near the top of `setup()`.

**If text is upside down but otherwise fine**: same fix, try rotation `3` instead of `1`.

**If colors look inverted/wrong**: flip `TFT_RGB_ORDER` in `User_Setup.h` from `TFT_BGR` to `TFT_RGB`.
