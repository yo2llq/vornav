# Appliance mode (read-only root filesystem)

Flight use must survive power being cut at any moment. In appliance mode nothing is written to the
SD card while the system runs:

| Part | In appliance mode |
|---|---|
| Root filesystem `/` | **overlay**: the SD card is the read-only lower layer, all writes go to RAM and vanish at reboot (`raspi-config` *Overlay File System*). |
| Boot partition `/boot/firmware` | **read-only** (`raspi-config` *boot partition read-only*). It also holds the navigation database. |
| Logs | RAM only (`journald` `Storage=volatile`, 20 MB). |
| Bus sockets | `/run/vornav` (tmpfs). |
| Clock | no `fake-hwclock` file; the DS3231 and the G3X supply the time. |
| Watchdog | the BCM2835 hardware watchdog reboots a hung system (about 30 s to be flying again). |

Nothing important is lost by "losing" RAM contents: configuration and database are on the SD card,
and the system has no state that must survive a reboot.

## Switching modes

```
sudo appliance-mode.sh status     # what mode am I in?
sudo appliance-mode.sh enable     # then reboot: appliance mode
sudo appliance-mode.sh disable    # then reboot: development mode (writable)
```

`appliance-mode.sh` wraps `raspi-config nonint enable_overlayfs` / `enable_bootro` and refuses to
run if this `raspi-config` lacks those functions (they exist in current Raspberry Pi OS; this was
written against documentation and could not be run in the development sandbox — check
`appliance-mode.sh status` after the first reboot).

**Everything that changes the system happens in development mode**: package installs, editing
`/etc/vornav/vornav.toml`, enabling services, Wi-Fi profiles, `config.txt`. In appliance mode such
edits last only until the next reboot.

## Updating the navigation database in appliance mode

```
scp navdb.sqlite pi@vornav:/tmp/
ssh pi@vornav sudo install-navdb.sh /tmp/navdb.sqlite
```

The script validates the file, remounts the boot partition read-write for a moment, replaces the
database atomically (write to `.new`, `sync`, rename), remounts read-only and restarts `vornav-navdb`.
A power cut during the copy leaves the old database in place.

Changing the configuration requires development mode (or `maintenance.sh`, which only remounts the boot partition).

## Recovery

* **Wrong configuration, services fail:** each module reports `config error` in the journal; boot a
  development-mode SD card or put the card in a PC: the configuration is `/etc/vornav/vornav.toml` in the root filesystem (ext4).
* **Cannot reach the dashboard:** connect a keyboard/monitor or Ethernet; `journalctl -u 'vornav-*'` shows why.
* **Corrupted card:** re-flash and re-run `provision.sh`; the only state is the configuration file and the navigation database.

## Optional: separate state partition

If you later need persistent data (flight recordings, for example), add a small ext4 partition at
the end of the card, mount it `ro` in `/etc/fstab`, and remount `rw` only while writing. It is not needed
for the current feature set, so the image stays a simple two-partition layout.
