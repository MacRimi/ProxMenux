#!/bin/bash

# ==========================================================
# ProxMenux - Offline installation
# ==========================================================
# Author      : jcastro
# GitHub      : github.com/jcastro
# Maintainer  : MacRimi
# Copyright   : (c) 2026 MacRimi & contributors
# License     : (GPL-3.0) (https://github.com/MacRimi/ProxMenux/blob/main/LICENSE)
# Version     : 1.0
# Last Updated: 28/12/2026
# ==========================================================
# Description:
# Build a Debian transfer package from the committed checkout.
# Requires Git and dpkg-deb. The package does not start services.
# ==========================================================
set -euo pipefail
umask 022
cd -- "$(dirname -- "$0")/.."
commit=$(git rev-parse --verify HEAD)
version=$(git show "$commit:version.txt")
[[ $version =~ ^[0-9]+(\.[0-9]+)+$ ]] || { echo "Invalid version.txt" >&2; exit 1; }
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
kit="$stage/usr/share/proxmenux-offline"
mkdir -p "$stage/DEBIAN" "$kit"
git archive "$commit" -- LICENSE menu version.txt beta_version.txt install_proxmenux{,_beta}.sh \
    scripts oci lang plugins AppImage/scripts/appimage_arch.sh \
    'AppImage/ProxMenux-*.AppImage' 'AppImage/ProxMenux-*.AppImage.sha256' | tar -xf - -C "$kit"
(cd "$kit/AppImage" && sha256sum -c ProxMenux-Monitor{,-aarch64}.AppImage.sha256)
printf '%s\n' "$commit" > "$kit/REVISION"
cat > "$stage/DEBIAN/control" <<CONTROL
Package: proxmenux-offline
Version: $version+$(git show -s --format=%ct "$commit").g${commit:0:12}
Architecture: all
Maintainer: Local builder <root@localhost>
Depends: bash, curl, dialog, git, jq, python3, whiptail
Description: ProxMenux local installation files for amd64 and arm64
 Run the installer explicitly from /usr/share/proxmenux-offline.
 Removing this package removes only the installation files.
CONTROL
dpkg-deb --root-owner-group -Zgzip -z1 --build "$stage" .
