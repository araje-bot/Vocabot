#!/usr/bin/env bash
# Escape hatch for wlan0 getting stuck off Akash-2G.
#
# NetworkManager doesn't reliably retry on its own once it's stuck. Two
# confirmed failure modes so far, both requiring a manual HDMI+keyboard
# WiFi toggle to recover before this script existed:
#
#   1. wifi_fallback.sh gives up and activates the Pi's own standalone
#      "vocab-ap" hotspot -- NetworkManager then never re-checks whether
#      Akash-2G has come back, it just sits on vocab-ap indefinitely.
#      (Real incident: stuck ~44 minutes with Akash-2G available the
#      whole time.)
#
#   2. Akash-2G was briefly out of range/unavailable when NetworkManager
#      tried it (logged as repeated CTRL-EVENT-ASSOC-REJECT with a null
#      bssid). After a burst of failed attempts it marks the connection
#      "failed" and goes idle for an extended cooldown (~8 minutes
#      observed) before trying again -- wlan0 sits fully disconnected
#      the whole time, NOT on vocab-ap, so the original version of this
#      script (which only checked for "stuck on vocab-ap") never noticed
#      and never helped.
#
# Fix: don't special-case vocab-ap. Just check "is wlan0 on Akash-2G right
# now?" -- if not, for ANY reason, try bringing it up. Harmless no-op if
# Akash-2G genuinely isn't reachable yet (nmcli just fails and we try
# again next run).

set -u

active=$(nmcli -t -f NAME,DEVICE con show --active | grep ':wlan0$' | cut -d: -f1)

if [[ "$active" == "Akash-2G" ]]; then
    exit 0  # normal case -- nothing to do
fi

logger -t vocab-robot "wlan0 not on Akash-2G (state: '${active:-disconnected}'), retrying"

if nmcli con up Akash-2G >/dev/null 2>&1; then
    logger -t vocab-robot "Akash-2G reachable -- connected"
else
    logger -t vocab-robot "Akash-2G still not joinable, will retry next cycle"
fi
