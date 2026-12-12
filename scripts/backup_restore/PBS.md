# Back up the configuration of a Proxmox Backup Server

On **PBS 3 with Debian 12** or **PBS 4 with Debian 13**, run ProxMenux as
root in a private terminal. Install the Debian `age` package first. The menu
does not install packages or contact a remote server to store the backup.

1. Pick a time when nobody is changing the configuration. The archive is
   created from live files and is not an atomic filesystem snapshot.
2. Select **7 · Back up PBS configuration**. The default answer is **No**.
   Choose **Yes** to see the source and destination and begin the export.
3. Enter a long, unique passphrase at the hidden `age` prompt, confirm it,
   then enter it once more to verify the archive. Keep it in a separate safe place.
4. On success, note the exact path in the terminal before pressing **Enter**.
   Copy the verified `/root/pbs-config-*.tar.gz.age` file to separate storage.
   A copy kept only on this server can be lost with it. If verification fails,
   the export discards its temporary file and leaves earlier backups intact.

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

Run the following in Bash as root on an isolated Debian machine. Use only a
trusted archive you created. First mount the encrypted storage and prepare a
private directory on it owned by root with mode `0700`. Verify the mount
yourself. The commands can check permissions but cannot detect encryption.

Enter both absolute paths when prompted. The first passphrase prompt checks
the whole archive. The second extracts it into a new private directory on
the selected storage, preserving numeric owners, groups and file modes.

```bash
(
    set -o pipefail
    umask 077
    fail() { printf '%s\n' "$1" >&2; exit 1; }
    [[ $EUID -eq 0 ]] || fail 'Run as root on the isolated machine.'
    read -r -p 'Absolute path to the encrypted archive: ' archive </dev/tty || exit 1
    [[ $archive == /* && -f $archive && -r $archive ]] || fail 'Cannot read that archive.'
    read -r -p 'Private directory on the encrypted storage: ' parent </dev/tty || exit 1
    [[ $parent == /* ]] || fail 'Enter an absolute directory path.'
    cd -P -- "$parent" || fail 'Choose an existing directory.'
    case "$PWD/" in
        //*|/tmp/*|/var/tmp/*|/etc/proxmox-backup/*) fail 'Choose a separate private directory.' ;;
    esac
    [[ $(stat -c '%u:%a' .) == 0:700 ]] || fail 'The directory must belong to root with mode 0700.'
    age -d "$archive" | tar -tzf - >/dev/null || fail 'Archive verification failed.'
    stage=$(mktemp -d "$PWD/pbs-restore.XXXXXXXX") || exit 1
    printf 'Private staging directory: %s\n' "$stage"
    age -d "$archive" | tar --numeric-owner --same-owner --same-permissions -xzf - -C "$stage" || exit 1
)
```

Check file contents, owners, permissions and symlinks in `proxmox-backup`
under the printed directory. Review datastore paths, authentication settings and
scheduled jobs against the target installation. Remove the private staging
directory after inspection, including any partial extraction on failure.
These commands never replace the running server's configuration or restart
services. A successful archive check alone cannot establish that the target
server can access every datastore.
