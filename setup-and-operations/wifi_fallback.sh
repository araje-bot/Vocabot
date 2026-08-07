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
#
# Was 75s (15 x 5s) -- confirmed via journalctl on a real boot that this was
# too aggressive: Akash-2G took ~77s to become joinable that time (one
# second past the old deadline), so this fired and switched wlan0 to the
# Pi's own standalone "vocab-ap" hotspot instead. Since the Mac stays on
# Akash-2G, not vocab-ap, that stranded the Pi as unreachable from the
# normal workflow for the better part of an hour, until NetworkManager's
# own background retry (autoconnect-priority=100) eventually switched it
# back on its own. 10 minutes gives real headroom for whatever's actually
# slow -- Pi boot-time power contention or the iPhone hotspot itself not
# being up yet -- before isolating the Pi onto a network nothing else is on.
for _ in $(seq 1 120); do
    if nmcli -t -f DEVICE,STATE device | grep -q "^wlan0:connected"; then
        exit 0  # normal Wi-Fi is up — nothing to do
    fi
    sleep 5
done

logger -t vocab-robot "no Wi-Fi after 600s - starting VocabRobot hotspot"
nmcli con up vocab-ap
