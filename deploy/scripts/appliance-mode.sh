#!/usr/bin/env bash
# Switch the Raspberry Pi between development mode (writable SD card) and appliance mode
# (root filesystem is a read-only overlay in RAM, boot partition read-only).
#     appliance-mode.sh status | enable | disable      (enable/disable need a reboot)
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }

need() {
    command -v raspi-config >/dev/null || { echo "raspi-config not found (is this Raspberry Pi OS?)"; exit 1; }
    for f in enable_overlayfs disable_overlayfs enable_bootro disable_bootro; do
        grep -q "$f" "$(command -v raspi-config)" || { echo "this raspi-config has no '$f': update Raspberry Pi OS or follow docs/appliance.md by hand"; exit 1; }
    done
}

status() {
    echo "root:   $(findmnt -no FSTYPE,OPTIONS / | cut -c1-90)"
    for m in /boot/firmware /boot; do mountpoint -q "$m" && { echo "boot:   $m $(findmnt -no OPTIONS "$m" | cut -c1-60)"; break; }; done
    findmnt -no OPTIONS / | grep -q overlay && echo "mode:   APPLIANCE (read-only, changes are lost at reboot)" || echo "mode:   DEVELOPMENT (writable)"
}

case "${1:-status}" in
    status) status ;;
    enable)
        need
        [ -f /boot/firmware/vornav/navdb.sqlite ] || echo "WARNING: no navigation database at /boot/firmware/vornav/navdb.sqlite (install-navdb.sh)"
        raspi-config nonint enable_overlayfs
        raspi-config nonint enable_bootro
        echo "Appliance mode will be active after a reboot: sudo reboot" ;;
    disable)
        need
        raspi-config nonint disable_bootro
        raspi-config nonint disable_overlayfs
        echo "Development mode will be active after a reboot: sudo reboot" ;;
    *) echo "usage: $0 status|enable|disable"; exit 2 ;;
esac
