/*
  EDIT THIS FILE — Wi-Fi + Pi settings for the CYD display.

  CRITICAL: This ESP32 (WROOM-32) is 2.4 GHz ONLY.
  Do NOT use any 5 GHz-only SSID — it will fail to connect.

  Portable setup: iPhone Personal Hotspot should be named WIFI_SSID
  (default "Akash-2G") with Maximize Compatibility ON (2.4 GHz).
*/
#pragma once

// ---- Preferred network: iPhone hotspot ----
#ifndef WIFI_SSID
#define WIFI_SSID     "Akash-2G"
#endif

#ifndef WIFI_PASSWORD
#define WIFI_PASSWORD "studybuddy"
#endif

// ---- Offline fallback: the Pi's own hotspot ----
// When no phone hotspot is around, the Pi broadcasts this itself
// (see wifi_fallback.sh on the Pi). The Pi is always 10.42.0.1 there.
#ifndef HOTSPOT_SSID
#define HOTSPOT_SSID     "VocabRobot"
#endif

#ifndef HOTSPOT_PASSWORD
#define HOTSPOT_PASSWORD "vocabrobot"
#endif

#ifndef HOTSPOT_PI_IP
#define HOTSPOT_PI_IP    "10.42.0.1"
#endif

// ---- Raspberry Pi vocab server ----
// Firmware resolves "akash" via mDNS after joining Wi-Fi so the Pi IP
// can change (phone hotspot) without reflashing.
#ifndef PI_HOST
#define PI_HOST       "akash.local"
#endif

#ifndef PI_IP_FALLBACK
#define PI_IP_FALLBACK "192.168.8.208"  // only until mDNS finds akash
#endif

#ifndef PI_PORT
#define PI_PORT       5001
#endif
