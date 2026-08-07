# Desk Companion Robot — Wiring & Connections Reference

Raspberry Pi 4 Model B, BCM (Broadcom) GPIO numbering used throughout (matches
what `gpiozero`/`RPi.GPIO`/existing code in this project already use).

---

## Important: the ESP32 display is NOT wired to the Pi

This is the most common point of confusion, so it's called out first: the
ESP32-2432S032R (3.2", 240x320) is a **separate computer with its own
processor**, not a passive screen. It does not connect to the Pi's GPIO
pins, SPI bus, or any wire at all. The two talk over **Wi-Fi**, both
connected to the same network:

```
Raspberry Pi 4  <---- Wi-Fi (HTTP polling) ---->  ESP32-2432S032R
(mic, ASR, word-check,                            (own screen, own touch,
 feedback logic, Flask                             own Wi-Fi radio --
 server on the Pi)                                 runs display-firmware/src/main.cpp)
```

- Pi runs the Flask app (`robot-brain/vocab_app.py`), which exposes
  `/display_state`, `/touch_next`, and the Learning Mode `/learning/*`
  endpoints the ESP32 polls.
- ESP32 polls `http://<pi-ip-or-hostname>:<port>/display_state` a few times
  a second and renders whatever text comes back using `TFT_eSPI`.
- Touching the ESP32 screen POSTs to `/touch_next` on the Pi.
- **Both devices need their own power** (Pi via USB-C, ESP32 via its own
  USB-C) and both need to be joined to the same Wi-Fi network. There is no
  cable between them.
- See `display-firmware/SETUP.md` for the ESP32-side flashing steps, and
  fill in the Wi-Fi credentials in `display-firmware/include/wifi_config.h`
  before flashing.

Everything below this line is about what genuinely **does** connect to the
Pi's physical pins/ports.

---

## Raspberry Pi 4 Model B — GPIO header reference

```
                 3V3  (1) (2)  5V
      GPIO2/SDA  (3) (4)  5V
      GPIO3/SCL  (5) (6)  GND
         GPIO4  (7) (8)  GPIO14/TXD
                 GND  (9) (10) GPIO15/RXD
        GPIO17 (11) (12) GPIO18
        GPIO27 (13) (14) GND
        GPIO22 (15) (16) GPIO23
                 3V3 (17) (18) GPIO24
   GPIO10/MOSI (19) (20) GND
   GPIO9/MISO (21) (22) GPIO25
   GPIO11/SCLK (23) (24) GPIO8/CE0
                 GND (25) (26) GPIO7/CE1
        (ID_SD)(27) (28) (ID_SC)
         GPIO5 (29) (30) GND
         GPIO6 (31) (32) GPIO12
        GPIO13 (33) (34) GND
        GPIO19 (35) (36) GPIO16
        GPIO26 (37) (38) GPIO20
                 GND (39) (40) GPIO21
```

---

## Currently planned physical connections

### 1. USB microphone
| Pi side | Notes |
|---|---|
| Any USB-A port | No GPIO involved. Plug-and-play via ALSA (`arecord -l` to confirm it's detected). Prefer USB over I2S mics — no device-tree overlay config needed. |

### 2. Speaker / audio output
| Pi side | Notes |
|---|---|
| 3.5mm audio jack, **or** USB speaker, **or** HDMI-connected speaker | Not yet finalized. If a USB speaker is used, no GPIO involved either. |

### 3. Servo motor (SG90-class, rotating head — see `robot_body.scad`)
| Servo wire | Pi pin | Physical pin # |
|---|---|---|
| Signal (orange/yellow) | GPIO18 (hardware PWM0) | Pin 12 |
| VCC (red) | 5V | Pin 2 or 4 |
| GND (brown/black) | GND | Pin 6 (or any GND) |

**Do not power the servo from the Pi's 5V pin under load** if it's a larger
servo drawing more current than the Pi's regulator can supply — use a
separate 5V supply with a shared ground back to the Pi in that case. For a
single SG90-class micro servo this is usually fine directly off the Pi's 5V.

### 4. Optional / future: HC-SR04 ultrasonic sensor (Posture Coach, P1 — presence/distance supplement)
| Sensor pin | Pi pin | Physical pin # | Notes |
|---|---|---|---|
| VCC | 5V | Pin 2 or 4 | |
| GND | GND | Pin 6 (or any GND) | |
| Trig | GPIO23 | Pin 16 | |
| Echo | GPIO24 (via voltage divider) | Pin 18 | **HC-SR04's Echo pin outputs 5V — the Pi's GPIO is 3.3V-only.** Use a voltage divider (e.g. 1kΩ + 2kΩ resistors) or a logic-level shifter between Echo and GPIO24, or you risk damaging the GPIO pin. |

### 5. Not yet sourced: camera module (Posture Coach, P1)
Raspberry Pi Camera Module connects via the dedicated **CSI ribbon cable
port** (not GPIO pins) — the flat connector next to the HDMI ports. A USB
webcam would use a USB-A port instead, no GPIO/CSI involved.

---

## Retired: the old round display (GC9A01A) wiring

No longer in use (replaced by the ESP32 satellite display above) — kept
here only for reference in case of rollback:

| Display pin | Pi pin | Physical pin # |
|---|---|---|
| VCC | 3V3 | Pin 1 |
| GND | GND | Pin 6 |
| SCL (SPI clock) | GPIO11 (SCLK) | Pin 23 |
| SDA (SPI MOSI) | GPIO10 (MOSI) | Pin 19 |
| DC | GPIO25 | Pin 22 |
| CS | GPIO8 (CE0) | Pin 24 |
| RST | GPIO27 | Pin 13 |
