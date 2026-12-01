#!/usr/bin/env bash
# In appliance mode the boot partition (which holds the navigation database) is read-only.
# This makes it writable for a short maintenance job, or read-only again.
#     maintenance.sh rw | ro
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }
MNT="${VORNAV_MOUNT:-/boot/firmware}"
mountpoint -q "$MNT" || { echo "$MNT is not a mount point (set VORNAV_MOUNT)"; exit 1; }
case "${1:-}" in
    rw) mount -o remount,rw "$MNT" && echo "$MNT is writable: finish quickly and run '$0 ro'" ;;
    ro) sync && mount -o remount,ro "$MNT" && echo "$MNT is read-only" ;;
    *) echo "usage: $0 rw|ro"; exit 2 ;;
esac
