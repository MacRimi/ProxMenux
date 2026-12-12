# Back up the configuration of a Proxmox Backup Server

On **PBS 3 with Debian 12** or **PBS 4 with Debian 13**, run ProxMenux as
root in a private terminal. Install the Debian `age` package first. The menu
does not install packages or contact a remote server to store the backup.

1. Pick a time when nobody is changing the configuration. The archive is
   created from live files and is not an atomic filesystem snapshot.
2. Select **7 · Back up PBS configuration** and confirm the export.
3. Choose a long, unique passphrase in `age`, confirm it, then enter it once
   more to verify the archive. Keep the passphrase in a separate safe place.
4. Copy the verified `/root/pbs-config-*.tar.gz.age` file to separate storage.
   A copy kept only on this server can be lost with it.

## What is covered

The [Proxmox upgrade guide](https://pbs.proxmox.com/wiki/Upgrade_from_3_to_4)
recommends saving `/etc/proxmox-backup`. ProxMenux streams that directory
into an encrypted archive, then decrypts it and checks the archive listing
before reporting success. This includes sensitive material such as private
keys, access controls and credentials stored in the
[PBS configuration files](https://pbs.proxmox.com/docs/configuration-files.html).
For details on passphrase handling see the Debian manuals for
[Bookworm](https://manpages.debian.org/bookworm/age/age.1.en.html) and
[Trixie](https://manpages.debian.org/trixie/age/age.1.en.html).

Protect datastores, client-side encryption keys, system users, networking
and other host settings separately. The export stays on one filesystem,
preserves symbolic links without following them and refuses a configuration
tree containing a datastore's `.chunks` directory. It does not back up the
contents of external paths referenced by the configuration.

## Test recovery in isolation

Use your own trusted archive on an isolated machine with a private, encrypted
staging area. The following Bash commands prompt for the passphrase twice.
They first check the complete archive, then extract it into a new directory.
Replace the example path with the file you copied.

```bash
set -o pipefail
umask 077
archive=/path/to/pbs-config-example.tar.gz.age
age -d "$archive" | tar -tzf - >/dev/null || exit 1
stage=$(mktemp -d) || exit 1
printf 'Private staging directory: %s\n' "$stage"
age -d "$archive" | tar --numeric-owner -xzf - -C "$stage" || exit 1
```

Check file contents, owners, permissions and symlinks under
`$stage/proxmox-backup`. Review datastore paths, authentication settings and
scheduled jobs against the target installation. Remove the private staging
directory after inspection, including any partial extraction on failure.
These commands never replace the running server's configuration or restart
services. A successful archive check alone cannot establish that the target
server can access every datastore.
