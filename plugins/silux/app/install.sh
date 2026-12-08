#!/bin/bash
# Installs the latest Silux release in /opt/silux: the AppImage, checked
# against the SHA256SUMS of the release and extracted, so it runs without FUSE.
#   (no argument)  install it, or update it to the latest release
#   --uninstall    remove it
set -euo pipefail

BASE=/opt/silux
RELEASE="https://github.com/rcv11x/silux/releases/latest/download"

if [[ ${1:-} == "--uninstall" ]]; then
    rm -rf "$BASE"
    echo "Silux removed."
    exit 0
fi
[[ -z ${1:-} ]] || { echo "Unknown option: $1" >&2; exit 2; }

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
cd "$work"
echo "» Downloading the latest Silux release"
curl -fsSL -o silux-x86_64.AppImage "$RELEASE/silux-x86_64.AppImage"
curl -fsSL -o SHA256SUMS "$RELEASE/SHA256SUMS"
grep ' silux-x86_64.AppImage$' SHA256SUMS | sha256sum -c -
echo "» Extracting it"
chmod +x silux-x86_64.AppImage
./silux-x86_64.AppImage --appimage-extract >/dev/null
rm -rf "$BASE.new"
mv squashfs-root "$BASE.new"
rm -rf "$BASE"
mv "$BASE.new" "$BASE"
echo "» Checking it"
HOME="$work" XDG_CACHE_HOME="$work" XDG_CONFIG_HOME="$work" timeout 60 "$BASE/AppRun" --json > "$work/check.json"
python3 -c 'import json, sys; json.load(open(sys.argv[1]))' "$work/check.json"
echo "Silux is installed in $BASE. Its blocks appear in the Hardware page after the first reading, within two minutes."
