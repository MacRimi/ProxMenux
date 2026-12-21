#!/bin/sh
# Run by the lxc.hook.mount of an OCI container, inside its network and before
# its application starts. Proxmox asks the DHCP address of a host-managed
# interface only once the application runs, and one that needs its address to
# start (to listen on it, or to read it) stops without it. The address is
# asked here first, the same way, and this client ends: the one Proxmox starts
# right after keeps the lease. Nothing here stops the container from starting.
case "$1" in
  ''|*[!0-9]*) exit 0 ;;
esac
note="/var/lib/lxc/$1/hook/proxmenux-dhcp4-before-start"
client=/sbin/dhclient
script=/usr/share/lxc/hooks/dhclient-script
test -r "$note" && test -x "$client" && test -r "$script" || exit 0
work=$(mktemp -d /tmp/proxmenux-dhcp.XXXXXX) || exit 0
while IFS= read -r name; do
  case "$name" in
    ''|*[!A-Za-z0-9_.-]*) continue ;;
  esac
  ip -4 -o addr show dev "$name" scope global 2>/dev/null | grep -q inet && continue
  "$client" -d -1 -4 -pf "$work/$name.pid" -lf "$work/$name.leases" \
    -e "ROOTFS=$LXC_ROOTFS_MOUNT" -sf "$script" "$name" >/dev/null 2>&1 &
  pid=$!
  waited=0
  while [ "$waited" -lt 30 ] && kill -0 "$pid" 2>/dev/null; do
    ip -4 -o addr show dev "$name" scope global 2>/dev/null | grep -q inet && break
    sleep 0.5
    waited=$((waited + 1))
  done
  # Ended without releasing the lease: the address stays on the interface.
  kill "$pid" 2>/dev/null
  wait "$pid" 2>/dev/null
done < "$note"
rm -rf "$work"
exit 0
