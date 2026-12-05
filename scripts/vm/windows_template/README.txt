ProxMenux - Windows template with Cloudbase-Init
================================================

1. Finish installing Windows and set it up as every clone should start:
   updates, programs, settings.
2. Run ProxMenux-Template.cmd from this disc and accept the administrator
   prompt. It installs the VirtIO drivers and the QEMU guest agent from the
   VirtIO disc, installs and configures Cloudbase-Init, and runs Sysprep.
   Windows shuts down when it ends.
3. In ProxMenux, turn the stopped machine into a template:
   Create VM > Windows > Convert prepared VM into template,
   or the Monitor: VMs & LXCs > Create VM from cloud image or template
   > Template (Linux or Windows) > Convert to template.

Each clone of the template takes its name, the password of the user set when
the machine was prepared, its network and its SSH keys from the Cloud-Init
settings of Proxmox VE. The first boot of a clone restarts once to apply its
name.

Log of this preparation: C:\Windows\Temp\proxmenux-template.log
