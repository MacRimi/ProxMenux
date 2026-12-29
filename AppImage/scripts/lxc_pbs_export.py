#!/usr/bin/env python3
# ==========================================================
# ProxMenux - LXC configuration directory export
# ==========================================================
# Author      : Jonatan Castro
# GitHub      : github.com/jcastro
# Maintainer  : MacRimi
# Copyright   : (c) 2026 MacRimi & contributors
# License     : (GPL-3.0) (https://github.com/MacRimi/ProxMenux/blob/main/LICENSE)
# Version     : 1.0
# Last Updated: 29/12/2026
# ==========================================================
# Description:
# Export a small text configuration directory from PBS into a fresh private
# staging directory on PVE for manual review. Never write into a guest.
# ==========================================================

import argparse
from base64 import b64decode
import os
from pathlib import Path
import re
import shutil
import tempfile

import guest_backup_archives as archives
from lxc_files import ProbeError, Unavailable, _editable, _instance, _pbs_read, _pbs_store

NAME = r"[a-zA-Z0-9_][a-zA-Z0-9_.+-]{0,127}"


def export_directory(vmid, volume, path):
    store = _pbs_store(vmid, volume)
    if not re.fullmatch(rf"/etc(?:/{NAME}){{1,8}}", path):
        raise ValueError("Select a subdirectory of /etc")
    instance = _instance(vmid)
    if not _editable(vmid):
        raise Unavailable
    checked = archives._checked_settings(vmid, "lxc", store, volume, for_restore=True)
    tree = {}

    def visit(folder, depth):
        rows = _pbs_read(store, volume, folder, directory=True)
        if not isinstance(rows, list) or len(tree) + len(rows) > 32:
            raise Unavailable
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("filepath"), str):
                raise Unavailable
            entry = b64decode(row["filepath"], validate=True).decode("ascii")
            # Split archives are listed as root.mpxar.didx.
            match = re.fullmatch(r"root\.m?pxar\.didx" + re.escape(folder) + "/(" + NAME + ")", entry)
            if not match:
                raise Unavailable
            child = folder + "/" + match[1]
            if child in tree or len(tree) >= 32:
                raise Unavailable
            if row.get("type") == "d" and depth < 3:
                tree[child] = None
                visit(child, depth + 1)
            elif row.get("type") == "f":
                tree[child] = _pbs_read(store, volume, child)
            else:
                raise Unavailable

    visit(path, 0)
    if not tree or checked != archives._checked_settings(vmid, "lxc", store, volume, for_restore=True):
        raise Unavailable
    if _instance(vmid) != instance or not _editable(vmid):
        raise Unavailable
    # Stage only after the entire tree has passed validation. No extraction
    # of archive metadata, links or device nodes. Never reuse a destination.
    stage = Path(tempfile.mkdtemp(prefix="pmx-pbs-", dir="/var/tmp"))
    try:
        for name, text in tree.items():
            dest = stage / Path(name).relative_to(path)
            if text is None:
                dest.mkdir(mode=0o700)
            else:
                with dest.open("xb") as file:
                    os.fchmod(file.fileno(), 0o600)
                    file.write(text.encode())
    except BaseException:
        shutil.rmtree(stage)
        raise
    return stage


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Export a small PBS text directory to a private folder on PVE.")
    parser.add_argument("vmid", type=int)
    parser.add_argument("volume")
    parser.add_argument("path")
    args = parser.parse_args()
    if os.geteuid() or not 100 <= args.vmid <= 999999999:
        parser.error("Use a valid local VMID and run as root.")
    try:
        print(export_directory(args.vmid, args.volume, args.path))
    except (OSError, ValueError, RecursionError, Unavailable, ProbeError, archives.BackupArchiveError):
        parser.error("Export failed. Check PBS access, guest identity, path, file types and size limits.")
