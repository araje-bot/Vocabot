#!/usr/bin/env bash
# Escape hatch for the vocab-ap fallback trap.
#
# NetworkManager has no built-in way to notice "my preferred network is
# back, I should switch off this self-hosted hotspot" -- once
# wifi_fallback.sh activates vocab-ap, wlan0 just stays there indefinitely
# even if Akash-2G becomes joinable again a minute later. Confirmed via a
# real incident: the Pi sat isolated on its own hotspot for ~44 minutes
# with Akash-2G fully available the whole time, only recovering once WiFi
# was manually toggled off/on via HDMI+keyboard to force NetworkManager to
# re-evaluate from scratch.
#
# Run periodically via systemd timer (vocab-wifi-recover.timer). If wlan0
# is currently on vocab-ap, try switching to Akash-2G; if that network
# isn't actually joinable, this is a harmless no-op and vocab-ap keeps
# running. If wlan0 is already on Akash-2G (the normal case), this exits
# immediately without touching anything.

set -u

active=$(nmcli -t -f NAME,DEVICE con show --active | grep ':wlan0$' | cut -d: -f1)

if [[ "$active" != "vocab-ap" ]]; then
    exit 0  # already on Akash-2G (or something else) -- nothing to do
fi

logger -t vocab-robot "on vocab-ap fallback, checking if Akash-2G is back"

if nmcli con up Akash-2G >/dev/null 2>&1; then
    logger -t vocab-robot "Akash-2G reachable -- switched back, dropped vocab-ap"
else
    logger -t vocab-robot "Akash-2G still not joinable, staying on vocab-ap"
fi
