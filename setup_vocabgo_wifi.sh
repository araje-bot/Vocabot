#!/usr/bin/env bash
# Configure the Pi to join iPhone hotspot "Akash-2G" only (no RSC-2G fallback).
# Run from the Mac once the Pi is reachable again:
#   bash setup_vocabgo_wifi.sh

set -euo pipefail

SSID="Akash-2G"
PASS="studybuddy"
PI_HOST="${PI_HOST:-akash}"

ssh -o BatchMode=yes -o ConnectTimeout=10 "$PI_HOST" bash -s <<EOF
set -euo pipefail
# Remove old phone/router profiles from earlier attempts.
nmcli connection delete "RSC-2G-phone" 2>/dev/null || true
nmcli connection delete "VocabGo" 2>/dev/null || true
# Stop auto-joining the travel router.
if nmcli -t -f NAME connection show | grep -qx "RSC-2G"; then
  sudo nmcli connection modify "RSC-2G" connection.autoconnect no || true
fi

# Upsert Akash-2G (only preferred network).
if nmcli -t -f NAME connection show | grep -qx "$SSID"; then
  sudo nmcli connection modify "$SSID" \
    wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$PASS" \
    connection.autoconnect yes connection.autoconnect-priority 100 \
    802-11-wireless.bssid "" 802-11-wireless.ssid "$SSID"
else
  sudo nmcli connection add type wifi ifname wlan0 con-name "$SSID" ssid "$SSID" \
    wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$PASS" \
    connection.autoconnect yes connection.autoconnect-priority 100
fi

echo "Activating $SSID..."
sudo nmcli connection up "$SSID" || {
  echo "$SSID not in range yet — will auto-join when the hotspot is on."
}
sleep 2
hostname -I
nmcli -t -f NAME,DEVICE connection show --active
EOF
