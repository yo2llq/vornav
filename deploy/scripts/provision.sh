#!/usr/bin/env bash
# Install VOR-Fix on a freshly flashed Raspberry Pi OS Lite (64-bit, trixie or bookworm).
# Run once as root, with internet access, from a clone of the repository:
#     sudo deploy/scripts/provision.sh
# Afterwards: edit /etc/vornav/vornav.toml, install the navigation database, run vornav-doctor,
# and only then switch to appliance mode (deploy/scripts/appliance-mode.sh enable).
set -euo pipefail

[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PREFIX=/opt/vornav
BOOT=/boot/firmware
[ -d "$BOOT" ] || BOOT=/boot

if findmnt -no OPTIONS / | grep -q 'overlay'; then
    echo "The root filesystem is a read-only overlay. Run: deploy/scripts/appliance-mode.sh disable, reboot, then provision."
    exit 1
fi

echo "== packages"
apt-get update
apt-get install -y --no-install-recommends python3 python3-venv python3-pip python3-dev \
    rtl-sdr librtlsdr0 i2c-tools usbutils libzmq5 ca-certificates
apt-get install -y util-linux-extra 2>/dev/null || true   # hwclock lives here on newer releases
command -v hwclock >/dev/null || echo "WARNING: hwclock not found: install the package that provides it (util-linux / util-linux-extra)"

echo "== clock: the DS3231 and the G3X are the references, not fake-hwclock or NTP"
apt-get purge -y fake-hwclock 2>/dev/null || true
systemctl disable --now systemd-timesyncd 2>/dev/null || true

echo "== service user"
id vornav >/dev/null 2>&1 || useradd --system --home-dir /var/lib/vornav --shell /usr/sbin/nologin vornav
usermod -aG dialout,plugdev vornav
getent group i2c >/dev/null && usermod -aG i2c vornav || true

echo "== python environment in $PREFIX"
python3 -m venv "$PREFIX/venv"
"$PREFIX/venv/bin/pip" install --no-cache-dir --upgrade pip
"$PREFIX/venv/bin/pip" install --no-cache-dir "$REPO[sdr,web]"

echo "== command-line tools on the PATH"
for t in vornav-doctor vornav-measure vornav-units vornav-bench vornav-check-config vornav-build-navdb vornav-dev; do
    ln -sf "$PREFIX/venv/bin/$t" "/usr/local/bin/$t"
done

echo "== configuration"
install -d -m 755 /etc/vornav
[ -f /etc/vornav/vornav.toml ] || install -m 644 "$REPO/config/vornav.toml" /etc/vornav/vornav.toml
install -d -o vornav -g vornav -m 755 /var/lib/vornav
install -d -m 755 "$BOOT/vornav"   # navigation database (boot partition: read-only in appliance mode)

echo "== system files"
install -m 644 "$REPO"/deploy/systemd/*.service "$REPO"/deploy/systemd/vornav.target /etc/systemd/system/
install -m 644 "$REPO/deploy/udev/99-vornav.rules" /etc/udev/rules.d/
install -m 644 "$REPO/deploy/modprobe/blacklist-rtl-dvb.conf" /etc/modprobe.d/
install -m 644 "$REPO/deploy/tmpfiles.d/vornav.conf" /etc/tmpfiles.d/
install -d /etc/systemd/journald.conf.d /etc/systemd/system.conf.d
install -m 644 "$REPO/deploy/journald.conf.d/vornav-volatile.conf" /etc/systemd/journald.conf.d/
install -m 644 "$REPO/deploy/system.conf.d/vornav-watchdog.conf" /etc/systemd/system.conf.d/
install -m 755 "$REPO"/deploy/scripts/{appliance-mode,maintenance,install-navdb,setup-wifi-ap}.sh /usr/local/sbin/
systemd-tmpfiles --create
udevadm control --reload-rules && udevadm trigger
systemctl daemon-reload

echo "== boot configuration ($BOOT/config.txt)"
if ! grep -q '# BEGIN vornav' "$BOOT/config.txt"; then
    { echo '# BEGIN vornav'; grep -v '^#.*Lines to append' "$REPO/deploy/boot/config.txt.vornav"; echo '# END vornav'; } >> "$BOOT/config.txt"
    echo "added the DS3231 overlay (reboot needed)"
fi

cat <<MSG

Done.  Next steps (see docs/setup.md):
  1. reboot, then  vornav-doctor            (hardware and software checks)
  2. edit /etc/vornav/vornav.toml           (serial port, aux input, ...)
  3. install the navigation database        (install-navdb.sh /path/to/navdb.sqlite)
  4. enable the services                    (sudo vornav-units enable --now)
  5. flight-test on the ground, then        appliance-mode.sh enable   and reboot
MSG
