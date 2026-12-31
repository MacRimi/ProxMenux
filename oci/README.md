# OCI manager Apps

OCI manager Apps runs official OCI images, the ones published for Docker, as native Proxmox VE LXC containers. No Docker engine is installed inside them: Proxmox VE imports the filesystem and the process metadata of the image, and the application becomes the main process of an LXC that is managed like any other container of the node.

The image stays the one its maintainer publishes. What ProxMenux adds is the environment Docker Compose would have created around it: persistent data, network, variables, devices and start order, written with Proxmox VE primitives.

This document describes the engine in this directory: how it is organised, how a container is created and updated, how a Compose file or a `docker run` command becomes an `oci-compose`, and how to write an `oci-compose` by hand and install it. The user documentation, with screenshots, is the [OCI manager Apps section](https://proxmenux.com/en/docs/oci-manager) of the ProxMenux documentation.

- [The model](#the-model)
- [Structure](#structure)
- [How a container is created](#how-a-container-is-created)
- [Update, modify, recreate and remove](#update-modify-recreate-and-remove)
- [Private image registries](#private-image-registries)
- [From a Compose file or a docker run command to an oci-compose](#from-a-compose-file-or-a-docker-run-command-to-an-oci-compose)
- [The oci-compose, block by block](#the-oci-compose-block-by-block)
- [Writing and testing an oci-compose](#writing-and-testing-an-oci-compose)
- [Adding an application to the catalog](#adding-an-application-to-the-catalog)
- [Design and laboratory notes](#design)

## The model

One OCI image becomes one native LXC.

| Requirement | Docker expresses it as | OCI manager Apps turns it into |
|---|---|---|
| Run the application | `image`, `entrypoint`, `command` | The rootfs built from the image and the main process of the LXC |
| Keep data | `volumes` | A container disk (`mpN`) included in the backup, or a host directory |
| Publish the service | `ports` | An address of its own for the LXC; the service answers on its original port |
| Use hardware | `devices`, `group_add`, `runtime: nvidia` | `devN` entries with the group of the host device, and a reviewed profile |
| Connect dependencies | `networks`, `depends_on` | One LXC per service, a private bridge, fixed addresses, start order and healthchecks |
| Update | `pull` and recreate | A new rootfs with the same data, network and devices |

A Compose key with no safe equivalent is not dropped: it is listed as a blocker and the application is not offered for installation until it is resolved.

## Structure

```
oci/
├── catalog/
│   ├── index.json            list of applications shown by the menu
│   ├── apps/<app>.json       the oci-compose generated for each image
│   ├── curated/<app>.json    an oci-compose written and reviewed by hand
│   ├── overlays/<app>.json   adjustments laid over a generated oci-compose
│   ├── categories.json       category of each application
│   ├── volume-policy.json    which paths hold content of the user
│   └── verification.json     applications tested for real
├── examples/                 oci-compose files written by hand
├── schemas/                  the JSON schema every oci-compose follows
├── src/proxmenux_oci/        menu, converter and deployment plan
├── remote/                   what creates and maintains the LXC on the node
└── tests/
```

An **oci-compose** is the JSON file an application is installed from. Its `kind` is `proxmenux.oci-template`. It says which image runs, which ports, variables and volumes it has, what the installation asks, and how each thing is done in Proxmox VE.

There are three places an oci-compose comes from:

- **The catalog.** The converter writes `catalog/apps/<app>.json` from the Compose file the project of the image publishes. When that file needs something Compose cannot say, such as a question, a generated password or a GPU profile, it goes in `catalog/overlays/<app>.json` and is laid over the generated file each time it is read. An application whose definition is written whole by hand lives in `catalog/curated/`.
- **A definition given at the moment.** The option *Install an image that is not in the catalog* translates a Compose file, a `docker run` command or an image reference with the same converter.
- **A file written by hand**, read by the same option. It is described in [Writing and testing an oci-compose](#writing-and-testing-an-oci-compose).

On a node, the engine is installed in `/usr/local/share/proxmenux/oci/engine/`. Every installation keeps its record in `/usr/local/share/proxmenux/oci/instances/<VMID>/oci-compose.json`: the oci-compose it was installed from, under `template`, together with the answers given during the installation and the configuration Proxmox VE ended with. Updates, changes and removals read that record.

## Private image registries

Open **OCI manager Apps → Registry accounts** on the Proxmox node. Sign in
with a registry hostname (for example `ghcr.io` or `registry.example.com:5443`),
a username and a password or token with image pull permission. Passwords are
entered in hidden fields and confirmed before the registry is contacted.

Select a saved account to check access to an image, download it to template
storage, install it with the existing LXC wizard, update its credentials or
remove them. Image references retain their tag or full `sha256` digest.
The normal custom-image importer can also use the saved credentials, including
Compose files whose services come from private registries. When a registry
refuses an image there, the importer offers to sign in on the spot and reads
the image again. Updates, Modify, Recreate, the watchdog and the update check
of the Monitor use the saved accounts too.

ProxMenux keeps the accounts in `/etc/pve/priv/proxmenux/registry-auth.json`,
where Proxmox keeps its own storage passwords: readable only by root and shared
by every node of the cluster. The host backup includes it, and uninstalling
ProxMenux removes it. A `REGISTRY_AUTH_FILE` set by the user is respected;
without the cluster filesystem, Skopeo's default `/root/.config/containers/auth.json`
is used. The
credential directory must be owned by root with mode `700`, and the file with
mode `600`. Basic credentials are base64 encoded, not encrypted. Configured
Skopeo credential helpers use their own stores. Failed sign-in attempts leave
the previous file credentials intact; removing an account leaves running
applications unchanged. Other Skopeo/Docker authentication files are managed
separately and may still grant access.

TLS verification remains enabled. Install a private registry CA in
`/etc/containers/certs.d/REGISTRY[:PORT]/ca.crt` when required, on each node
that pulls images. Registry credentials are not written into the application
template or copied into its LXC.

Image access checks have a 30-second timeout per request; sign-in has a 45-second
timeout. Errors identify rejected credentials, missing images, incompatible
architectures, network/TLS failures, rate limits and registry outages. Downloads
reuse the native update cache and layer integrity checks. Damaged cached images
are downloaded again, and storage failures leave existing applications alone.

## How a container is created

Selecting an application, or giving a definition, opens the same sequence.

1. **Read.** The oci-compose is composed and checked against the schema. One with blockers is not offered.
2. **Ask.** *Install with default settings* asks what every installation decides: where the data of the user goes, the address, required values with no default, and whether it starts with the node. *Install with advanced settings* opens every decision: VMID, cores, memory, storage of each path, bridge, optional variables and devices.
3. **Review.** A summary shows image, resources, storage, each path and where it goes, network, acceleration, security and variables, with secrets masked. Nothing has been created yet.
4. **Resolve.** The registry is queried, the architecture of the host is selected and the digest the tag points to at that moment is fixed.
5. **Download and verify.** Skopeo downloads the image as an OCI archive. Every layer is checked against its digest before anything is created.
6. **Build.** `pct create` builds the rootfs from the archive and imports `Entrypoint`, `Cmd`, `Env`, `User`, `WorkingDir` and `StopSignal` from the image.

   Proxmox reads the image inside the container's user namespace. Readable template-storage archives use the existing path without a copy. If a verified archive or its parents are private, the native create wrapper makes a temporary root-owned copy under `/var/tmp`, readable only by the mapped root group, and removes it after creation, failure or a catchable interruption. The cached image, storage directories, registry credentials and caller permissions stay unchanged. Reflinks are used where available; otherwise this uncommon path needs temporary space for one image copy. Only the `pct create` child receives the normal Proxmox creation umask.
7. **Connect.** The volumes are added as mount points, then the devices, the environment, the network and the security settings the oci-compose declares.
8. **Prepare.** Each new volume is made ready for the first start: `lost+found` is removed and the directory is given to the user the application writes with. The files the oci-compose asks to write are written.
9. **Start and check.** The container starts, an address is waited for, the settings that need the running application are applied, and the service is checked. A failed first start is reported as a failed installation.
10. **Register.** The record of the installation is written, and a copy travels inside the container so that a backup carries it.

The result is an ordinary LXC:

```
entrypoint: /jellyfin/jellyfin
hostname: jellyfin
cores: 2
memory: 2048
unprivileged: 1
rootfs: local-zfs:subvol-126-disk-0,size=8G
mp0: local-zfs:subvol-126-disk-1,mp=/config,backup=1,size=16G
mp1: local-zfs:subvol-126-disk-2,mp=/cache,backup=1,size=16G
mp2: local-zfs:subvol-126-disk-3,mp=/media,backup=1,size=32G
dev0: path=/dev/dri/renderD128,mode=0660,deny-write=0,gid=993
net0: name=eth0,bridge=vmbr0,firewall=1,host-managed=1,ip=dhcp,type=veth
tags: media;oci;proxmenux
```

An application made of several images is one entry of the catalog and one installation. It creates one LXC per service on a private bridge, with fixed addresses and the names the services use to find each other, and starts them in order.

In the Monitor catalog, **Install later → Custom installation** accepts unprivileged
catalog stacks as one queue entry. Complete each wizard, then review the VMID for
every service before starting the batch. Explicit choices take priority over
automatic blocks. If a VMID is taken after review, the queue stops before
installing that stack. Check the queue and choose free IDs on retry.
**Unattended installation** also accepts self-contained generic stacks with
DHCP and managed volumes. The queue applies CPU and RAM overrides to the main
container and startup preferences to the whole stack. Review all service IDs
and resources together before confirming. Dedicated installers and stacks
with extra prompts still require **Custom installation**. Stacks built from
the Compose file of the project, such as Authentik or Zabbix, are not queued:
install them directly.
Suite Arr installs independent applications and stays outside the queue.

## Update, modify, recreate and remove

The OCI menu has a **Check for updates** entry. Checking changes that same
entry to **Checking for updates (completed/total)**, then **Updates available (N)** when
newer images are found. Progress counts applications, including coordinated
applications with several containers, and advances as each finishes. When finished, the entry shows only
**Updates available (N)** or **Check for updates**. Only registry metadata is read; no image layers are
downloaded and no containers are changed. The menu remains usable during the
check. Leaving the OCI menu closes its request; the Monitor may finish
metadata queries already in progress before stopping the remaining checks.

To keep seeing new images without installing them, open **Manage installed OCI
applications → Block image updates**. In the Monitor, open the main container's
**Updates** tab, edit **Block updates** and save. The choice applies to the whole
application, including every member of a stack. Checks and notifications continue.
Protected applications still count in **Updates available** and are listed
separately, outside **Select all**. Scheduled runs are skipped without changing
the schedule. **Unblock image updates** allows the next run to proceed normally.

The host CLI accepts the same choice for a standalone container or any stack
member. Set `VMID` to the container ID. To allow updates again, replace
`block-updates` with `unblock-updates`.

```bash
manager=/usr/local/share/proxmenux/scripts/oci/oci_manager_apps.sh
bash "$manager" manage "$VMID" --action block-updates
```

A blocked `manage <VMID> --action update --unattended` returns 15.
Changing resources and recovering an interrupted operation remain available.
A rebuild uses the installed image. Changes that require switching to another
image, such as changing the Immich recognition profile, require unblocking first.
Use a current engine and Monitor on restore destinations as well. Older engines
cannot enforce the block when invoked directly.

Open **Updates available (N)** to choose applications with Space. Nothing is preselected, even when there is only one update. **Select all** at the top includes every unblocked application. A selection of one application keeps the usual single-application workflow, including the option to remove downloaded images afterwards. For several applications, each application uses the existing update workflow, including its identity checks, backup prompts and recovery. All application reviews, recommended-setting choices and temporary-backup storage choices are collected **before** the first update. A final confirmation starts the prepared batch; no questions or Enter pauses interrupt execution. Keep the terminal open until the final summary.

Updates run sequentially through the existing lifecycle helpers, which retain their registry locks, backups, health checks and rollback. By default, a failed update stops the queue. An upfront option allows continuing after a failure that leaves the application in a valid installed state. Pending recovery, changed application identity/configuration or interruption always stops it. Interrupting terminates the current helper; if it leaves an incomplete transaction, the summary explicitly marks that application as requiring recovery and points to OCI management. An SSH disconnect may prevent displaying the summary; the private report and recovery journal remain available. The baseline for each application is captured after its own review dialogs finish, including any settings accepted during that review. Subsequent identity/configuration changes, including changes while later applications are being reviewed or earlier updates run, stop the queue and require a fresh review. Selecting multiple members of one coordinated application updates that application only once.

The summary shows each application’s outcome and execution time, including
applications not started. Private reports under
`/usr/local/share/proxmenux/oci/instances/batch-updates/<id>/report.json`
record preparation, execution and per-step timings without commands,
configuration values or credentials. Temporary proposals are removed when the
batch finishes. Reports are diagnostic records, not resumable queues.
Cancelling preparation leaves services untouched; already approved external
configuration adoption or temporary-backup storage choices may still be saved.
The selection screen has only **Update** and **Cancel** buttons.

Opening the menu reads the Monitor's existing `/etc/proxmenux/apps` results
without contacting registries. Its daily checks and the manual menu check use
the same `lxc_apps.check_app` implementation, cache and registry credentials.
There is no second checker, private update-status cache or fallback checker.
Manual checks run in the Monitor process through a root-only local Unix
socket, preserving its locks and registry retries without changing web
authentication. ProxMenux Monitor must be installed, running and include the
menu integration for manual checks.

Manual checks run up to sixteen applications in parallel. The native checker
holds its shared cache lock only while reading or publishing a result; each
app has its own check lock. Before saving it re-reads the app and installation
record, discards answers for a concurrently edited/replaced app, and preserves
unrelated registrations and schedules. A fresh tag/index lookup that confirms
the same platform digest reuses its immutable version/build metadata. Changed
digests still fetch and verify the new metadata; installs and updates retain
the full image-contract verification path. Checks therefore still consult the
registry rather than returning a cached verdict as a new check.

Results older than 24 hours or for a different installed image or reference
are not offered as current. Network failures retain the Monitor's existing
result and retry state, or remain unknown when no previous result exists.
Coordinated applications count once and follow the Monitor's existing policy:
update availability is tracked on the primary container, while secondary
containers are updated together with it. The menu does not add independent
update tracking for secondary images. A reference pinned to an immutable
digest does not follow newer tags.

*Manage installed OCI applications* lists the registered installations. Before any action a container is compared with its record; one that no longer matches is neither modified nor deleted.

| Operation | What changes | What is kept |
|---|---|---|
| **Update** | The rootfs is replaced by the image the saved tag publishes today, or by the next release of an image that follows its versions | Record, container disks, host directories, network and devices |
| **Change image tag** (single container) | Preview a different tag in the same repository and update to the exact image shown | The same settings and persistent data as **Update** |
| **Modify** | Edit and confirm the configuration; supported native settings apply directly, while other changes use the existing recreation flow | Native edits keep the installed image and rootfs; both paths preserve persistent data |
| **Recreate** (multi-container) | Every container is rebuilt from the image it was installed with | Data, network and devices |
| **Watchdog** | Whether the application is started again when it stops on its own | Everything; only the choice is saved |
| **Remove** | The LXC, or every container of the application, its disks and its record | Host directories, with their content |

An update is a transaction:

1. The tag is resolved; for an image that follows its versions, the tag of its next release (see below). When the registry still serves the installed digest, nothing is downloaded and the container is not touched.
2. The new image is downloaded and verified, and the operation checks that the backup fits, and that each storage has room to restore it, before the container stops. The room needed on a storage is the data in use on its mount points included in the backup, or the full size of each of its disks, the root disk included, on a thick LVM storage; a storage that `pvesm status` does not report as active is not checked. What the installer needs of the host network is checked at the same point, with the network the container has in Proxmox VE: an IPv4 address on the bridge for a `host-gateway` entry of the extra hosts and for a host monitor, and an address setting it can use (a fixed IPv4 in CIDR form, `dhcp` or `manual`; a network line without `ip=` counts as `manual`). With `dhcp` or `manual`, the check of the application uses the address the container has, or its loopback from inside its network. A stack checks every member before it stops any of them, and the room to restore the backups of all its members, added up on each storage. Sizes below 1 GB are shown in MB.
3. The container is stopped and backed up.
4. The new rootfs is imported and the record is applied again: mount points, environment, network, devices and security. The guest firewall rules of the previous container (`/etc/pve/firewall/<vmid>.fw`), which `pct destroy` removes, are written as soon as the new container is created, before anything starts it.
5. The application is checked. When it answers, the record is published with the new digest. When it does not, the previous container is restored from the backup, each disk on the storage it had before the operation. A container that stops while its check waits, including one that Proxmox VE still lists as running while LXC reports it stopping, ends the wait at once with that error; an application that is only slow keeps the whole `timeout_seconds`.

Settings changed in Proxmox VE after the installation, such as memory, cores or start with the node, are carried into the new record. Raw `lxc.*` lines added in Proxmox VE, such as a tmpfs or a single-file bind mount, are written to the new container as they are, and are not compared with the mounts of the record by the update or its recovery. A user, group, working directory or stop signal set there (`lxc.init.uid`, `lxc.init.gid`, `lxc.init.groups`, `lxc.init.cwd`, `lxc.signal.halt`) takes the place of the one of the oci-compose in the new container, and the owner of the volumes prepared for the application and of the tmpfs mounts of the image user follows that user. Such a line stays the user's setting while it is in the configuration, also with the value the oci-compose gives; deleting it in Proxmox VE, also when it is the line the oci-compose wrote, makes the next container take the one of the oci-compose again. A user or group outside 0 to 65535, or a group an unprivileged container does not map, stops the operation before the container is stopped. The ID map of the whole container (`lxc.idmap`) is not kept: the operation stops before the container is stopped and points to the mapping per host directory in Modify. A start command set in Proxmox VE is kept on every update; deleting it, or setting it back to the one the image or the oci-compose gives, makes the container follow the start command of each new image again. When the start command set in Proxmox VE runs a file that the new image does not have, the update stops before the container is stopped and gives the `pct set <vmid> --entrypoint` command that sets the image's own start command, when it can be read from the installed image. The features (`nesting`, `fuse`, `mount=` and the others) go back as they are in Proxmox VE, also when none are set and when Modify takes the catalog options of a newer oci-compose, which only adds a feature it needs. A variable built from the address of the container (`@CONTAINER_ADDRESS@`) takes the new fixed address when the address is changed in Proxmox VE or in Modify, unless the value was changed by hand since; with DHCP it keeps the address it has. An installation that did not record what such a variable was built from follows the same way when the value is still the one built from the fixed address the container had. An operation interrupted by a closed terminal or a reboot is detected the next time the menu opens, and the previous installation can be recovered. Recovery remains unavailable while the installer is still running. If the previous installation cannot be restored safely because the current disks need a temporary data holder and the original holder is gone or its ID was reused, recovery is blocked before stopping the standalone container. The pending record and backup stay available for diagnosis. A container restored from a backup on another host is registered again from the copy of the record it carries.

Disks, mounts and devices changed in Proxmox VE are kept the same way, by updates, Modify and stack operations. A disk keeps the size Proxmox VE records for it, including a fraction of a GiB after a resize such as `pct resize <vmid> mp0 +512M`; whole GiB are required only for a disk created new. The options Proxmox VE alone uses on a mount point or on the root disk (`acl`, `quota`, `replicate`, `shared` and `mountoptions`) are saved in the record and set again on the new container, including root disk options that a record adopted by an earlier version does not list; `mp`, `size`, `backup`, `ro` and `idmap` are set by the engine itself. A `quota` is kept only on a privileged container, as Proxmox VE requires. A device added as a `devN` entry is kept when it is a GPU, Coral, NPU, USB or serial node, or one of the fixed nodes of the kernel (`/dev/net/tun`, `/dev/fuse`, `/dev/kvm`, `/dev/video*`, `/dev/sg*` and, as a block device, `/dev/sr*`), with its mode, owner and group. USB lines written by hand in the configuration are kept as raw `lxc.*` lines; only the lines of the USB devices passed through the engine belong to it. A raw line that the engine writes itself after a later change, such as a USB device passed through the engine or a tmpfs the oci-compose declares, is written once and checked as the engine's. A data disk taken off an optional path, which Proxmox VE leaves as an `unusedN` disk, leaves the record and is kept with its data as an unused disk; a disk or host directory taken off a path the oci-compose requires stops the operation before the container is stopped, and the message names the path. The review of the adopted changes lists the options of a disk changed or removed, and the raw `lxc.*` lines added, changed or removed.

A path the image declares as a volume that the installation left out (a `skip` choice) keeps its content in the rootfs: an update or a recreation carries that content into the new container, as Docker keeps the anonymous volumes of a container it recreates; an empty path is not carried. Only the paths of `non_persistent_image_volumes` stay out. The carried content is written next to the backup, and the room it takes is added to the room the backup needs before the container stops. A mount added later on such a path takes its place when the path is empty; when it holds data, which the mount would hide, the operation stops before the container is stopped, as it does for a path that cannot be read without following a link. A stack rebuilds its members without their rootfs, so it stops before stopping any member when such a path holds data.

Coordinated updates compare each installed image with its resolved candidate. If all members are unchanged, they finish without stopping or recreating the stack. Otherwise only changed images are recreated (completion jobs are also replayed when the stack changes). Every member is still stopped and backed up coherently: a new application can migrate an unchanged database. A failed update restores the whole recovery point, including members whose LXC configuration did not change. Explicit Recreate continues to rebuild every member. A member of Immich, Nextcloud, Paperless or Tandoor keeps the arguments added in Proxmox VE after the start command its adapter declares; a start command that does not begin with that one stops the operation before the stack is stopped. A member that keeps the start command of its image runs the program of that image; a new image without it stops the operation before the stack is stopped.

The main container of an adapter is given ten minutes to answer after an operation. An adapter that declares `start_timeout` (Immich, one hour) gives that limit to the start of the new version, which can rebuild the indexes of its database before it answers; it also applies to installations whose record keeps the ordinary limit. A container that stops ends the wait at once, and the start of a restored stack keeps the ordinary limit.

An update never changes the major version of a PostgreSQL database. An adapter that declares `database_upgrade` (Immich, 14 to 19) offers it as a separate action, `oci_stack_native.py VMID --upgrade-database`, in the menu and in the Monitor. The conditions are checked while the application runs. The operation then follows a coordinated update, with one more step once every member is stopped and backed up: `oci_database_upgrade.py` creates a temporary container without network from the upgrade image of the project, converts the data in its own volume and compares the rows of every table. The database member is rebuilt with the new image and the first start has the longer limit of the adapter, because the application rebuilds its indexes. A failure restores the whole recovery point. The previous data stays in the volume until `oci_database_upgrade.py VMID --delete-previous`. An unattended run refuses the action.

Before the stack is stopped, the web address of the main application, and of any member the dependency hook does not start, is asked the same way as for a single application, from inside the network of the member. The way it answers is kept in the stack journal for the checks after the update and after a rollback, and never in the records. The checks of the dependencies stay as the hook contract saves them. Web checks accept the certificate the image generated unless `verify_tls` is true, and TCP checks connect from inside the network of the member when it can be entered. A recovery that restored every member closes as rolled back even when a member does not answer its check, and says which one.

Temporary data holders use a minimal, networkless, never-started rootfs instead of extracting the application image a second time. This applies to standalone and coordinated image replacement, and to stack recovery. Journals record active phase durations in `phase_seconds`; time while an operation is interrupted is not counted as work by a subsequent recovery process.

An opt-in experiment can use protected local ZFS recovery clones instead of a
full temporary archive for eligible layouts. Conventional backups remain the
default; this is not a portable/PBS backup. See [ZFS recovery](ZFS-RECOVERY.md)
for eligibility, recovery boundaries and measurement guidance.

Cache selection compares the archive's checked manifest/config metadata before
reading and decompressing every blob. An obsolete archive is rejected cheaply;
a matching candidate still receives full layer verification and a second
metadata comparison before reuse. Both standalone and coordinated updates share
this resolver. No verification result is persisted or reused across operations.

A rolling tag is not an unattended update: the digest changes only through an explicit update.

### Choosing a tag for a single container

In *Manage installed OCI applications*, select the application and choose
**Change image tag**. Enter just a tag, for example `1.4.2`. Check the old and
new references, the container architecture and the manifest digest before
confirming. Check the publisher's migration instructions first, especially
when moving to an older version. Back up any mounted host directories separately.

The normal update transaction installs the exact manifest reviewed, even if the
tag moves in the meantime. It checks the installation and its configuration
again before starting. The new tag is saved on success and subsequent updates
follow it. Cancelling, entering the current tag or choosing another tag for the
already installed image leaves the saved tag unchanged.

This option is available for single containers that follow a tag. It is hidden
for blocked updates, digest pins, stacks, recipes with image choices or
hardware-specific images, and applications with release tracking. Use **Update**
for managed release sequences.

### Images without a rolling tag

Some projects publish no rolling tag such as `latest`, only one tag per release. An oci-compose declares how updates follow the releases of such an image in `lifecycle.version_tracking`, one entry per image repository:

```json
"lifecycle": {
  "version_tracking": [
    {"repository": "ghcr.io/goauthentik/server", "pattern": "^([0-9]+)\\.([0-9]+)\\.([0-9]+)$", "sequential": "branch"}
  ]
}
```

| Field | Meaning |
|---|---|
| `repository` | The image repository the entry applies to, as `container_contract.image.repository` or the `image` of a service of `compose_stack` names it |
| `pattern` | A regular expression that a release tag matches whole. Each capture group is a number, compared as an integer, so `2026.11.0` is newer than `2026.8.7` and `10.0.0` newer than `9.5.1`. Release candidates, variants (`-rc1`, `-distroless`) and moving tags (`stable`, `2026.8`) do not match and are never installed |
| `sequential` | `branch` for an application that must be upgraded one release branch at a time; the branch is every component but the last. Without it, an update goes straight to the newest release |

The installation keeps the tag it was installed with in its record, and that tag is the installed release. Each check lists the tags of the repository in the registry, with the same registry logins as any other image, and takes the next release: with `branch`, the newest release of the installed branch when there is a newer one, and otherwise the newest release of the next branch only, so an installation several branches behind receives several updates in a row, never a jump. Without `sequential`, the newest release. A newer release that serves the image already installed (the same build published under another tag) is no update: the check and the update take the release that follows it, so with `branch` the next branch. A newer release is an update available, named by its version in the Monitor, in its notification and in the menu. When no newer release is published, the installed tag is followed as any other tag, so a rebuild of the same release is still an update.

The update moves the tag of the record to that release and runs the usual transaction: backup, health check and rollback, keeping the VMID, network, volumes, variables and everything changed in Proxmox VE. The members of a stack that run the same image move together to the same release, from the oldest release any of them has, and none moves back; members with other images follow their own tags. Recreate keeps the recorded digest. Modify with a newer oci-compose keeps the installed release: only updates move it.

An installation whose record does not declare the tracking, because it was installed before its oci-compose declared it, follows the declaration that the active catalog (the one the menu installs from) makes now for the same oci-compose and repository; the members of a stack follow the oci-compose of their stack. An application installed from a Compose file, a `docker run` command or an image reference the user gave keeps the tags written in it. An oci-compose follows its own `lifecycle.version_tracking`, and the catalog's for its id when it is the oci-compose of a catalog application. An installed tag that does not match the pattern, an image pinned to a digest and any image without the field keep following their tag as before.

For standalone applications, CPU and RAM changes apply live. Supported network settings, environment overrides, directory mounts, additional managed volumes and native devices use a controlled stop/start when needed. Modify does not query the registry or download an image for these native edits, even if the cached archive has already been cleaned. Removing a managed mount detaches its disk without deleting its data; subsequent image updates park that unused disk and return it to the container. An optional retained backup does not force recreation.

The native path checks the saved configuration and installation identity, keeps a private before/after journal, and restores the original settings if applying them or checking the restarted service fails. It refuses to overwrite concurrent edits. Changes that require installer adaptations, such as NVIDIA runtime changes, GPU permission/environment setup, file mounts, completion notes or a refreshed catalog template, use the existing validated recreation flow. The route is chosen before applying any settings, so one proposal is not partially applied by both paths. The recreation flow reuses a verified cached archive when it matches the resolved image; it downloads an image when a suitable archive is unavailable. Image changes and coordinated stack operations retain their separate update flow.

## From a Compose file or a docker run command to an oci-compose

The converter reads Compose files with one or several services. Multi-service
files use the native stack compiler: each service runs in its own LXC, with
dependency ordering and a private network. The first service that publishes a
port is selected as the main service, unless `x-casaos.main` selects another one.
Every image is checked for registry access before installation; written tags,
digests and image entrypoints are preserved.

The file importer resolves an explicitly selected project `.env` and service
`env_file` files, then applies Compose interpolation and service overrides. It
does not silently import the host process environment. Missing required values
are requested before installation, and summaries hide secret values. An inline
Compose definition can also supply an environment file or enter values through
the assistant.

Published web services receive individual LAN addresses. The main web check uses
the same LAN URL shown to the user; private backend aliases stay on the internal
network. Internal services can use declared or inherited image health checks,
exposed TCP ports, or a clearly labelled process-running check. A running process
alone does not satisfy `service_healthy`.

For custom stacks, loopback public URLs in variables such as `PUBLIC_URL` or
`PENPOT_PUBLIC_URI` are mapped to the service publishing their original Compose
host port, using that service's LAN address and container port. Explicit external
URLs and internal loopback endpoints remain unchanged. Automatic public URL
mapping requires a static frontend address; with DHCP, provide the application's
explicit public URL instead. This lets every dependent service receive its final
public URL before its first start, including migration jobs.
Only names containing a `PUBLIC` or `EXTERNAL` segment and ending in `URL`,
`URI` or `ORIGIN` qualify for this automatic mapping. Other application-specific
variables, such as `NEXTAUTH_URL` or `ROOT_URL`, must contain the intended URL in
the supplied Compose or environment file. A variable mapped this way records
the frontend address it was built from: when the fixed address of the frontend
on `net1` is changed in Proxmox VE, the next stack update or recreation writes
the new address in it, unless its value was changed by hand. A member whose
container runs with another value of such a variable than its record holds is
rebuilt by the update even when its image is unchanged, also after an update
that was undone. Other application URLs must be updated by hand.

Private members receive specific routes to their own stack's static frontend
addresses before the application starts. These routes stay inside the container's
network namespace and use the frontend's private address as the next hop. Native
update and recovery preserve their ownership records and rebuild the required
host configuration, including when a restore changes container IDs. Each start
routes the fixed address the frontend has on `net1` in Proxmox VE at that moment:
a frontend whose address was changed there is reached at its new address, and a
frontend without a fixed address gets no route, without stopping the member from
starting.

USB lines written by hand on a member of Immich, Nextcloud, Paperless or Tandoor
are the user's, as in any container: a member already rebuilt by a stack update
gets them back; one still in the configuration its adapter wrote stops the
operation before the stack is stopped instead of losing them. Only the lines of
the USB devices passed through the engine belong to it.

Repeated identical volume sources share one host directory, selected once;
separate configuration volumes stay independent. Host directories are not part
of a normal Proxmox container backup. Newly created private data volumes use the
imported image user unless an explicit volume owner, a user set in Proxmox or
PUID/PGID overrides it, the last of them winning. A volume an update or Modify
takes over from the previous container keeps its owner and mode; when its top
directory still has the owner of the previous application user, the files and
directories inside it that the previous user still owns take the new one too.
SELinux `z`/`Z` labels are reported as not applied on a non-enforcing host; an
enforcing host is refused rather than silently losing their protection.

An explicit Compose `stop_signal` overrides the image's stop signal through
`lxc.signal.halt`. Without it, the image signal stays unchanged, including when
Compose replaces its entrypoint. A worker sharing a web image may therefore
need its own declared stop signal. Native updates abort safely if a service
does not stop; they do not silently force termination to replace its disks.
Some programs ignore termination signals when running as PID 1. Setting a signal
does not add an init process or guarantee graceful shutdown; an explicit
`SIGKILL` requests forced termination, not a graceful stop.

A dependency declared with `service_completed_successfully` runs as a one-shot
job. Its original command must finish with a verified exit code of zero before
the dependent service starts. Such jobs are excluded from onboot and watchdog
restarts. Update and restore invalidate the completion proof when the image,
runtime configuration or recovery identity changes. A migration update is
refused when database or unclassified backend data lives in host directories
that the transaction cannot safely restore.
The native exit-status monitor currently accepts LXC 7.0.0, the verified protocol
version. Other versions refuse one-shot execution rather than treating a stopped
container as proof of success.

Before each native stack backup, the engine writes the validated original
installation record into every stopped member and reads it back. A missing or
unverifiable copy aborts the backup, so database and worker archives do not
silently lose the metadata needed to register the restored stack.

The bridges are local to the installation node; they are not a cluster SDN.
Unsupported network and runtime semantics are reported before installation.
Support for several services does not imply complete Docker Compose compatibility.
A `docker run` command or image reference is converted to Compose first and
follows the same importer.

Starting from this definition:

```yaml
services:
  app:
    image: ghcr.io/example/app:latest
    ports:
      - 8080:8080
    volumes:
      - ./config:/config
    environment:
      - TZ=Europe/Madrid
      - API_KEY=
    restart: unless-stopped
```

each key becomes a field of the oci-compose:

| Compose key | Field of the oci-compose | Result in Proxmox VE |
|---|---|---|
| `image` | `container_contract.image` | The image that is downloaded; its tag is resolved to a digest at each installation |
| `ports` | `container_contract.ports`, `first_run.endpoints`, `catalog_ui.launch` | The LXC has its own address, so the published port is not used: the service answers on the container port. The first TCP port is taken as the web address |
| `volumes` | `container_contract.volumes`, `proxmox.installer_profile.volume_preparations` | A container disk or a host directory for each path |
| `environment` | `container_contract.environment` | Variables of the LXC. A name that reads as a password, token or key is asked as a secret |
| `restart` | `container_contract.restart` | The watchdog is proposed by default |
| `mem_limit` | `proxmox.installer_profile.resources.memory_default_mb` | The memory proposed for the LXC |
| `cpu_shares` | `proxmox.installer_profile.resources.cpu_shares` | `cpuunits` of the LXC |
| `ulimits` | `proxmox.installer_profile.resources.rlimits` | `lxc.prlimit.*` |
| `shm_size` | `proxmox.installer_profile.tmpfs_mounts` | A tmpfs at `/dev/shm` of that size |
| `tmpfs`, `volumes` with `type: tmpfs` | `proxmox.installer_profile.tmpfs_mounts` | A volatile native LXC mount, with no persistent disk or host directory |
| `user`, `working_dir`, `entrypoint`, `command`, `hostname`, `group_add` | `proxmox.installer_profile.runtime` | The process the LXC starts, its user, directory and groups. LXC reads each argument whole between single or double quotes, so one argument cannot hold both kinds |
| `extra_hosts` | `proxmox.installer_profile.extra_hosts` | Entries of `/etc/hosts` in the container |
| `devices` | `proxmox.installer_profile.device_requests` | A `devN` entry for each device, confirmed during the installation |
| `runtime: nvidia` | `proxmox.installer_profile.device_requests` | The NVIDIA devices and the driver files of the host |
| `healthcheck` | `proxmox.installer_profile.startup_healthcheck` | The check of the first start. It runs during installations and updates, not continuously |
| `cap_add`, `sysctls`, `security_opt` | `proxmox.installer_profile.security` | Capabilities checked against the LXC model, `lxc.sysctl` entries and AppArmor or seccomp settings, each confirmed |
| `privileged` | `proxmox.security_profile` | The LXC stays unprivileged; the privileged mode is offered as an explicit choice |
| `network_mode` | `proxmox.installer_profile.network` | `host`, `bridge` and `default` all mean the network of the LXC, never the one of the Proxmox host |
| `stop_grace_period` | `proxmox.defaults.shutdown_timeout_seconds` | The time a shutdown waits |
| `labels`, `logging` | Kept in `container_contract.original_compose` only | Not applied: they are read by Docker tools |

What has no translation stops the installation and is named: `pid: host`, `configs`, external secrets, a `build` section without a published image, and shell substitutions such as `$(command)`.

Besides those fields, the converter writes the blocks that describe the translation itself: where the definition came from, the keys it understood, the adaptations it applied and the state of each validation. They are listed in [Blocks ProxMenux writes](#blocks-proxmenux-writes).

## The oci-compose, block by block

A complete oci-compose has around 550 lines, and most of them are written by the converter. One written by hand contains only what its author decides; ProxMenux completes the rest when it reads the file.

A file written this way describes one image. An application made of several images is read from its complete file, which carries the `compose_stack` block with its services.

Two files of [`examples/`](examples/) are used below. Both install the same as the entry of the catalog with the same name:

- [`jellyfin-official.oci-compose.json`](examples/jellyfin-official.oci-compose.json): two ports, an optional variable, three volumes with different owners, a GPU profile, a setting applied after the first start and a check of the service.
- [`duplicati-official.oci-compose.json`](examples/duplicati-official.oci-compose.json): two secrets generated during the installation and the credentials shown at the end.

The smallest valid file names the image and nothing else:

```json
{
  "kind": "proxmenux.oci-template",
  "container_contract": {
    "image": { "reference": "traefik/whoami:latest" }
  }
}
```

### `kind`

Always `"proxmenux.oci-template"`. It is how the file is recognised.

### `catalog_ui`: how the application is presented

```json
"catalog_ui": {
  "title": { "en_US": "Jellyfin Official" },
  "tagline": { "en_US": "Official Jellyfin image with optional VA-API or NVIDIA acceleration." },
  "category": "media",
  "icon": "https://raw.githubusercontent.com/linuxserver/docker-templates/master/linuxserver.io/img/jellyfin-icon.png",
  "website": "https://jellyfin.org/",
  "documentation": "https://jellyfin.org/docs/general/installation/container/",
  "repository": "https://github.com/jellyfin/jellyfin-packaging"
}
```

| Field | What it is |
|---|---|
| `title` | The name shown in the menu, in the notes of the container and in ProxMenux Monitor. The name of the installation is taken from it |
| `tagline`, `description` | One line and a longer text, shown on the page of the application |
| `category` | One of the keys of `catalog/categories.json`: `media`, `backup`, `network`, `databases`, `documents`, `downloads`, `sharing`, `monitoring`, `smarthome`, `security`, `ai`, `tools`, `misc` and the others listed there |
| `icon` | Address of the logo, used in the notes of the container and in the Monitor |
| `website`, `documentation`, `repository` | Links of the project. The installation shows the documentation link when it asks about an optional variable or names a service the application needs |
| `launch` | `scheme`, `port` and `path` of the web interface. `"port": null` declares a service with no web interface, together with an empty `first_run.endpoints` |

Without this block the title is taken from the name of the image and the category is `misc`.

### `container_contract`: what the image needs

This block is the equivalent of the service of a Compose file.

```json
"container_contract": {
  "service_name": "jellyfin",
  "container_name": "jellyfin",
  "image": { "reference": "jellyfin/jellyfin:latest" },
  "ports": [
    { "container_port": 8096 },
    { "container_port": 7359, "protocol": "udp", "required": false }
  ],
  "environment": [
    { "name": "JELLYFIN_PublishedServerUrl", "required": false,
      "prompt": "Optional published URL for Jellyfin" }
  ],
  "volumes": [
    { "container_path": "/config" },
    { "container_path": "/cache" },
    { "container_path": "/media", "default": "host-bind", "managed_volume": { "default_size_gb": 32 } }
  ],
  "restart": "unless-stopped"
}
```

**`image.reference`** is the only required field of the file: the image as it would be written after `docker pull`, with its tag. The registry, the repository and the tag are worked out from it.

**`service_name`** and **`container_name`** are the name of the service and the hostname proposed for the LXC. Without them both come from the title.

**`ports`**. One entry for each port the application listens on.

| Field | Default | What it is |
|---|---|---|
| `container_port` | — | The port inside the container. It is the one the service answers on |
| `protocol` | `tcp` | `tcp` or `udp` |
| `required` | `true` | `false` marks a port the application works without; the summary shows it as optional |

The first TCP port is taken as the web address unless `first_run.endpoints` says otherwise.

**`environment`**. One entry for each variable the installation sets.

| Field | Default | What it is |
|---|---|---|
| `name` | — | The name of the variable |
| `example` | empty | The value proposed. A variable with a value is installed with it in default mode and can be changed in advanced mode |
| `required` | `true` | A required variable with no value is asked in both modes. An optional one is offered in advanced mode, or in both modes with `enable_prompt` |
| `sensitive` | `false` | `true` asks the value hidden, asks it twice and redacts it in the installation and modification summaries |
| `mask_input` | `true` | For a sensitive variable, `false` asks the value visible and once, also when editing it. The summaries still redact it |
| `prompt` | the name | The text of the question |
| `container_address` | — | A value built from the address the container gets, written with the mark `@CONTAINER_ADDRESS@`, for example `"http://@CONTAINER_ADDRESS@"`. With a static address it is known before the installation; with DHCP it is resolved when the container gets its lease |

The variables the image itself defines are imported with it and are not written here.

An interactive, non-secret variable can declare a fixed list of `choices`.
The installer shows its normal selection menu in both default and advanced
mode; it saves the selected `value`, not its translated `label`. `example`
selects the initial entry and must match one of the values. Values must be
unique. Cancelling the menu cancels the installation.

```json
{
  "name": "VERSION",
  "example": "11",
  "required": true,
  "sensitive": false,
  "prompt": "Windows version",
  "choices": [
    { "value": "11", "label": "Windows 11 Pro" },
    { "value": "2025", "label": "Windows Server 2025" }
  ]
}
```

`choices` cannot be combined with a secret, `container_address` or
`prompt_user: false`. Recipes without `choices` keep their existing behaviour.

A choice can also declare `environment_defaults`, for example
`{"RAM_SIZE": "512M", "CPU_CORES": "1"}` for a legacy operating system.
These become the proposed values of variables declared **after** the selector;
advanced mode can still change them. They cannot target undeclared variables,
secrets, fixed variables, address substitutions or another selector. The saved
recipe is not modified by the choice.

For an optional secret, `enable_prompt` supplies a yes/no question in both
installation modes. Answering Yes requires the secret through a masked field;
answering No leaves it unset.

**`volumes`**. One entry for each path that has to survive an update.

| Field | Default | What it is |
|---|---|---|
| `container_path` | — | The path inside the container |
| `installation_choice` | see below | Where the path may go: `managed-volume` (a container disk), `host-bind` (a host directory) |
| `default` | `managed-volume` | The choice proposed |
| `managed_volume.default_size_gb` | 16, or 8 for a path with content of the user | The size proposed for the container disk |
| `managed_volume.backup` | `true` | Whether the disk is part of the backup of the container |
| `read_only` | `false` | Mounts the path read-only |

Where a path goes follows one rule. A path that holds content of the user, such as `/media`, `/downloads`, `/music` or `/backups`, is offered as a container disk or as a host directory, and the installation asks which. The list is in `catalog/volume-policy.json`. Every other path is state of the application and goes to a container disk without asking. Writing `"installation_choice": ["managed-volume", "host-bind"]` or `"default": "host-bind"` on a volume offers the host directory for a path that is not in that list.

### Host directory ID mappings

On Proxmox hosts that support per-mount `idmap`, an advanced installation can
configure **Mount user mapping (idmap)** for host directories. The same setting
is available in **Modify**. It is optional: an installation without a mapping
continues to use the normal unprivileged container IDs.

The first supported profile is a standalone, unprivileged, single-image
application with directory bind mounts on a supported local filesystem.
Managed volumes, application stacks, system mounts, directories containing
nested host mounts and NFS directories are not supported by this profile.
The container must use Proxmox's default unprivileged user namespace.
A host that cannot apply a saved mapping
refuses the operation instead of dropping the mapping.

For example, a container that writes as `0:0` can share a directory owned by
host user/group `2000:2000`:

```json
{
  "type": "host-bind",
  "source": "/srv/shared/downloads",
  "container_path": "/downloads",
  "backup": false,
  "read_only": false,
  "create_if_missing": true,
  "idmap": "u:0:2000:1;g:0:2000:1"
}
```

The Proxmox mount entry includes
`idmap=u:0:2000:1;g:0:2000:1`. A file written by container root is owned by
`2000:2000` on the host. For an application running as `1000:1000`, use
`u:1000:2000:1;g:1000:2000:1` instead. The editor offers root/container-user
presets and a custom mapping; the final review shows the selected mapping.

For images that support them, `PUID`/`PGID` select the application's user
inside its container; `idmap`
controls how that user corresponds to owners on this mount. An ACL grants
access but does not change the ownership of newly created files. An idmap
does not recursively change ownership or alter the container's global
`lxc.idmap`.

A new host directory is created with the mapped application UID/GID only
when both are explicitly covered by the mapping. An existing directory
keeps its owners and contents. Overlapping ranges, host UID/GID zero,
unsupported application identities and incompatible filesystems are
rejected before the operation changes the container. Review the effective
application user when using an image with its own `USER` or an entrypoint
that changes users.

The mapping is saved in `deployment.mounts` and preserved during image
updates, modification, recreation and restore of the OCI record. A Proxmox
backup still **does not contain host-directory data**: on another host,
restore or mount that directory separately at the recorded source path,
and ensure that the filesystem and Proxmox support the saved idmap.

**`restart`**. With `unless-stopped`, `always` or `on-failure`, the watchdog is proposed by default: an application that stops on its own is started again.
Its running history belongs to the installation UUID, not just the VMID. Before
restarting a guest, it rechecks the saved record and the live ProxMenux identity
under the registry operation lock. A stale record therefore cannot start an
unrelated guest or a temporary `oci-data-holder` that reused the same VMID.
Updates, removals, intentional stops and guests first seen stopped remain left alone.

### `first_run`: what is shown when the installation ends

```json
"first_run": {
  "endpoints": [
    { "label": "Jellyfin WebUI", "scheme": "http", "port": 8096, "path": "/",
      "source": "official-container-documentation" }
  ]
}
```

**`endpoints`** are the addresses printed at the end, written in the notes of the container and opened from the Monitor. Each one needs `label`, `scheme`, `port`, `path` and `source`, a free text that says where the address is documented. An empty list declares a service with no web interface: its ports are then shown as `IP:port` text and no link is offered.

**`credentials`** are the logins printed at the end. From the Duplicati example:

```json
"credentials": [
  { "label": "Duplicati web interface (password only)",
    "type": "configured-or-installer-generated",
    "username": "Not required (password only)", "password": null,
    "password_environment": "DUPLICATI__WEBSERVICE_PASSWORD",
    "change_required": false, "source": "duplicati-documentation", "retrieval": null }
]
```

| `type` | Meaning |
|---|---|
| `static-default` | A login the image documents, written in `username` and `password` |
| `configured-or-installer-generated` | The value of the variable named in `password_environment`, typed or generated during the installation |
| `runtime-generated` | A password the application prints at its first start; `retrieval` says how it is read |

### `proxmox.defaults`: the container that is proposed

```json
"proxmox": {
  "defaults": { "memory_mb": 2048 }
}
```

Only what differs from the defaults is written. The defaults are 2 cores, 1024 MB of memory, 512 MB of swap, an 8 GB rootfs, an unprivileged LXC with `nesting=1`, DHCP on `vmbr0`, the firewall on, and no start with the node. The fields are `cores`, `memory_mb`, `swap_mb`, `rootfs_size_gb`, `unprivileged`, `features`, `onboot` and `shutdown_timeout_seconds`. The storage and the bridge proposed are the ones of the node.

Compose tmpfs mounts are supported for individual images and for each member
of a multi-image stack. Both `tmpfs: /tmp` / `tmpfs: ["/tmp:size=512m,mode=1777"]`
and long `volumes` syntax (`type: tmpfs`, `target`, optional `read_only`,
`tmpfs.size` and `tmpfs.mode`) use the same native mount renderer. Supported
paths are `/tmp`, `/run`, their subdirectories, `/var/cache/` subdirectories
and `/dev/shm`; other paths remain blocked for review. Supported short options
are `size`, `mode`, numeric `uid`/`gid`, `rw`/`ro`, `nosuid`, `nodev` and `noexec`.
Unknown options, duplicate/overlapping mounts, and conflicts with persistent
volumes or `shm_size` are blocked rather than dropped.

Sizes are rounded up to MiB, as with `shm_size`. Without an explicit size,
the capacity is half the selected LXC RAM, not half the Proxmox host's RAM.
The confirmation summary shows each path and its capacity. The native default
is mode `1777`, owner `0:0`, `nosuid,nodev`; explicit numeric owners are guest
IDs mapped by the unprivileged LXC, not host IDs. For long syntax, quote octal
modes (for example, `mode: "1777"`) or use a YAML octal number.

Tmpfs contents disappear when the container stops; backups and updates retain
the mount configuration, not its files. Its pages count against the LXC memory
limit (and may use swap); setting a capacity reserves no memory and does not
increase that limit. Keep persistent data outside these paths and size large
uploads together with the application memory budget.

### `proxmox.installer_profile`: what Compose cannot say

This block holds the decisions of the installation. Each part is optional.

**`generated_sensitive_environment`**: secrets the installation generates.

```json
"generated_sensitive_environment": {
  "SETTINGS_ENCRYPTION_KEY": { "strategy": "token-hex", "bytes": 16, "prompt": false },
  "DUPLICATI__WEBSERVICE_PASSWORD": { "strategy": "token-hex", "bytes": 12, "prompt": true }
}
```

The variable is declared in `environment` with `"sensitive": true`. In default mode its value is generated. In advanced mode a variable with `"prompt": true` is asked, and left empty it is generated. The generated value is shown at the end when `first_run.credentials` names the variable.

**`volume_preparations`**: who owns each new volume.

```json
"volume_preparations": [
  { "container_path": "/config", "remove_lost_found": true,
    "owner_strategy": "mapped-root", "only_when_mount_type": "managed-volume" },
  { "container_path": "/media", "remove_lost_found": true,
    "owner_strategy": "mapped-application-user", "only_when_mount_type": "managed-volume" }
]
```

A new container disk is an empty filesystem owned by root that carries a `lost+found` directory. `owner_strategy` gives it to `mapped-root`, the root of the container, for an image that starts as root and takes ownership of its directories itself, or to `mapped-application-user`, the user the application writes with: the user of the image, replaced by the `user` of the oci-compose, then by `volume_owner`, then by a user or group set in Proxmox VE (`lxc.init.uid`, `lxc.init.gid`) and last by `PUID`/`PGID`-style variables. Without this list every volume is prepared for `mapped-application-user`. The preparation is made when the volume is created: a volume an update or Modify takes over from the previous container, or that a fast ZFS recovery clones back, keeps the owner and mode it has. When the application user changes, as with another `PUID` in Modify, a volume taken over follows the new user only while its top directory still has the owner of the previous one: the entries inside it the previous user still owns take the new owner or group, links are changed without following them and mounts below it are not entered, a bind of the same filesystem included; a volume whose path goes through a link, and an owner set by hand, stay as they are. A user or group the installer cannot use, such as a `PUID` that is not a number below 65536, stops the operation before the container is stopped.

**`startup_healthcheck`**: how the first start is checked.

```json
"startup_healthcheck": {
  "scheme": "http", "port": 8096, "path": "/System/Info/Public",
  "timeout_seconds": 180, "request_timeout_seconds": 10,
  "stability_seconds": 4, "verify_tls": false
}
```

The installation waits up to `timeout_seconds` for that address to answer, and then `stability_seconds` more to see that it keeps answering. Without this block the web address is checked, with any HTTP answer below 500 accepted, or that the container keeps running when there is no web address. A variable of `container_contract.environment` named after a port (`PORT`, `WEBUI_PORT`, `webUIPort`) whose `example` is the port of the check moves the check to the port the container runs with, read from the `env` property of Proxmox VE and from `lxc.environment.runtime` lines; `0` leaves only the check that the container keeps running. The same rule gives the port of the web addresses written in the notes of the container, printed at the end of the installation and registered in ProxMenux Monitor, from the variables of the record.

An update or a Modify starts from that check and asks the running application before it stops the container, from inside the network of the container: the check as it is, then the other scheme on the same port, then any HTTP answer below 500, then an answer in another protocol. The other scheme is skipped once the scheme of the check answers with an HTTP status. The first pass asks each way once; further passes repeat it for about 30 seconds. The first way the application answers is how the new container is checked, with the `timeout_seconds` of the recipe. An application that does not answer, while its container has been running for longer than that `timeout_seconds`, or a container that is stopped when the operation starts, only has to keep running afterwards. One started more recently, or one that could not be asked, keeps the check of the recipe. A Modify that changes the port or the path keeps its own and takes only the scheme and the answers accepted. What is learned is kept in the journal of the operation, so a recovery checks the restored installation the same way, and never in the record: the next operation asks again. An operation that is undone restores the installation even when the application does not answer, or the restored container does not start, and says so with the reason. The check that ProxMenux derives from the web address is saved marked as `derived` and is derived again at each operation, so changing only a port variable does not rebuild the container.

**`hardware_acceleration`**: the choice of GPU.

```json
"hardware_acceleration": {
  "prompt": "Hardware acceleration for Jellyfin",
  "default": "none",
  "profiles": [
    { "id": "none", "label": "No acceleration (CPU)", "device_requests": [] },
    { "id": "vaapi", "label": "Intel/AMD (VA-API)",
      "device_requests": [
        { "id": "vaapi-render", "kind": "character-device", "purpose": "vaapi",
          "path_prompt": "GPU render device", "host_path_default": "/dev/dri/renderD128",
          "container_path_strategy": "same-as-host", "mode": "0660", "deny_write": false,
          "gid_strategy": "host-device-gid",
          "environment": [
            { "name": "LIBVA_DRIVER_NAME", "prompt": "VA-API driver",
              "choices": ["auto", "radeonsi", "iHD", "i965"], "default": "auto", "omit_values": ["auto"] }
          ] }
      ] },
    { "id": "nvidia", "label": "NVIDIA (NVENC/NVDEC)",
      "device_requests": [
        { "id": "nvidia-runtime", "kind": "nvidia-runtime", "purpose": "nvidia-cuda-nvenc-nvdec",
          "device_selection": "all-requested-by-compose" }
      ],
      "environment": [ { "name": "NVIDIA_VISIBLE_DEVICES", "value": "all" } ] }
  ]
}
```

The installation shows one option for each profile the host can serve: a profile whose device is not on the host is not listed. Each profile declares the devices it passes and the variables it sets.

A profile whose image carries GPU code for some generations only says which ones, and is not listed on a host whose GPU is older:

| Field of a profile | What it is |
|---|---|
| `amd_gfx_targets` | The AMD generations the ROCm image has kernels for, as `gfx_target_version` numbers (`100300` is gfx1030). A GPU of the same family is offered as experimental, presented as the generation the image has |
| `nvidia_min_compute_capability` | The oldest CUDA compute capability the image runs on, as a string: `"7.5"` is Turing (RTX 20). It is read with `nvidia-smi --query-gpu=compute_cap`; the profile is offered when any NVIDIA GPU of the host reaches it, or when the driver does not report it. When the profile is not offered for this reason, the installation says which GPU the host has and what the image needs |

| Field of a device request | What it is |
|---|---|
| `kind` | `character-device` for a device node such as a render node, or `nvidia-runtime` for an NVIDIA GPU with the driver files of the host |
| `host_path_default`, `path_prompt` | The device proposed and the text that asks for it |
| `container_path_strategy` | `same-as-host` keeps the path of the host inside the container |
| `mode`, `gid_strategy` | The permissions of the device. `host-device-gid` reads the group from the device of the host, so no fixed `video` or `render` number is assumed |
| `environment` | Variables asked with the device, with `choices` and the values that are left unset (`omit_values`) |

A profile may also change the image, with `image`, for projects that publish one tag for each GPU vendor, and apply settings once the application is running, with `post_start_configurations`. In the Jellyfin example the VA-API and NVIDIA profiles write the transcoding and tone mapping settings to `encoding.xml` after Jellyfin creates it.

**Other parts of the profile.**

| Part | What it does |
|---|---|
| `completion_notes` | A list of texts printed when the installation ends, for what is left to do by hand |
| `external_services` | Names of services the application needs already running, such as `["MariaDB"]`. They are announced before the installation asks how to reach them |
| `generated_files` | Files written in the container before its first start, each with `container_path`, `content`, `owner` and `mode`. With `"only_if_missing": true` a file that already exists in a kept volume is not replaced |
| `volume_files` | Single files the application reads and writes outside its volumes, such as a settings file next to its code, kept inside a volume instead. Each entry has the `container_path` the application uses and the `volume_path` where the file is kept, inside a volume of the recipe. The container reaches the kept file through a link, so a new image does not take it back to its defaults. The volume starts with the file of the image; an update of an installation made before the recipe declared the file moves the one the old container kept into the volume, when the volume has none. A mount on the same path, such as a line added in Proxmox, holds the file instead. When the volume already holds a different file there, the file the old container kept is the one used, because it is the one the application read; what the volume held, also a link or a folder, is kept next to it with the suffix `.before-update` (or a numbered one, so an earlier copy is never overwritten), and the installer says so. A volume the host cannot write to, such as a share that maps root to another user, leaves the file in the container, with a warning. Only for recipes of a single container: a stack recipe that declares it is refused |
| `volume_owner` | `uid` and `gid` of the user the application writes with, when it is not the user of the image or the one its variables name |
| `tmpfs_mounts` | Volatile paths with a size and mount options. An optional `owner_strategy` sets ownership to `mapped-root`, `mapped-application-user` (using `uid`/`gid` or `PUID`/`PGID`-style variables), or `image-user` (the effective `lxc.init.uid`/`lxc.init.gid`); `mode` sets permissions. The exact `/run` path requires an owner strategy. |
| `non_persistent_image_volumes` | Paths the image declares as volumes that are left inside the rootfs |
| `volumes_from_rootfs` | Volumes of the recipe, each named by its `container_path`, that installations made before the recipe declared them kept in the rootfs. The next update or recreation of such an installation of the catalog, from the same application and image repository, adds the volume on the storage of its other volumes and moves into it what the old container kept at that path, with its owners and permissions, once the container is stopped. The volume is made bigger than its default size when that content needs it; the room of that content is counted with the backup, and the room of the volume on its storage is checked, before the container stops. A path the installation already mounts, at it, above it or below it, such as a mount point added in Proxmox VE, keeps that mount and nothing is moved. Applying the options of the current catalog template in Modify adds the volume the same way, without asking for it, and adding the volume in Modify to an installation that does not mount it rebuilds the container, which moves the content the same way. A recipe the user wrote and a stack are left as they are |
| `runtime`, `resources`, `security`, `device_requests`, `extra_hosts` | What the Compose keys of the [translation table](#from-a-compose-file-or-a-docker-run-command-to-an-oci-compose) become |

### `proxmox.security_profile`: privileges

Without this block the LXC is unprivileged with the default AppArmor profile. `"optional_privileged_lxc": true` offers the privileged mode as a choice that defaults to no; `"requires_privileged_lxc": true` asks for it with a confirmation that states the risk. A GPU, a USB device or a serial port are passed as individual devices and need neither.

### Blocks ProxMenux writes

These blocks are part of every complete oci-compose. They are not written by hand: when a file does not bring them, they are added as the converter writes them for the same image, ports, variables and volumes.

| Block | What it holds |
|---|---|
| `schema_version`, `id`, `status` | The version of the format, the identifier and the state of the review. `laboratory-validated` is given only by `catalog/verification.json`: a file that declares itself verified is read as not verified |
| `source` | Where the definition came from and when it was generated |
| `container_contract.original_compose` | The Compose file the oci-compose was translated from |
| `compose_stack` | The services of the application, their order and their private network. For one image it describes a single service |
| `compatibility` | The Compose keys that were understood and the blockers left |
| `proxmox.adaptations` | Each difference with Docker, its reason and its effect |
| `validation`, `lifecycle` | The state of each test and how updates are detected |

What the author writes always wins over what is added.

## Writing and testing an oci-compose

1. **Write the file.** Start from one of the [`examples/`](examples/) or from the smallest file above, and add the blocks the application needs. Any file of `catalog/apps/` or `catalog/curated/` is also a valid starting point.
2. **Take it to the node.** It can be pasted in the terminal, copied to the node, for example to `/root/oci-compose.json`, or published where the node can download it.
3. **Open OCI manager Apps** from the ProxMenux menu and choose *Install an image that is not in the catalog*.
4. **Choose how it is given**: *Paste an oci-compose in the terminal*, *Read an oci-compose from a file of this host* or *Download an oci-compose from an address*.
5. **Read the result.** A file with errors is not installed, and each error names the field:

   ```
   The oci-compose has errors:
     container_contract/ports: array
     container_contract/volumes/3/container_path: required
     first_run/endpoints/0: 'label' is a required property
   ```

   A file that is not valid JSON reports the line and the column of the fault.
6. **Review.** A valid file shows what it installs: image, web address, ports, persistent paths, the variables the installation asks for and the files it writes. The image is looked up in its registry, and its architectures are listed. Answering no leaves the node untouched.
7. **Install** with default or advanced settings. The installation is the one of any application of the catalog.
8. **Adjust.** Remove the test installation from *Manage installed OCI applications*, edit the file and read it again.

An oci-compose decides what is mounted and with which privileges, so the review says it before installing. Install only files that come from a source you trust.

The record of an installation, `/usr/local/share/proxmenux/oci/instances/<VMID>/oci-compose.json`, can be read the same way: only its `template` block is used, as it was installed, and none of the answers of that installation. That record also holds the values typed during the installation, passwords included, so it is not a file to publish as it is.

The checks of the engine run with:

```bash
cd oci
python3 -m unittest discover -s tests -p 'test_*.py'
```

`tests/test_install_from_oci_compose.py` checks, among other things, that the two files of `examples/` install what the catalog installs.

## Adding an application to the catalog

An application reaches the catalog in three steps.

1. **Suggest it** in the thread [Suggest an application for the OCI catalog](https://github.com/MacRimi/ProxMenux/discussions/440) with the image, the registry it is published in and the category.
2. **Try it.** Installing it from its Compose file or its `docker run` command shows whether the image runs as a native LXC. When it needs something Compose cannot say, an oci-compose written by hand lets that be tested as well. The file that worked, attached to the suggestion, is what the entry of the catalog is written from.
3. **Validate it.** An application tested for real is recorded in `catalog/verification.json` and shown as verified in the installer. [VALIDATION.md](VALIDATION.md) lists the verified applications and describes a test: install, check that it works, restart, update and remove.

---

The sections that follow are the design and laboratory notes of the engine.

## Design

- `catalog/index.json` is the lightweight application listing.
- `catalog/apps/<app>.json` is the canonical template for one image.
- `schemas/oci-template.schema.json` validates generated templates.
- `container_contract` preserves the official Compose contract and source text.
- `catalog_ui` contains neutral store metadata and attributes each image to its
  actual image repository or publisher.
- `first_run` records detected web endpoints, documented default credentials,
  and supported methods for recovering credentials generated at runtime.
- `proxmox` contains only native OCI/LXC translation and documented adaptations.
- A multi-image application remains one catalog entry and one user-facing
  installation. Its `compose_stack` creates one native OCI LXC per service,
  allocates a private network automatically and orchestrates dependencies.
- Discovery catalogs are never recorded as image authors or repositories in
  public templates.
- Imported store text keeps only `en_US` and `es_ES`; when Spanish is missing,
  `es_ES` falls back to English instead of retaining unused source locales.
- Distributions and deployment profiles remain separate entries. For example,
  `nextcloud` is the LinuxServer image, `nextcloud-official` is the official
  single-image deployment and `nextcloud-stack` is the laboratory-derived
  Nextcloud, PostgreSQL and Redis profile. The name `nextcloud-aio` is reserved
  for the distinct upstream All-in-One project.
- Hardware choices share one application image: LinuxServer `jellyfin` offers
  CPU, VA-API, AMD/OpenCL, Intel/OpenCL and NVIDIA in its installer profile.
  OpenCL choices use official LinuxServer mods, not separate image variants.
  See [Jellyfin GPU laboratory](docs/jellyfin-gpu-lab.md) for tested capabilities,
  native OCI device permissions and the distinction between VA-API, OpenCL
  and Vulkan tone mapping.
- Curated laboratory profiles can replace a duplicate discovery identifier.
  `jdownloader` uses the maintained JDownloader 2 image from jlesage and
  replaces the less clear discovered name `jdownloader2`; these are not two
  different generations of JDownloader.
- The curated `frigate` profile replaces the generic discovered deployment and
  preserves the AMD VA-API and OpenVINO CPU choices. The installer keeps the
  official rolling `stable` image intact; package substitutions require a
  separate validation on stable hardware and are not enabled automatically.
- The curated `paperless-ngx` profile translates the official PostgreSQL
  Compose into three native LXCs: Paperless-ngx, PostgreSQL and Valkey. Private
  state uses backed-up Proxmox volumes, while `consume` and `export` can use
  either managed volumes or host directories shared with scanners and other
  applications.
- The curated `rclone` profile uses a two-phase workflow. Installation starts
  the official authenticated WebUI so the user can create and authorize a
  private remote. The separate `rclone-mount` action then validates that remote,
  enables the official FUSE mount and publishes distinct read/write and
  recursively read-only paths for other native LXCs.

- The curated `stopliga` profile uses the developer-published image with the
  UniFi backend. It requires a local API key and an existing VPN Client network;
  it has no web interface. `/data` preserves state as UID/GID 10001 and `/tmp`
  is a bounded native tmpfs. `STOPLIGA_DRY_RUN=true` previews routing changes.
  The profile keeps the native LXC rootfs and security defaults; it does not
  claim Docker's read-only rootfs or `cap_drop: ALL` hardening. Omada and OPNsense
  are upstream backends, not configured or runtime-validated by this profile.

## Catalog maintenance

The catalog is generated rather than written by hand. A contributor adding an
application runs the orchestrator directly from this directory:

```bash
export PYTHONPATH=src
python3 -m proxmenux_oci sync
python3 -m proxmenux_oci list --filter sonarr
python3 -m proxmenux_oci generate sonarr
python3 -m proxmenux_oci show sonarr
GITHUB_TOKEN=github_pat_xxx python3 -m proxmenux_oci generate-all
```

`generate` writes one application's template from its published recipe; `show`
prints what the installation would create, which is the fastest way to see
whether a translation came out right before installing anything.

It needs `python3-yaml` and `python3-jsonschema`. On Debian and Proxmox both
are distribution packages; install them with APT before generating the catalog.

`GITHUB_TOKEN` is optional and only raises the public API rate limit, which the
full `generate-all` pass reaches. Never commit a token; `.env` files are
ignored.

## Safety boundary

Automatic installation is allowed only when every Compose behavior has a
reviewed and tested native Proxmox translation. Multi-image applications are
modeled as one installation; generic stacks remain blocked until their native
multi-LXC orchestrator is implemented and validated, while curated Immich,
Nextcloud and Paperless-ngx stacks have dedicated orchestrators. Privileged
mode and relaxed AppArmor/seccomp profiles require an explicit high-risk
confirmation. Security requirements are classified by capability instead of
assuming that every Compose `privileged: true` is an image requirement:

- `requires_privileged_lxc` is reserved for a reviewed profile whose native
  LXC adaptation has proved that broad privilege is necessary.
- `optional_privileged_lxc` records an upstream compatibility request. The
  installer keeps the LXC unprivileged by default and offers the broader mode
  only after explicit confirmation.
- GPU, USB and serial hardware are passed as individual Proxmox devices and do
  not imply a privileged LXC.
- Required Compose AppArmor/seccomp relaxations need explicit confirmation.
  Relaxations marked `#optional` remain disabled by default and are offered as
  individual compatibility choices instead of being labeled as mandatory.
- `pid: host` is tracked separately as host PID namespace access. It remains
  blocked until a safe native LXC translation is validated; it must never be
  mislabeled as ordinary GPU access or silently promoted to privileged mode.

Before creating an LXC, the installer shows the installation summary with every
secret masked and asks for confirmation: `Install with this configuration?` in
the menu and `Install? [Y/n]` in the `install` command; Enter confirms. Remote credentials are
handled by normal SSH; they are never placed in a template or command argument.

Image downloads run in a pseudo-terminal when `script` is available, allowing
Skopeo layer progress to remain visible. The final result lists the detected IP,
one complete URL per documented web endpoint, and any public default login from
the upstream LinuxServer `Application Setup` section. Non-web service ports are
not presented as browser URLs. Public default passwords should be changed after
the first login.

Some images do not publish a static password. For example, qBittorrent prints a
temporary password for `admin` during startup. When this behavior is explicitly
documented upstream, the installer enables a short-lived native LXC console log
for the first boot, extracts the password, removes the log and its temporary
configuration, and prints the credential in the terminal. The generated secret
is never written back to the reusable catalog JSON or to Proxmox metadata.

When run as root directly on a Proxmox node, destination `auto` selects local
execution and does not open an SSH connection back to the same node. Outside
Proxmox, specify `root@<node-address>` using `--host` or the interactive prompt;
the installer never assumes a laboratory address.

## Native Proxmox behavior

Proxmox VE 9 imports OCI `Entrypoint`, `Cmd`, `Env`, `User`, `WorkingDir` and
`StopSignal` when `pct create` extracts the OCI archive. The installer preserves
that behavior and only overlays values explicitly present in Compose.

Proxmox VE 9.2 cannot extract the tested OCI archive directly as a privileged
LXC. When a reviewed profile explicitly requires privileges, the installer
imports it with the standard unprivileged idmap, converts ownership before the
first start while preserving extended attributes, and only then switches the
native LXC configuration to privileged mode. This conversion is never applied
without the user's high-risk confirmation.

Compose `stop_grace_period` is recorded as the timeout for ProxMenux-managed
`pct shutdown` operations. It is not mapped to Proxmox `startup.down`, because
that field controls sequencing between guests rather than the CT stop timeout.

Persistent paths can be installed as:

- Proxmox-managed `mpN` volumes with the image's original container path and
  `backup=1` by default.
- Existing host bind mounts for data intentionally shared with other LXCs.
- Omitted mounts only when LinuxServer marks them optional.

When a host bind is selected, the installer proposes
`/mnt/oci-shared/<application>/<volume>`. Missing data directories are created
automatically with ownership mapped for the unprivileged LXC; existing
directories are never re-owned. System files and runtime sockets are excluded
from automatic creation.

Hardware devices keep their host path and obtain their numeric GID directly
from the selected host device; ProxMenux does not assume fixed `video` or
`render` group IDs. NVIDIA profiles additionally require a working host driver
and NVIDIA Container Toolkit. At installation time, `nvidia-container-cli`
supplies the current device, binary, firmware and driver-library inventory;
ProxMenux translates it to native Proxmox `devN` entries and read-only LXC file
mounts, including the compatibility links expected by the image. No driver
version or library list is hardcoded in the template.

Compose `network_mode: host` means the network namespace of the dedicated LXC,
not the Proxmox host network. `bridge` and `default` use the same native LXC
model because no Docker NAT layer exists. Recognized `cap_add` values are
checked against the LXC capability model instead of using `lxc.cap.keep`, which
would accidentally remove other capabilities. WireGuard images that request
`SYS_MODULE` preload and verify the `wireguard` kernel module on the Proxmox
host while keeping the LXC unprivileged.

Namespaced IPv4/IPv6 Compose sysctls are written to an LXC include profile in
`/etc/pve/lxc/<VMID>.proxmenux-sysctls`; this is required because Proxmox 9.2
does not accept arbitrary network sysctl keys directly in the managed CT
configuration. The profile is stored on the Proxmox cluster filesystem and is
removed on a failed installation. Cross-host backup/restore validation remains
pending, like the versioned NVIDIA host-driver mounts.

`seccomp:unconfined` uses a valid empty LXC denylist profile, never `/dev/null`.
`apparmor:unconfined` is applied with its native LXC directive, and
`no-new-privileges` maps to `lxc.no_new_privs`. Docker's `label:disable` and
logging drivers remain source metadata because the native LXC runtime has no
Docker SELinux label or Docker log object. Compose supplementary groups are
resolved from the image's `/etc/group` and applied through `lxc.init.groups`.

The current laboratory implementation records versioned NVIDIA driver paths in
the LXC configuration. After updating the NVIDIA host driver, those mounts must
be regenerated before affected LXCs are started. Automatic profile refresh is
part of the future update lifecycle and is not yet implemented.

For multi-image applications, users choose only normal deployment values such
as storage destinations, frontend network and shared data paths. ProxMenux must
reserve all VMIDs atomically, create the dependency network, assign internal
addresses and service aliases, generate shared secrets, create every LXC and
start dependencies in health-checked order. Private configuration and database
paths use Proxmox-managed volumes with backup enabled; only intentionally shared
user data uses host bind mounts.

Validated multi-LXC installers attach an official Proxmox hookscript to the
main LXC. ProxMenux only creates this lifecycle configuration during
installation; no ProxMenux daemon remains running. On every later `pre-start`,
Proxmox starts any stopped dependency in declared order and waits for its
healthcheck before allowing the main LXC to start. Stopping the main LXC does
not implicitly stop its dependencies, so a restart cannot interrupt a database
or cache before the application has shut down.

Host bind paths selected by the user are created when missing and need an
independent backup policy; no shared path is created unless `host-bind` was
chosen. The default LXC is unprivileged and uses an 8 GB thin-provisioned
rootfs.

Unmanaged images (including scratch images) do not receive DNS files from Proxmox’s OS setup. Before their first start, the installer supplies missing `/etc/resolv.conf` and `/etc/hosts` using the Proxmox DNS/search settings or the host resolver. A host loopback stub uses systemd-resolved’s upstreams for a dedicated container network. Existing files, image symlinks, explicit mounts and `.pve-ignore.*` markers are preserved. Files are prepared on creation/recreation before Compose host aliases are appended.

## Validation lifecycle

Generated templates start as `generated-unvalidated`. Promotion requires:

1. Clean installation.
2. Application health check.
3. Restart persistence.
4. Proxmox backup and restore.
5. Image replacement with persistent volumes preserved.
6. Review of every platform adaptation and unsupported feature.

Real tests are recorded in `catalog/verification.json`, which the catalog
reads when it loads and applies on top of the generated templates and the
overlays, so a new entry shows without regenerating and a regeneration keeps
it: `"status": "laboratory-validated"` for an application tested in the
ProxMenux lab, or `"community_tested": {"by": "<GitHub user>", "date":
"<YYYY-MM-DD>", "report": "<link to the report>"}` for one tested by the
community. Both show as verified in the OCI installer.

[VALIDATION.md](VALIDATION.md) lists the verified applications and explains
how to take part. It is generated from `catalog/verification.json` with
`python3 .github/scripts/oci_validation.py render`, and CI checks that it is
current.

The mini changelog comes from the LinuxServer README `Versions` section. At
installation, the architecture-specific registry digest and image labels are
recorded back into the local app JSON for future update comparisons.

## Generic multi-LXC installer

### Choosing container IDs

The Base VMID field still proposes a consecutive block. In **Advanced Mode**,
the optional **Choose a VMID for each service?** step lets you replace those
proposals, for example with `210` for the application, `215` for its database
and `220` for its cache. This is available for generic/custom Compose stacks,
Immich, Nextcloud, Paperless, Tandoor and the Arr suite. Default installation
and declining the extra step keep the existing consecutive allocation.

The deployment saves the complete selection in `service_vmids`, keyed by
service name. The installer rejects missing, duplicate, out-of-range or occupied
IDs before creating containers, checking both VMs and LXCs throughout the
cluster. Allocation remains serialized on this node; Proxmox's own creation
checks handle races with other nodes or tools. Private IP addresses and startup
order still follow service roles, independently of the chosen IDs. Existing
update, Modify and recovery operations use the recorded member IDs.

The generic stack compiler now handles an application with official PostgreSQL
and Redis/Valkey dependencies. It reuses `install_oci.sh` for image verification
and native OCI import. Docmost and Blinko are the first eligible catalog entries;
real installation and restart validation of this new driver remain pending.
Each other stack records its unresolved semantics in `proxmox.generic_stack_review`.

The compiler resolves generated secrets once per stack and binds PostgreSQL URL
credentials to the named database service. The installer allocates a private
network, writes service aliases, creates data volumes with the image's initial
files and ownership, and registers the Proxmox dependency hook before starting
the main LXC. It replaces example localhost public URLs with the assigned LAN IP
after a successful first boot and performs a graceful restart to apply them.
Using a stable DHCP lease or a domain is necessary if that address later changes.
For the rolling official PostgreSQL image, legacy `/var/lib/postgresql/data`
mounts become `/var/lib/postgresql`, preserving its versioned data directory.

Allocation is serialized among ProxMenux installers on the node; native `pct`
creation checks still arbitrate collisions with concurrent external operations.
A failed generic stack keeps completed LXCs and their volumes for diagnosis.
After a partial failure, inspect these resources before starting a new install.
No claim of atomic cross-cluster allocation or coordinated backup is made.
The hook snippet and `/etc/pve/priv/proxmenux-stack-<vmid>.json` are host artifacts;
back them up separately and remap VMIDs/recreate the bridge when restoring a
whole stack on another host. A normal LXC backup alone does not package these
host artifacts. This restoration workflow is still pending validation.

### Suite Arr (selectable media stack)

The `suite-arr` catalog entry offers Prowlarr, Sonarr, Radarr, qBittorrent,
Lidarr, Bazarr, SABnzbd, Seerr and Unpackerr. The first four are checked by
default. A separate single-choice menu offers Jellyfin (default), Plex, Emby
or no media server. Only selected services are created.
It reuses individual image templates, including the official Seerr and Unpackerr
images. Each `/config` (Seerr: `/app/config`) is a separate managed Proxmox volume
with backup enabled. Media applications share a user-selected host directory at
`/data`; media is not included
in container backups. New media directories receive mapped UID/GID 1000 ownership;
existing directories and their permissions are not recursively changed.

Web applications have LAN access and a private address for inter-service APIs.
Unpackerr has only a private address and no WebUI. Its initial start is deferred
until the selected Arr apps have generated API keys, then official `UN_*`
environment variables are persisted in its LXC config. Subsequent starts are independent and controlled by Proxmox onboot on each LXC.
Save the LXC configuration alongside application-volume backups.
The installer reads generated API keys, creates media root folders, and connects
selected Sonarr/Radarr instances to Prowlarr using its API schema. It does not
patch application binaries, add indexers, download content, disable authentication,
or install a VPN. First-login Arr authentication, indexers and quality profiles
still require user configuration. If qBittorrent is not selected, the download
client also needs manual configuration.

The shared tree is `downloads/{tv,movies,music,incomplete,usenet,usenet-incomplete}`
and `media/{movies,series,music}`. Subtitles reside beside their media files.
SABnzbd's new persistent config sets both incomplete and complete download paths
under `/data`; no download content defaults to the container rootfs.
Jellyfin retains its 4 cores, 4096 MB RAM, 16 GB config volume and hardware selector.
Other media servers retain their image's hardware options. Accounts/library setup,
Seerr and Bazarr connections, Lidarr profiles/root folder/download client, SABnzbd
Usenet credentials/client connections and subtitle providers still require user
configuration. These integrations are not claimed as automatic. Gluetun/VPN is
explicitly deferred, not installed or advertised as protecting traffic.

Seerr preserves the upstream non-root image user. Its documented security settings
map to `lxc.no_new_privs: 1` and `lxc.cap.keep: none` after clearing inherited drop
entries. All-capability removal is incompatible with requested additional capabilities.

With qBittorrent selected, the user chooses the password for `admin`. The installer
copies the image's own default configuration into its new `/config` volume and
sets the upstream PBKDF2-SHA512 password hash; existing config is never overwritten.
No image files are patched. The API configures `/data/downloads/`, its `incomplete`
subdirectory, and selected `tv`/`movies` categories. Sonarr/Radarr download clients
are tested before saving. All apps use the same paths, with no remote path mappings.
Login accepts the legacy HTTP 200/`Ok.`/`SID` response or the qBittorrent 5.2
HTTP 204/empty-body/`QBT_SID_<port>` response. A protected preferences request must
also succeed before any settings are changed. The password is masked in deployment
previews and returned in the final terminal credentials; protect terminal output.
It is stored hashed in qBittorrent and by the Arr apps in their private databases.

Suite Arr has no primary container, dependency hook or lifecycle contract. The
installer starts each selected application once to perform initial setup; that
one-time sequence does not couple future starts or stops. The user's onboot
choice is applied to each LXC individually. True dependent stacks (Immich,
Nextcloud and generic multi-image stacks) retain their existing hook lifecycle.
Failure preserves created containers/data. The suite remains unvalidated by a
complete real installation; tests cover compilation, independent startup and APIs.

### Common dependency profiles

The generic stack compiler also supports official `mariadb`, `mongo` and
`getmeili/meilisearch` dependencies. It uses MariaDB's bundled
`healthcheck.sh --connect --innodb_initialized`, MongoDB's `mongosh` ping, and
Meilisearch's `/health` endpoint. Missing implicit data volumes are materialized
as backed-up Proxmox volumes at their official paths; dependencies stay on the
private network with no LAN interface. The Proxmox host can still reach them.

Per-stack `stack_environment_overrides` and `stack_generators` in catalog overlays
correct imported metadata without editing upstream images. Monica gets a 32-byte
base64 application key and a boolean random-root-password switch. Linkwarden gets
boolean credential login and a storage path matching its persisted volume.
Petio's setup should use MongoDB host `mongo`, port `27017`; Plex credentials remain
user-provided. No third-party API credentials are fabricated.

These profiles enable `monica-official`, `petio` and `linkwarden` as installable,
not runtime-validated. Latest image tags remain selected; compatibility between
current upstream releases, initial application setup and restart/restore need
real laboratory testing. In particular, current MongoDB images require compatible
CPU instructions. Profiles do not grant LAN access to database services, enable
unattended upgrades or promise that a new database major version can reuse an old
data directory without migration.

### RomM and optional external credentials

RomM now uses the common MariaDB profile and binds `DB_PASSWD` to the same
installation-generated value as `MARIADB_PASSWORD`. Root credentials remain
independent. The overlay declares optional IGDB, ScreenScraper and SteamGridDB
credential groups via `stack_optional_environment`. They are requested only if
selected; skipped providers have no fabricated credentials. Entered secrets are
preserved literally (including dollar signs) and hidden in deployment summaries.
All five RomM data/configuration volumes default to backed-up private storage;
users may explicitly select shared host directories.

RomM remains installable without runtime validation. The hook starts dependencies
before the main application but does not implement Compose's propagation of an
explicit dependency restart to RomM. Upstream latest versions, first-run setup
and restart/restore behavior still need real installation testing.

### Teable and authenticated Redis

Teable uses three OCI LXC services: the app, PostgreSQL and Redis. The overlay
replaces the malformed imported Redis argument with a reviewed three-argument
`redis-server --requirepass` command, preserving the image entrypoint. The Redis
server password, `REDISCLI_AUTH` and Teable's Redis URI share one generated value.
Only this explicit authenticated Redis command profile is accepted; arbitrary
custom dependency commands remain blocked.

Redis healthchecks now require an exact `PONG` response. The hook does not embed
the password: the authenticated check obtains `REDISCLI_AUTH` inside the LXC.
Credentials remain readable to administrators in native runtime configuration.
A Compose internal network's `name` is treated as a label, not a fixed Proxmox
bridge name; external networks and custom IPAM remain unsupported by this driver.
Teable is installable but not yet runtime-validated; tests include a fake Redis CLI
that returns authentication errors with exit code zero, plus successful PONG.

### LinuxServer multi-image definitions and Kimai

The README converter now retains the full Compose stack instead of only the main
image and dependency names. Translation blockers remain until the generic driver
supports the full stack. Kimai reuses LinuxServer's own MariaDB image and its
/config persistence. Its generated database password matches DATABASE_URL;
readiness executes an authenticated SELECT 1 rather than merely checking a port.
The app uses Doctrine's automatic server-version detection and allows IPv4 host
names for the initial LAN deployment. Configure a specific domain when adding a
reverse proxy. Completion prints upstream instructions for creating the first
administrator inside the Kimai LXC; no default account is invented.

Kimai is installable but runtime-unvalidated. Diskover remains blocked: its
upstream example includes an Elasticsearch dependency and a privileged helper
changing host vm.max_map_count. Host kernel settings and Elasticsearch version
compatibility need separate review, not silent removal of these requirements.

### Native Compose resource limits

`mem_limit` now supplies the editable Proxmox RAM default (MiB rounded upwards,
minimum 16 MiB). A conflicting `deploy.resources.limits.memory` remains blocked
for review. Swap is still an independent Proxmox setting, not a claim of exact
Docker swap defaults. `ulimits` maps soft/hard values to native `lxc.prlimit.*`;
`-1` becomes `unlimited`. Invalid resource names, malformed values, duplicate
remote entries and soft limits greater than hard limits are rejected. The
installation summary shows these limits, including per-service stack limits.

No host sysctls, service-manager limits or privileges are silently changed to
make a requested limit succeed. LXC/kernel restrictions still apply. In
particular `nproc` is per real UID, not per container, and is not a replacement
for a cgroup PID limit. Reference: https://linuxcontainers.org/lxc/manpages/man5/lxc.container.conf.5.html

Diskover and RagFlow no longer carry the generic mem_limit/ulimits translation
blockers, but remain unavailable for automatic installation until their other
dependencies, healthchecks and host requirements are adapted. Diskover retains
Elasticsearch 7.17.22 in `original_compose`; the normalized candidate follows the
catalog's `latest` policy. Compatibility and tag availability therefore require
review before promotion, not an unverified Elasticsearch upgrade. The full Compose is now preserved in the active JSON,
as it already is when regenerating from the LinuxServer README.

### Host monitors: experimental native profile

Glances offers an isolated alternative when host access is declined: an
unprivileged LXC with its own IP, default AppArmor, no host mounts, and no extra
capabilities. It monitors only itself, not Proxmox. The final summary states this
scope explicitly. `GLANCES_OPT=-w` remains automatic in either mode. Netdata's
host profile still requires acceptance; this fallback applies only to Glances.

Glances and Netdata have an installable `host_monitor` profile, tested on amd64
Proxmox 9.2.18 on 2026-09-14. Both expose host CPU/RAM/process metrics and survive
a shutdown/start cycle. Netdata also exposes LXC cgroup charts and preserves its
registry identity in a managed volume. Observed image digests and versions are
recorded in each template; rolling tags and arm64 are not universally validated.

The profile uses a privileged LXC, explicitly inherits host PID and
network namespaces, and uses unconfined AppArmor. It requires informed consent;
a compromised monitor could affect the host. Its endpoint uses the host IP and
host firewall, with a port-conflict check before image download. Do not expose
these unauthenticated dashboards to untrusted networks. The host firewall rule is
added only by the installation; an update or recreation keeps it as it is, also
when the bridge or its subnet changed since.

Only the monitor's LXCFS mount hook is cleared, to avoid reporting container
CPU/RAM limits as host metrics. Proxmox pre-start/autodev/post-stop hooks are
retained. No Docker socket or host root filesystem is mounted. Netdata's native
`/host` paths receive read-only proc/sys/identity mounts, and its three private
data directories remain managed volumes included in backup. Full filesystem,
SMART, Docker inventory and GPU monitoring are not implied by this profile.
The host cgroup mount is explicitly bound read-only below `/host/sys/fs/cgroup`.
CPU consumption is bounded with `cpulimit` rather than a restricted CPU affinity,
so the monitor sees the host's real processor count.

Proxmox does not accept `lxc.namespace.share.*` directly in CT configuration.
The installer uses supported `lxc.include` referencing the static companion
`/etc/pve/proxmenux/host-monitor`. `/etc/pve/proxmenux` is the same on every node
of a cluster, unlike `/etc/pve/lxc`, which is the folder of the local node, so a
migrated container finds it. It is NOT included in a CT vzdump: copy it when
restoring outside the cluster, in addition to restoring managed volumes.
Installations made before this keep `/etc/pve/lxc/proxmenux-host-monitor`. Full restore/image replacement
have not been tested. No custom supervisor or image entrypoint is introduced.

DeepSeek OCR remains deferred at the user's request: registry inspection on
2026-09-14 found only `v2.2.0` for both IceWhaleTech images and no `latest` tag.
No fixed-version exception or deployment has been introduced.

## Automatic catalog refresh

OCI Manager opens with its local catalog and checks for new applications and recipes in the background. **Refresh catalog** repeats the check manually. See [Automatic catalog refresh](CATALOG-REFRESH.md) for caching, channels and compatibility.
