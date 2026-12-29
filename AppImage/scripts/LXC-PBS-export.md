# Export an LXC configuration directory from PBS

Use this optional CLI on the PVE node when you want to review a whole configuration directory before manually restoring selected files. It writes only a new private staging directory on the node. It never writes to the running LXC.

Use a trusted checkout as root. Find the exact snapshot with `pvesm list STORAGE --vmid ID`. Replace the sample ID, volume and path below.

```bash
python3 AppImage/scripts/lxc_pbs_export.py 301 lab:backup/ct/301/2026-01-02T03:04:05Z /etc/example
```

The command prints the new directory in `/var/tmp` only after a successful export. Each run creates a separate directory. Treat it as sensitive. Review its contents and use the normal confirmed editor for supported existing files, or your usual manual recovery procedure. Check ownership and permissions before applying changes. Delete the staging copy when finished.

- Only for a running unprivileged system LXC on this node with matching guest identity and accessible PBS storage. The snapshot must contain `root.pxar`, or `root.mpxar` and `root.ppxar`. Failed verification blocks export.
- Select a nonempty directory one to eight levels below `/etc`. The export allows 32 entries total, up to three nested directories deep, and regular UTF-8 text files of at most 64 KiB each. Names must start with an ASCII letter, digit or underscore and contain only those characters or `.+-`. Hidden entries, special files, links and unsupported content abort the entire export.
- Directories use mode 0700 and files 0600. No original permissions, owners or ACLs are applied. A hard interruption may leave a partial `pmx-pbs-*` directory. Inspect its ownership and creation time before removing it. Retry into a fresh directory.
