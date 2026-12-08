#!/bin/bash
# Runs the installer of EasyZFS from its repository, so every run uses the
# installer of its latest release. Arguments go to that installer.
set -euo pipefail
url="https://raw.githubusercontent.com/gnacho/easyzfs/main/deploy/install.sh"
script="$(mktemp)"
trap 'rm -f "$script"' EXIT
curl -fsSL "$url" -o "$script"
bash "$script" "$@"
