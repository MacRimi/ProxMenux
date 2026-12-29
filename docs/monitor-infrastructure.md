# Read-only infrastructure

Open the node selector and choose **Infrastructure** as a signed-in PVE administrator. The local PVE cluster is read once per refresh. The time shown is when Monitor read the snapshot, not the timestamp of every PVE metric. Missing values appear as dashes. The OCI label comes from the LXC tag. Known templates are omitted and each source is limited to 2,000 guests.

## Optional standalone Monitors

A normal Monitor link only opens another site. To also see B's data on A, the root administrators of both machines must explicitly provision a one-way grant. Only authorize A if **all its signed-in Monitor administrators** may see the selected data. A cannot use this grant for writes, access other API routes or see B's peers. B must be standalone. Open, read-only and unconfigured Monitor access modes cannot export data.

1. Enable password or Proxmox sign-in on both Monitors. Use direct HTTPS to B with a certificate whose name matches the configured host. Check that the two clocks agree within two minutes. Do not send the grant through a proxy that terminates TLS.
2. On each host, generate a different installation ID with `openssl rand -hex 32`. Preserve the ID on updates and replace it on reinstall or cloning. Generate a third independent value with the same command for the grant. Transfer it between administrators over a secure private channel. Never use a Monitor session, a PVE token or an account password here.
3. On each host, create or edit `/etc/proxmenux/infrastructure.json` as root. Use a root-controlled directory and a regular root-owned file with mode `0600` from the start. Preserve existing entries. Replace every placeholder before saving.

On B, authorize A:

```json
{
  "id": "<B installation ID>",
  "grants": {
    "east": {"scope": "both", "token": "<dedicated grant>"}
  }
}
```

Choose `metrics` for node status, CPU and RAM, `inventory` for VM and LXC names, IDs, owner, status and OCI tag indicator, or `both`. Use a unique token for every grant.

On A, add B:

```json
{
  "id": "<A installation ID>",
  "peers": {
    "west": {
      "id": "<B installation ID>",
      "host": "monitor-b.example.org",
      "port": 8008,
      "token": "<dedicated grant>",
      "ca": "/etc/proxmenux/west-ca.pem"
    }
  }
}
```

The optional `ca` path points to a trusted CA certificate on A. Omit it for system trust. Use DNS names or IPv4, without a scheme, user, path or query. Use distinct peer names and installation IDs. A malformed peer list or more than 20 peers disables remote collection. These files contain secrets and must be protected in backups.

## Check and revoke

Refresh the dialog on A. Search by the peer name or VMID. The same VMID on two servers should appear twice, identified by source. An unreachable Monitor is distinct from a PVE node reporting offline. If the peer does not respond, check direct HTTPS, the CA and hostname, time, IDs, permissions and the grant on B. Remote summaries are never cached on the server. Each browser requests up to three peers at once.

To revoke access, remove A's grant on B. Refresh A and verify that B no longer reports. Then remove B from A's peers. Previously displayed data stays visible until refresh or close. No restart is required. To pair again, generate a fresh grant. Replacing B requires changing its ID and grants on both sides.
