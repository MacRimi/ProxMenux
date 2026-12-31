# LXC restore drill for a standalone PVE lab

This optional command tests a **trusted synthetic** local vzdump or protected PBS backup. It restores to a spare VMID, checks the new guest identity and root volume, then removes the temporary CT. With `--boot` it also starts the copy, checks its marker, loopback-only networking and systemd multi-user target, then stops it before removal. This is a guest boot check. It cannot certify application health or the completeness of production backups.

Run it as root from a trusted checkout on a standalone lab host. Never supply an untrusted archive. An LXC shares the host kernel. A checksum and marker identify the file you chose but cannot make guest code safe to execute.

## Prepare a disposable source

1. Use a minimal unprivileged Debian LXC with a PVE guest UID and one managed 1–4 GiB ZFS or LVM-thin root disk. No network interfaces, features, hooks, external mounts, devices, firewall rules, custom LXC settings, tags or notes. The tool rejects unknown settings. Tested on Proxmox VE 9.3.1.
2. In that lab container only, run `printf 'pmx-lab\n' > /root/pmx-lab`. For local archives, create a local `.tar.zst` vzdump of at most 1 GiB. Keep the SHA-256 from the time of backup in a separate trusted location. The archive must be root-owned and only root may write to it. It must include an empty `./etc/vzdump/pct.fw`, as generated in this test with no firewall rules. A missing file also fails the preflight.
3. Reserve a free VMID used by no other service, job, ACL or operator. Verify free space for a private archive copy in `/var/tmp` and the restored disk on local ZFS or LVM-thin storage. Avoid scheduled backups and host maintenance during the drill.

## Run

Replace the example values below. Use the complete checkout, including `scripts/lxc/PlainLxcRemoval.pm`. The transient systemd service keeps the operation running if the terminal closes. Record the unit name and target ID before launching.

```bash
unit="pmx-drill-$(date +%s)"
echo "$unit"
systemd-run --collect --service-type=exec --unit="$unit" \
  /usr/bin/perl "$PWD/scripts/backup_restore/lxc_restore_drill.pl" \
  --trusted-lab --vmid 9901 --storage local-zfs \
  --archive "/absolute/path/to/backup.tar.zst" --sha256 "<64 lowercase hex characters>"
journalctl -u "$unit" -f
```

By default the CT remains stopped. To run the guest OS, append `--boot` to the command **only after reviewing the lab backup**. A submitted unit has only started the job. Look for the final restore and cleanup confirmation in the journal. Press Ctrl+C to leave the journal viewer.

## Protected PBS snapshot

Use the same lab profile and marker. Record the guest UID from the source CT’s `meta` setting at backup time. Create a PBS backup and enable protection on that snapshot. Select its exact volume ID with `pvesm list STORAGE --vmid SOURCE_ID`. Replace the local archive and checksum arguments in the transient service command with these arguments.

```bash
--pbs lab:backup/ct/9900/2026-01-01T00:00:00Z --guest-uid "<source guest UID>"
```

Only use trusted PBS storage. Keep the snapshot protected and the storage definition unchanged throughout the drill. PVE reads the snapshot directly using the configured credentials, namespace and encryption settings. The command checks the source VMID and UID, configuration and regular marker in `root.pxar` before restoring. It rejects missing or oversized inventory entries (over 5 GiB) and failed verification. A missing verification report is allowed. A restored firewall configuration with rules blocks startup and automatic cleanup. The tool never changes PBS protection or deletes the backup.

## Failure or interruption

Reconnect to the node, read `journalctl -u UNIT`, check the PVE task log and inspect the target with `pct config ID` and `pvesm list STORAGE --vmid ID`. A failed probe still attempts cleanup. So does stopping the unit once the restore has finished. A failed restore, changed configuration or uncertain ownership can leave a CT or disk for manual review.

The drill stops automatic cleanup if pmxcfs restarts, the CT is replaced or its configuration file changes. Updates to another VMID alone do not invalidate the check. Wait for the task to finish and verify the hostname, guest UID and disk against the drill before retrying. If the ID was reused or you cannot establish ownership, leave the replacement and its disks untouched. A hard host shutdown can also leave the private archive copy. The tool never forces an overwrite or purges unrelated disks.
