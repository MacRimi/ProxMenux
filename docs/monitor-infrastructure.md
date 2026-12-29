# Read-only infrastructure

Open the node selector and choose **Infrastructure** as a signed-in PVE administrator. The entry appears on the nodes of a cluster, and on a standalone host once its `/etc/proxmenux/infrastructure.json` has a valid installation ID. The local PVE cluster is read once per refresh. The time shown is when Monitor read the snapshot, not the timestamp of every PVE metric. Missing values appear as dashes. The OCI label comes from the LXC tag. Known templates are omitted and each source is limited to 2,000 guests.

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

The optional `ca` path points to a trusted CA certificate on A. For a certificate signed by B's own Proxmox VE, copy `/etc/pve/pve-root-ca.pem` from B. Omit it for system trust. Use DNS names or IPv4, without a scheme, user, path or query. Use distinct peer names and installation IDs. A malformed peer list or more than 20 peers disables remote collection. These files contain secrets and must be protected in backups.

## Choose a source

With remote access configured, **All sources** combines the authorized inventories.
Choose **Local PVE** to stop requesting remote summaries, or choose one remote
Monitor to see only its rows and metrics. The search text stays in place. Switching
sources rechecks access on the entry Monitor and cancels outstanding reads.
If the selected source disappears, select another source explicitly. **Refresh**
retries the same selection. Closing the dialog resets the selection.

## Check and revoke

Refresh the dialog on A. Search by the peer name or VMID. The same VMID on two servers should appear twice, identified by source. An unreachable Monitor is distinct from a PVE node reporting offline. If the peer does not respond, check direct HTTPS, the CA and hostname, time, IDs, permissions and the grant on B. Remote summaries are never cached on the server. Each browser requests up to three peers at once.

To revoke access, remove A's grant on B. Refresh A and verify that B no longer reports. Then remove B from A's peers. Previously displayed data stays visible until refresh or close. No restart is required. To pair again, generate a fresh grant. Replacing B requires changing its ID and grants on both sides.

## Pair from the Infrastructure dialog

As an alternative to exchanging a permanent token, keep the same host IDs,
directory permissions and HTTPS requirements above. Use direct HTTPS on
**both** Monitors. On B set `"allowPairing": true` alongside its ID. On A
use a root-approved target without a token:

```json
{
  "id": "<A installation ID>",
  "allowPairing": true,
  "targets": {
    "west": {
      "id": "<B installation ID>",
      "host": "monitor-b.example.org",
      "port": 8008,
      "ca": "/etc/proxmenux/west-ca.pem"
    }
  }
}
```

1. On standalone B, open **Infrastructure** as a signed-in administrator.
   Choose a unique label for A and the minimum read scope needed. Generate
   a code. Anyone with this code can claim that grant until it is used or
   expires in five minutes. Share it privately with A's administrator.
2. On A select the approved destination and enter the code. Refresh to
   confirm the first authorized read within five minutes of exchange.
   An unconfirmed exchange expires automatically. In case of interruption,
   check B, revoke any pending or active grant, unlink the entry on A if
   present, then start with a new code. Pair one direction at a time.
3. To stop sharing, **revoke on B first**. Unlinking on A only forgets
   its credential. Manual grants remain managed through the root file.
   Changes to a target's address, CA path or ID require unlinking and
   pairing again. Keep aliases and IDs unique across peers and targets.

**Access activity** records each code created or used, pairing, revocation and
unlinking, without the code or the token.

The root-only `monitor-pairings.sqlite` next to the configuration holds
outgoing credentials and hashes of incoming grants. Protect its backups.
Disabling pairing suspends these links without erasing them. Revoke before
disabling and review grants after restoring an older database, which can
reinstate previously revoked access. Do not copy this database to a clone.

The relative age advances while the dialog is open, without polling the
Monitors again. Refresh to fetch new data. A Monitor counts as reporting
when at least one authorized section is available. An empty list of guests
is a valid reading. A missing section within the grant or a truncated list
is marked incomplete next to that source. Sections outside the grant are
not expected.

## Optional access for signed-in viewers

Infrastructure is administrator-only by default. To allow other accounts on
A to read specific sections over HTTPS, add this property to the existing
root-owned configuration on A. Replace the placeholder with B's installation
ID (64 lowercase hexadecimal characters). Never use a token or alias as the key.

```json
{
  "readerScopes": {
    "local": "metrics",
    "<B installation ID>": "inventory"
  }
}
```

This example lets signed-in accounts with the **Node** area read A's node
metrics. Those with the **VMs and LXCs** area can view B's inventory if B
also authorizes them. `both` allows each section according to the account's
areas. Omitting a key denies that source. This policy applies to **all**
signed-in people with those areas, including observers. Anonymous modes and
plugin tokens cannot use it. Pairing and revocation remain admin-only.

On B, issue a new grant with the signed-in viewer option checked, or add
`"readers": true` to the particular manual grant on B. Existing grants do
not opt in. B still limits its export to the grant's scope. A filters it by
local policy and the requesting account's areas before responding. An old
Monitor without viewer support cannot grant viewer access. An operator
with only one authorized section should see that section alone. Verify
with a second account before deployment. Remove the entry on A or revoke
the grant on B and refresh to check that access has ended.

**Open Monitor** opens the HTTPS origin configured on A for a responding
source, in a new tab without referrer, session transfer or pairing data.
The browser must be able to resolve and reach that address. Loopback links
are hidden. Sign in at the destination to perform any actions.
