#!/usr/bin/env bash
# Make the Raspberry Pi a Wi-Fi access point so the dashboard can be opened from a phone or tablet
# (http://192.168.4.1:8080).  Needs NetworkManager (default on Raspberry Pi OS Bookworm/Trixie).
# Run in development mode, BEFORE enabling appliance mode (the profile is stored in /etc).
#     setup-wifi-ap.sh "VOR-Fix" "a-password-with-8-or-more-characters"
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }
SSID="${1:?usage: $0 SSID PASSWORD}"
PASS="${2:?usage: $0 SSID PASSWORD}"
[ "${#PASS}" -ge 8 ] || { echo "the WPA2 password needs at least 8 characters"; exit 1; }
command -v nmcli >/dev/null || { echo "nmcli not found: NetworkManager is required"; exit 1; }
nmcli connection delete vornav-ap 2>/dev/null || true
nmcli connection add type wifi ifname wlan0 con-name vornav-ap autoconnect yes ssid "$SSID" \
    802-11-wireless.mode ap 802-11-wireless.band bg ipv4.method shared ipv4.addresses 192.168.4.1/24 \
    wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$PASS" connection.autoconnect-priority 100
echo "access point profile 'vornav-ap' created. It starts at the next boot (or: nmcli connection up vornav-ap)."
