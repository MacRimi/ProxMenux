"""Names owned by the OCI image cache, without loading or changing its state."""
import re

NAME = re.compile(r'(?:proxmenux-update-[a-z0-9]+-[0-9a-f]{64}'
                  r'|(?:image|linuxserver)-[A-Za-z0-9._-]+_[a-z0-9]+_[0-9a-f]{16})\.tar')
GROUP = re.compile(r'(?:image|linuxserver)-[A-Za-z0-9._-]+')
INSTALL_ARCHIVE = re.compile(r'((?:image|linuxserver)-[A-Za-z0-9._-]+)_[a-z0-9]+_[0-9a-f]{16}\.tar')


def is_oci_archive(name):
    return isinstance(name, str) and NAME.fullmatch(name) is not None


def archive_group(record):
    """The name its installer gave the archives of a member of a dedicated
    stack, which is not its template id; None when the record does not say."""
    deployment = record.get('deployment') if isinstance(record, dict) else None
    if not isinstance(deployment, dict):
        return None
    group = deployment.get('archive_group')
    if isinstance(group, str) and GROUP.fullmatch(group):
        return group
    volume = deployment.get('archive_volume')
    if not isinstance(volume, str):
        return None
    match = INSTALL_ARCHIVE.fullmatch(volume.rsplit('/', 1)[-1].rsplit(':', 1)[-1])
    return match.group(1) if match else None
