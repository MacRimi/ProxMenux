# Forward a guest journal from the Proxmox node

Run this optional foreground tool as root from a trusted checkout on the owning PVE host. It uses the same fixed journal reader and instance checks as Monitor. Nothing is installed in the guest. The command does not change logging configuration, open a listener or create a background service.

Check the VMID, receiver and matching service in Monitor first. Logs can contain secrets. A dry run prints only the number of matching lines. Omitting the service selects the whole preview.

```sh
cd AppImage/scripts
python3 guest_journal_forward.py lxc 123 --service ssh.service --syslog
python3 guest_journal_forward.py lxc 123 --service ssh.service --syslog --send
python3 guest_journal_forward.py qemu 456 --service ssh.service --loki https://logs.example.org --send --follow
```

- **Syslog** uses a dedicated receiver at `/run/proxmenux-guest.sock` with facility `local0` and tag `proxmenux-guest`. See the setup below before using `--send`.
- **Loki** posts JSON to the [push endpoint](https://grafana.com/docs/loki/latest/reference/loki-http-api/#ingest-logs). Use an HTTPS origin with a trusted certificate or supply a CA file with `--ca`. Plain HTTP is restricted to literal loopback addresses. Credentials in URLs, redirects and custom paths are unsupported. Use a protected local collector for endpoints requiring authentication. The receiver gets the node name, guest type and VMID. The line retains its original timestamp when available.
- **Limits** apply per guest. Use a running LXC with journalctl or a running Linux VM with guest execution enabled in the QEMU agent. Every poll reads the last 200 entries **before** filtering by `--service`. If the formatted preview exceeds 64 KiB, the raw journal exceeds 192 KiB or the transport truncates the reply, the whole batch is rejected. Nothing from it is sent or stored. Check the guest journal for large entries and retry a dry run once they have rotated out.
- **Following** polls every ten seconds and compares overlapping lines in memory. Start after any ongoing backup. Once the guest has been identified, `--follow` waits up to five minutes for a backup lock to clear, including the snapshot that an LXC backup takes and removes. It resumes only with the same live instance, unchanged configuration and an overlapping journal window. Other locks and one-shot reads fail immediately. After a timeout, check the backup and guest identity before restarting. Identical windows can hide repetitions. A lost window, read failure, guest change or delivery error stops the process. There is no durable queue. Restarting replays the current preview and can duplicate entries. Check the receiver before retrying. Press Ctrl+C to stop.

## Dedicated syslog receiver

Keep forwarded messages out of the host journal. A failed login or service inside an LXC or VM can otherwise trigger a host alert and hide a later failure on the node. The sender never falls back to `/dev/log`.

For example, on a host already running rsyslog with [imuxsock](https://docs.rsyslog.com/doc/configuration/modules/imuxsock.html) loaded, use a separate input and ruleset. This example writes a private file. Replace the action with your protected remote destination if needed.

```rsyslog
ruleset(name="pmxGuests") {
    action(type="omfile" file="/var/log/proxmenux-guests.log" fileCreateMode="0600")
}
input(type="imuxsock" Socket="/run/proxmenux-guest.sock" ruleset="pmxGuests")
```

Check the configuration with `rsyslogd -N1` before applying it. The socket must be owned by root. A missing socket, symlink or hard link stops delivery. A dry run only checks the source. After sending a test event, check the destination for the guest type and VMID. A successful send confirms local handoff only. Check the receiver’s message size limit if long entries are truncated. Treat the records as untrusted, restrict access and configure rotation separately.

## Optional local retention

Use one collector per selected guest. Review the dry run without `--send` first.

```sh
python3 guest_journal_forward.py lxc 123 --retain-days 7 --send --follow
python3 guest_journal_forward.py lxc 123 --prune
```

This stores sensitive, unencrypted logs in a root-only SQLite file under
`/var/lib/proxmenux-guest-journals/lxc-123.sqlite`. Each row in `batches` has the
live instance fingerprint, collection and expiry times in Unix seconds and a
JSON payload of priority and line pairs. The VMID can be reused. Check the
fingerprint before attributing older entries to the current guest.

Choose 1 to 30 days from ingestion. Changing the setting affects new batches.
Each poll prunes expired batches. When the payload exceeds 16 MiB per guest,
the oldest batches are removed until the rest fits. SQLite metadata and
temporary transaction files need extra space. Schedule the second command
as root for each VMID to enforce expiry while collection is stopped, even
after guest removal. It works offline. Without a poll or prune, expired
entries remain on disk. Host snapshots and backups have separate retention.
