#!/bin/bash
# ==========================================================
# ProxMenux - Keeps the Log2RAM folder from filling up
# ==========================================================
# Past 85% of its size, the logs in RAM are rotated and the ones just rotated
# are compressed at once, then everything is written to disk. Rules with
# delaycompress, such as the one of pveproxy, would otherwise leave the largest
# log uncompressed until the next day. No log is emptied.
#
# A rotation that leaves the folder past 85% shows that what fills it is not a
# log that rotates: rotating again would only shorten the history of every log.
# The next rotation then waits until the folder grows by another 5%.
#
# PMX_L2R_WATCH_PATH, _STATE and _LOCK replace commands and paths, for tests.
# ==========================================================

PATH="${PMX_L2R_WATCH_PATH:+$PMX_L2R_WATCH_PATH:}/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
LIMIT=85
GROWTH=5
STATE="${PMX_L2R_WATCH_STATE:-/run/proxmenux-log2ram-watch.state}"
LOCK="${PMX_L2R_WATCH_LOCK:-/run/proxmenux-log2ram-watch.lock}"

used_percent() {
    df --output=pcent /var/log 2>/dev/null | tail -1 | tr -dc '0-9'
}

mountpoint -q /var/log || exit 0
exec 9>"$LOCK" || exit 0
flock -n 9 || exit 0

used="$(used_percent)"
if [ "${used:-0}" -lt "$LIMIT" ]; then
    rm -f "$STATE"
    exit 0
fi
left="$(tr -dc '0-9' < "$STATE" 2>/dev/null)"
if [ -n "$left" ] && [ "$used" -lt $((left + GROWTH)) ]; then
    exit 0
fi
# The daily rotation of the system is already freeing what it can.
systemctl is-active --quiet logrotate.service && exit 0

# Waiting for the state file keeps both rotations from failing each other.
wait_lock=()
logrotate --help 2>&1 | grep -q -- '--wait-for-state-lock' && wait_lock=(--wait-for-state-lock)
logrotate -f "${wait_lock[@]}" /etc/logrotate.conf >/dev/null 2>&1 || true
find /var/log -xdev -type f -name '*.1' -exec gzip -9 -- {} + 2>/dev/null || true
systemctl reload log2ram >/dev/null 2>&1 || true

used="$(used_percent)"
if [ "${used:-0}" -ge "$LIMIT" ]; then
    printf '%s\n' "$used" > "$STATE"
else
    rm -f "$STATE"
fi
