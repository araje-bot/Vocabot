/*
  Wi-Fi + Pi settings for the XIAO ESP32S3 -- mic audio streams here over
  WiFi directly to the Pi (separate from the camera's UART link to the
  CYD display, so mic streaming can't disrupt the video feed's timing).
*/
#pragma once

#ifndef WIFI_SSID
#define WIFI_SSID     "Akash-2G"
#endif

#ifndef WIFI_PASSWORD
#define WIFI_PASSWORD "studybuddy"
#endif

#ifndef PI_HOST
#define PI_HOST       "akash.local"
#endif

#ifndef PI_IP_FALLBACK
#define PI_IP_FALLBACK "172.20.10.8"  // current Pi IP on Akash-2G
#endif

#ifndef PI_PORT
#define PI_PORT       5001
#endif
