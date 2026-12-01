#!/usr/bin/env bash
# Install a new navigation database atomically (built on a PC with vornav-build-navdb).
#     install-navdb.sh /path/to/navdb.sqlite
# The destination is [nav].db_path of /etc/vornav/vornav.toml (default: the boot partition, which is
# read-only in appliance mode and is remounted writable only while this script runs).
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }
SRC="${1:?usage: $0 navdb.sqlite}"
PY=/opt/vornav/venv/bin/python
DEST="$("$PY" -c 'from vornav.common.config import load_config; print(load_config().nav.db_path)')"
DIR="$(dirname "$DEST")"
MNT="$(findmnt -T "$(dirname "$DIR")" -no TARGET)"

"$PY" - "$SRC" <<'PYEOF'
import sys
from vornav.navdb.store import NavDb
db = NavDb(sys.argv[1]); n = db.count(); meta = db.meta(); db.close()
if n < 1:
    sys.exit("refusing to install an empty database")
print(f"database ok: {n} stations, source {meta.get('source', '?')}, built {meta.get('built_utc', '?')}")
PYEOF

RO=0
if findmnt -no OPTIONS "$MNT" | tr ',' '\n' | grep -qx ro; then
    mount -o remount,rw "$MNT"; RO=1
fi
trap '[ "$RO" = 1 ] && sync && mount -o remount,ro "$MNT"' EXIT
mkdir -p "$DIR"
install -m 644 "$SRC" "$DEST.new"
sync
mv -f "$DEST.new" "$DEST"
sync
systemctl try-restart vornav-navdb.service || true
echo "installed $DEST"
