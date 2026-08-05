#!/usr/bin/env bash
# Offline fallback: if the Pi hasn't joined any known Wi-Fi shortly after
# boot (e.g. the robot is somewhere with no router), become a hotspot so
# the ESP32 display can still connect.
#
#   SSID: VocabRobot   password: vocabrobot   Pi address: 10.42.0.1
#
# Installed as systemd unit vocab-wifi-fallback.service.

set -u

# Give NetworkManager time to scan and join the home network first.
for _ in $(seq 1 15); do
    if nmcli -t -f DEVICE,STATE device | grep -q "^wlan0:connected"; then
        exit 0  # normal Wi-Fi is up — nothing to do
    fi
    sleep 5
done

logger -t vocab-robot "no Wi-Fi after 75s - starting VocabRobot hotspot"
nmcli con up vocab-ap
