#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ProxMenux OCI Manager

Manages deployment and lifecycle of OCI container applications using Proxmox VE 9.1+
native LXC from OCI images functionality.

Usage:
    - As library: import oci_manager; oci_manager.deploy_app(...)
    - As CLI: python oci_manager.py deploy --app-id secure-gateway --config '{...}'
"""

import base64
import json
import logging
import os
import re
import secrets
import shlex
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote

# Note: We use a simple XOR-based encryption for local token storage
# This avoids the cryptography dependency which has Python version compatibility issues
# (PyO3 modules compiled for specific Python versions cause ImportError on different versions)
ENCRYPTION_AVAILABLE = False

# Logging
logger = logging.getLogger("proxmenux.oci")

# =================================================================
# Paths
# =================================================================
OCI_BASE_DIR = "/usr/local/share/proxmenux/oci"
CATALOG_FILE = os.path.join(OCI_BASE_DIR, "catalog.json")
INSTALLED_FILE = os.path.join(OCI_BASE_DIR, "installed.json")
INSTANCES_DIR = os.path.join(OCI_BASE_DIR, "instances")

# Source catalog shipped with ProxMenux, inside the OCI engine
SCRIPTS_CATALOG = os.path.join(OCI_BASE_DIR, "engine", "addons", "secure-gateway.json")
LEGACY_SCRIPTS_CATALOG = "/usr/local/share/proxmenux/scripts/oci/catalog.json"
DEV_SCRIPTS_CATALOG = os.path.join(os.path.dirname(__file__), "..", "..", "oci", "addons", "secure-gateway.json")

# Encryption key file
ENCRYPTION_KEY_FILE = os.path.join(OCI_BASE_DIR, ".encryption_key")

# Preferred storage for templates; another active one is used when it is
# disabled, as `local` is on a BTRFS installation.
DEFAULT_STORAGE = "local"

# Default storage for rootfs (will be auto-detected)
DEFAULT_ROOTFS_STORAGE = "local-lvm"

# VMID range for OCI containers (9000-9999 to avoid conflicts)
OCI_VMID_START = 9000
OCI_VMID_END = 9999

# Container configs of this node, read straight from pmxcfs
LXC_CONF_DIR = "/etc/pve/lxc"

# Identity of a container deployed here, kept in its Notes and in the
# registry. A VMID alone can be reused by another guest.
IDENTITY_RE = re.compile(r"proxmenux-managed-app=([0-9a-f-]{36})(?![0-9a-f-])")
IDENTITY_OK = "ok"          # the container carries the identity of the entry
IDENTITY_ADOPT = "adopt"    # no identity yet, but hostname and config match
IDENTITY_GONE = "gone"      # no container with the VMID on this node
IDENTITY_OTHER = "other"    # another guest holds the VMID
IDENTITY_UNVERIFIED = "unverified"  # only hostname or config match: the user decides
IDENTITY_UNKNOWN = "unknown"
# Mark of a container of OCI manager Apps: never one of these apps.
OCI_ENGINE_MARK_RE = re.compile(r"proxmenux-instance=[0-9a-f-]{36}(?![0-9a-f-])")
_IDENTITY_LOCK = threading.Lock()


# =================================================================
# Encryption Functions for Sensitive Data
# =================================================================
def _get_or_create_encryption_key() -> bytes:
    """Get or create the encryption key for sensitive data."""
    if os.path.exists(ENCRYPTION_KEY_FILE):
        with open(ENCRYPTION_KEY_FILE, 'rb') as f:
            return f.read()
    
    # Generate a 32-byte random key
    key = secrets.token_bytes(32)
    
    os.makedirs(os.path.dirname(ENCRYPTION_KEY_FILE), exist_ok=True)
    with open(ENCRYPTION_KEY_FILE, 'wb') as f:
        f.write(key)
    os.chmod(ENCRYPTION_KEY_FILE, 0o600)
    
    return key


def encrypt_sensitive_value(value: str) -> str:
    """
    Encrypt a sensitive value using XOR with a random key.
    Returns base64-encoded string with 'ENC:' prefix.
    
    Note: Uses XOR encryption which is sufficient for local token storage
    and avoids cryptography library compatibility issues across Python versions.
    """
    if not value:
        return value
    
    key = _get_or_create_encryption_key()
    value_bytes = value.encode()
    encrypted = bytes(v ^ key[i % len(key)] for i, v in enumerate(value_bytes))
    return "ENC:" + base64.b64encode(encrypted).decode()


def decrypt_sensitive_value(encrypted: str) -> str:
    """Decrypt a sensitive value."""
    if not encrypted or not encrypted.startswith("ENC:"):
        return encrypted
    
    encrypted_data = encrypted[4:]
    key = _get_or_create_encryption_key()
    
    try:
        encrypted_bytes = base64.b64decode(encrypted_data)
        decrypted = bytes(v ^ key[i % len(key)] for i, v in enumerate(encrypted_bytes))
        return decrypted.decode()
    except Exception as e:
        logger.error(f"Failed to decrypt value: {e}")
        return encrypted


def encrypt_config_sensitive_fields(config: Dict[str, Any], schema: Dict[str, Any]) -> Dict[str, Any]:
    """Encrypt sensitive fields in config based on schema."""
    encrypted_config = config.copy()
    for field_name, field_schema in schema.items():
        if field_schema.get("sensitive") and field_name in encrypted_config:
            value = encrypted_config[field_name]
            if value and not str(value).startswith("ENC:"):
                encrypted_config[field_name] = encrypt_sensitive_value(str(value))
    return encrypted_config


def decrypt_config_sensitive_fields(config: Dict[str, Any], schema: Dict[str, Any]) -> Dict[str, Any]:
    """Decrypt sensitive fields in config based on schema."""
    decrypted_config = config.copy()
    for field_name, field_schema in schema.items():
        if field_schema.get("sensitive") and field_name in decrypted_config:
            value = decrypted_config[field_name]
            if value and str(value).startswith("ENC:"):
                decrypted_config[field_name] = decrypt_sensitive_value(str(value))
    return decrypted_config


# =================================================================
# Directory Management
# =================================================================
def ensure_oci_directories():
    """Ensure OCI directories exist and catalog is available."""
    os.makedirs(OCI_BASE_DIR, exist_ok=True)
    os.makedirs(INSTANCES_DIR, exist_ok=True)
    
    if not os.path.exists(CATALOG_FILE):
        for source in (SCRIPTS_CATALOG, LEGACY_SCRIPTS_CATALOG, DEV_SCRIPTS_CATALOG):
            if os.path.exists(source):
                shutil.copy2(source, CATALOG_FILE)
                break
    
    if not os.path.exists(INSTALLED_FILE):
        with open(INSTALLED_FILE, 'w') as f:
            json.dump({"version": "1.0.0", "instances": {}}, f, indent=2)


# =================================================================
# Proxmox VE Detection and Compatibility
# =================================================================
def check_proxmox_version() -> Dict[str, Any]:
    """Check Proxmox VE version and OCI support."""
    result = {
        "is_proxmox": False,
        "version": None,
        "oci_support": False,
        "error": None
    }
    
    try:
        # Check if pveversion exists
        if not shutil.which("pveversion"):
            result["error"] = "Not running on Proxmox VE"
            return result
        
        proc = subprocess.run(
            ["pveversion"],
            capture_output=True, text=True, timeout=5
        )
        
        if proc.returncode != 0:
            result["error"] = "Failed to get Proxmox version"
            return result
        
        # Parse version: "pve-manager/9.1-2/abc123..."
        version_str = proc.stdout.strip()
        result["is_proxmox"] = True
        
        match = re.search(r'pve-manager/(\d+)\.(\d+)', version_str)
        if match:
            major = int(match.group(1))
            minor = int(match.group(2))
            result["version"] = f"{major}.{minor}"
            # OCI support requires Proxmox VE 9.1+
            result["oci_support"] = (major > 9) or (major == 9 and minor >= 1)
        
        # Also check if skopeo is available (required for OCI)
        if result["oci_support"] and not shutil.which("skopeo"):
            result["oci_support"] = False
            result["error"] = "skopeo not found. Install with: apt install skopeo"
        
        if not result["oci_support"] and not result.get("error"):
            result["error"] = f"OCI support requires Proxmox VE 9.1+, found {result['version']}"
            
    except Exception as e:
        result["error"] = str(e)
    
    return result


def _run_pve_cmd(cmd: List[str], timeout: int = 60, input_text: Optional[str] = None) -> Tuple[int, str, str]:
    """Run a Proxmox VE command."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=input_text)
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except subprocess.TimeoutExpired:
        return -1, "", "Command timed out"
    except Exception as e:
        return -1, "", str(e)


# =================================================================
# VMID Management
# =================================================================
def _get_next_vmid() -> int:
    """Get next available VMID in OCI range (9000-9999)."""
    try:
        # Get list of all VMIDs in use
        rc, out, _ = _run_pve_cmd(["pvesh", "get", "/cluster/resources", "--type", "vm", "--output-format", "json"])
        
        if rc != 0:
            # Fallback: try pct list
            rc, out, _ = _run_pve_cmd(["pct", "list"])
            used_vmids = set()
            if rc == 0:
                for line in out.splitlines()[1:]:  # Skip header
                    parts = line.split()
                    if parts:
                        try:
                            used_vmids.add(int(parts[0]))
                        except ValueError:
                            pass
        else:
            resources = json.loads(out)
            used_vmids = {r.get("vmid") for r in resources if r.get("vmid")}
        
        # Find first available in OCI range
        for vmid in range(OCI_VMID_START, OCI_VMID_END + 1):
            if vmid not in used_vmids:
                return vmid
        
        raise RuntimeError("No available VMID in OCI range (9000-9999)")
        
    except Exception as e:
        logger.error(f"Failed to get next VMID: {e}")
        # Return a high number and hope for the best
        return OCI_VMID_START + int(time.time()) % 1000


# =================================================================
# Container identity
# =================================================================
def _identity_comment(identity: str) -> str:
    return f"<!-- proxmenux-managed-app={identity} -->"


def _read_lxc_config(vmid: Any) -> Optional[str]:
    """Live config text of a container of this node, or None when no
    container has the VMID here. Raises OSError when it cannot be read."""
    if not os.path.isdir(LXC_CONF_DIR):
        raise OSError("the Proxmox configuration is not available")
    try:
        with open(os.path.join(LXC_CONF_DIR, f"{int(vmid)}.conf"), encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except FileNotFoundError:
        return None


def _parse_lxc_config(text: str) -> Dict[str, Any]:
    """Hostname, Notes and setting lines of the live section of a config."""
    hostname, notes, lines = "", [], set()
    for line in text.splitlines():
        if line.startswith("["):
            break
        if line.startswith("#"):
            notes.append(unquote(line[1:]))
            continue
        key, sep, value = line.partition(":")
        if not sep:
            continue
        key, value = key.strip(), value.strip()
        if key == "hostname":
            hostname = value
        lines.add(f"{key}: {value}")
    return {"hostname": hostname, "description": "\n".join(notes), "lines": lines}


def _app_config_lines(app_id: str) -> Optional[List[str]]:
    """Raw LXC lines every deployment of the app carries, or None when the
    catalog cannot be read."""
    try:
        container_def = (get_app_definition(app_id) or {}).get("container", {})
    except Exception:
        return None
    result = []
    for line in container_def.get("lxc_config", []):
        key, _, value = str(line).partition(":")
        result.append(f"{key.strip()}: {value.strip()}")
    return result


def identity_verdict(entry: Dict[str, Any], config_text: Optional[str]) -> str:
    """Whether the container whose config is given is the one the registry
    entry describes. Without an identity in its Notes, it must keep the
    hostname it was deployed with and the LXC lines of its app. When only
    one of them matches, only the user can tell whether it is the app."""
    if config_text is None:
        return IDENTITY_GONE
    config = _parse_lxc_config(config_text)
    if OCI_ENGINE_MARK_RE.search(config["description"]):
        return IDENTITY_OTHER
    marks = set(IDENTITY_RE.findall(config["description"]))
    expected = entry.get("identity")
    if expected and expected in marks:
        return IDENTITY_OK
    if expected and marks:
        return IDENTITY_OTHER
    hostname = entry.get("instance_name")
    required = _app_config_lines(entry.get("app_id") or "")
    hostname_match = bool(hostname) and config["hostname"] == hostname
    lines_match = all(line in config["lines"] for line in (required or []))
    if hostname_match and lines_match:
        return IDENTITY_ADOPT
    if not marks and (hostname_match or (required and lines_match)):
        return IDENTITY_UNVERIFIED
    return IDENTITY_OTHER


def _entry_identity(entry: Dict[str, Any]) -> Tuple[str, str, Optional[str]]:
    """(verdict, detail, config text) for the container of an entry."""
    vmid = entry.get("vmid")
    if not vmid:
        return IDENTITY_GONE, "", None
    try:
        text = _read_lxc_config(vmid)
    except (OSError, ValueError) as e:
        return IDENTITY_UNKNOWN, str(e), None
    return identity_verdict(entry, text), "", text


def _app_name(app_id: str) -> str:
    try:
        return (get_app_definition(app_id) or {}).get("name") or app_id
    except Exception:
        return app_id


def _identity_refusal(app_id: str, vmid: Any, verdict: str, detail: str) -> Dict[str, Any]:
    """Message, code and VMID of an action refused for the identity of the
    app's container."""
    name = _app_name(app_id)
    if verdict == IDENTITY_GONE:
        message = f"Container {vmid} of {name} no longer exists. Remove {name} to clear its entry."
    elif verdict == IDENTITY_OTHER:
        message = (f"Container {vmid} is no longer {name}; nothing was done to it. "
                   f"Remove {name} to clear its entry, the container is left untouched.")
    elif verdict == IDENTITY_UNVERIFIED:
        message = (f"Container {vmid} could not be verified as {name}; nothing was done to it. "
                   f"Confirm that it is {name} to manage it again.")
    else:
        message = f"Container {vmid} could not be verified as {name}: {detail or 'unknown error'}"
    return {"message": message, "code": f"identity_{verdict}", "vmid": vmid}


def _record_identity(app_id: str, vmid: int, confirmed: bool = False) -> bool:
    """Write the identity into the Notes of a container that matches by
    hostname and config, or that the user ``confirmed``, keeping what the
    Notes already say."""
    with _IDENTITY_LOCK:
        entry = _load_installed().get("instances", {}).get(app_id) or {}
        try:
            config_text = _read_lxc_config(vmid)
        except (OSError, ValueError):
            return False
        verdict = identity_verdict(entry, config_text)
        if verdict == IDENTITY_OK:
            return True
        if verdict != IDENTITY_ADOPT and not (confirmed and verdict == IDENTITY_UNVERIFIED):
            return False
        return _write_identity(app_id, vmid, config_text)


def _write_identity(app_id: str, vmid: int, config_text: str) -> bool:
    installed = _load_installed()
    entry = installed.get("instances", {}).get(app_id)
    if not entry or entry.get("vmid") != vmid:
        return False
    config = _parse_lxc_config(config_text)
    marks = sorted(set(IDENTITY_RE.findall(config["description"])))
    # Derived from the entry, so concurrent readers write the same identity.
    identity = entry.get("identity") or (marks[0] if len(marks) == 1 else str(uuid.uuid5(
        uuid.NAMESPACE_URL, f"proxmenux-managed-app:{app_id}:{vmid}:{entry.get('installed_at', '')}")))
    if identity not in marks:
        notes = config["description"].rstrip("\n")
        notes = f"{notes}\n{_identity_comment(identity)}" if notes else _identity_comment(identity)
        rc, _, err = _run_pve_cmd(["pct", "set", str(vmid), "--description", notes])
        if rc != 0:
            logger.warning(f"Could not write the identity into the Notes of CT {vmid}: {err}")
            return False
    changed = entry.get("identity") != identity
    entry["identity"] = identity
    if config["hostname"] and entry.get("instance_name") != config["hostname"]:
        entry["instance_name"] = config["hostname"]
        changed = True
    return _save_installed(installed) if changed else True


def _verified_vmid(app_id: str, adopt: bool = False) -> Tuple[Optional[int], Dict[str, Any]]:
    """VMID of the app's container once it is known to be that container,
    or None with the refusal. ``adopt`` records the identity of a
    container that matched by hostname and config."""
    entry = _load_installed().get("instances", {}).get(app_id)
    if not entry or not entry.get("vmid"):
        return None, {"message": f"App '{app_id}' not found"}
    vmid = entry["vmid"]
    verdict, detail, _ = _entry_identity(entry)
    if verdict not in (IDENTITY_OK, IDENTITY_ADOPT):
        return None, _identity_refusal(app_id, vmid, verdict, detail)
    if verdict == IDENTITY_ADOPT and adopt:
        _record_identity(app_id, vmid)
    return vmid, {}


def adopt_app(app_id: str) -> Dict[str, Any]:
    """Record the identity of a container the user confirmed is the app's
    own. Only a container without the identity of another deployment can
    be confirmed."""
    result: Dict[str, Any] = {"success": False, "message": "", "app_id": app_id}
    entry = _load_installed().get("instances", {}).get(app_id)
    if not entry or not entry.get("vmid"):
        result["message"] = f"App '{app_id}' not found"
        return result
    vmid = entry["vmid"]
    verdict, detail, text = _entry_identity(entry)
    if verdict not in (IDENTITY_OK, IDENTITY_ADOPT, IDENTITY_UNVERIFIED) or text is None:
        result.update(_identity_refusal(app_id, vmid, verdict, detail))
        return result
    if verdict != IDENTITY_OK and not _record_identity(app_id, vmid, confirmed=True):
        result["message"] = f"The identity could not be written into the Notes of container {vmid}."
        return result
    result.update(success=True, vmid=vmid, message=f"Container {vmid} is managed as {_app_name(app_id)}.")
    return result


def forget_destroyed_container(vmid: Any) -> List[str]:
    """Drop the entries of a container Proxmox destroyed. Returns the app ids."""
    try:
        if _read_lxc_config(vmid) is not None:
            return []
        vmid = int(vmid)
    except (OSError, ValueError, TypeError):
        return []
    installed = _load_installed()
    instances = installed.get("instances", {})
    gone = [app_id for app_id, entry in instances.items()
            if isinstance(entry, dict) and str(entry.get("vmid")) == str(vmid)]
    for app_id in gone:
        del instances[app_id]
        _app_update_cache.pop(app_id, None)
    if gone:
        _save_installed(installed)
    return gone


def get_available_storages() -> List[Dict[str, Any]]:
    """Get list of storages available for LXC rootfs.
    
    Returns storages that support 'images' or 'rootdir' content types,
    which are required for LXC container disks.
    """
    storages = []
    
    try:
        # Use pvesm status to get all storages (parse text output for compatibility)
        rc, out, err = _run_pve_cmd(["pvesm", "status"])
        if rc != 0:
            logger.error(f"Failed to get storage status: {err}")
            return storages
        
        # Parse text output: Name Type Status Total Used Available %
        # Example: local-lvm lvmthin active 464031744 15491072 448540672 3.34%
        lines = out.strip().split('\n')
        for line in lines[1:]:  # Skip header
            parts = line.split()
            if len(parts) < 4:
                continue
            
            storage_name = parts[0]
            storage_type = parts[1]
            status = parts[2]
            
            # Skip if storage is not active
            if status != "active":
                continue
            
            # Get capacity info
            total_bytes = int(parts[3]) * 1024 if len(parts) > 3 and parts[3].isdigit() else 0
            used_bytes = int(parts[4]) * 1024 if len(parts) > 4 and parts[4].isdigit() else 0
            avail_bytes = int(parts[5]) * 1024 if len(parts) > 5 and parts[5].isdigit() else total_bytes - used_bytes
            
            # Check if storage supports rootdir/images content (for LXC)
            # Read from /etc/pve/storage.cfg directly for compatibility
            content = ""
            try:
                with open("/etc/pve/storage.cfg", "r") as f:
                    cfg_content = f.read()
                    # Find the storage section
                    import re
                    pattern = rf'{storage_type}:\s*{re.escape(storage_name)}\s*\n((?:\s+[^\n]+\n)*)'
                    match = re.search(pattern, cfg_content)
                    if match:
                        section = match.group(1)
                        content_match = re.search(r'content\s+(\S+)', section)
                        if content_match:
                            content = content_match.group(1)
            except Exception:
                # Fallback: assume block storages support images
                if storage_type in ("lvm", "lvmthin", "zfspool", "rbd"):
                    content = "images,rootdir"
                elif storage_type in ("dir", "nfs", "cifs", "btrfs"):
                    content = "rootdir,images"
            
            # Storage must support "images" or "rootdir" for LXC rootfs
            if "images" in content or "rootdir" in content:
                # Determine recommendation priority
                # Prefer: zfspool > lvmthin > btrfs > lvm > others
                priority = 99
                if storage_type == "zfspool":
                    priority = 1
                elif storage_type == "lvmthin":
                    priority = 2
                elif storage_type == "btrfs":
                    priority = 3
                elif storage_type == "lvm":
                    priority = 4
                elif storage_type in ("dir", "nfs", "cifs"):
                    priority = 10
                
                storages.append({
                    "name": storage_name,
                    "type": storage_type,
                    "total": total_bytes,
                    "used": used_bytes,
                    "avail": avail_bytes,
                    "active": True,
                    "enabled": True,
                    "priority": priority,
                    "recommended": False  # Will be set after sorting
                })
        
        # Sort by priority (lower = better), then by available space
        storages.sort(key=lambda s: (s.get("priority", 99), -s.get("avail", 0)))
        
        # Mark the first one as recommended
        if storages:
            storages[0]["recommended"] = True
            
    except Exception as e:
        logger.error(f"Failed to get available storages: {e}")
    
    return storages


def _host_arch() -> str:
    """Return the host's dpkg architecture (`amd64`, `arm64`, ...).

    Falls back to mapping `uname -m` when `dpkg --print-architecture` is
    unavailable — the Alpine LXC template filenames use the dpkg style
    (`amd64`, `arm64`), so `uname -m`'s `x86_64` / `aarch64` gets
    translated to that form.
    """
    try:
        rc, out, _ = _run_pve_cmd(["dpkg", "--print-architecture"], timeout=5)
        arch = out.strip()
        if rc == 0 and arch:
            return arch
    except Exception:
        pass
    try:
        machine = os.uname().machine.lower()
    except Exception:
        machine = ''
    return {
        'x86_64': 'amd64', 'amd64': 'amd64',
        'aarch64': 'arm64', 'arm64': 'arm64',
        'armv7l': 'armhf', 'armhf': 'armhf',
        'i686': 'i386', 'i386': 'i386',
    }.get(machine, 'amd64')


def _template_storage() -> str:
    """An active storage that holds container templates: `local` when it
    can, otherwise the first other one, such as `local-btrfs`."""
    rc, out, _ = _run_pve_cmd(["pvesm", "status", "--content", "vztmpl"])
    active = []
    if rc == 0:
        for line in out.strip().split("\n")[1:]:
            parts = line.split()
            if len(parts) >= 3 and parts[2] == "active":
                active.append(parts[0])
    if not active or DEFAULT_STORAGE in active:
        return DEFAULT_STORAGE
    return active[0]


def _download_alpine_template(storage: Optional[str] = None) -> bool:
    """Download the latest Alpine LXC template using pveam.

    Filters by the host's architecture so an x86_64 host does not end up
    with an arm64 template — the previous naive `for line in out` loop
    kept the last match and could pick any arch that `pveam available`
    happened to list (issue #324).
    """
    storage = storage or _template_storage()
    print("[*] Downloading Alpine Linux template...")
    logger.info("Downloading Alpine template via pveam")

    host_arch = _host_arch()
    logger.info(f"Host architecture detected: {host_arch}")

    # Update template list first
    rc, out, err = _run_pve_cmd(["pveam", "update"], timeout=60)
    if rc != 0:
        logger.warning(f"Failed to update template list: {err}")

    # Get available Alpine templates
    rc, out, err = _run_pve_cmd(["pveam", "available", "--section", "system"], timeout=30)
    if rc != 0:
        logger.error(f"Failed to list available templates: {err}")
        return False

    # Find latest Alpine template FOR THIS HOST'S ARCH. Template names
    # follow `alpine-<ver>-default_<date>_<arch>.tar.xz`; we require the
    # arch token to match the host before considering the candidate.
    alpine_template = None
    arch_token = f"_{host_arch}."
    for line in out.strip().split('\n'):
        low = line.lower()
        if 'alpine-' not in low or arch_token not in low:
            continue
        parts = line.split()
        if len(parts) >= 2:
            alpine_template = parts[1]  # Template name is usually second column

    if not alpine_template:
        logger.error(f"No Alpine template found for architecture {host_arch}")
        return False
    
    # Download the template
    print(f"[*] Downloading template: {alpine_template}")
    rc, out, err = _run_pve_cmd(["pveam", "download", storage, alpine_template], timeout=300)
    if rc != 0:
        logger.error(f"Failed to download template: {err}")
        return False
    
    print("[+] Alpine template downloaded successfully")
    logger.info(f"Successfully downloaded Alpine template: {alpine_template}")
    return True


def _find_alpine_template(storage: Optional[str] = None, auto_download: bool = True) -> Optional[str]:
    """Find an available Alpine LXC template, optionally downloading if not found."""
    storage = storage or _template_storage()
    template_dir = "/var/lib/vz/template/cache"
    
    # Try to get correct path from storage config
    rc, out, _ = _run_pve_cmd(["pvesm", "path", f"{storage}:vztmpl/test"])
    if rc == 0 and out.strip():
        template_dir = os.path.dirname(out.strip())
    
    # Look for Alpine templates matching the host architecture. Without
    # this filter, a host that happened to have an arm64 Alpine template
    # sitting in its cache from a previous experiment would be handed
    # that template — resulting in `arch: arm64` on the container and
    # the `Exec format error` from issue #324.
    host_arch = _host_arch()
    arch_token = f"_{host_arch}."
    try:
        templates = os.listdir(template_dir)
        alpine_templates = [
            t for t in templates
            if t.startswith("alpine-")
            and t.endswith((".tar.xz", ".tar.gz", ".tar"))
            and arch_token in t.lower()
        ]

        if alpine_templates:
            # Sort to get latest version
            alpine_templates.sort(reverse=True)
            return f"{storage}:vztmpl/{alpine_templates[0]}"
    except Exception as e:
        logger.error(f"Failed to find Alpine template: {e}")
    
    # Template not found - try to download it automatically
    if auto_download:
        logger.info("Alpine template not found, attempting to download...")
        if _download_alpine_template(storage):
            # Try to find it again after download
            return _find_alpine_template(storage, auto_download=False)
    
    return None


INDEX_WAIT_SECONDS = 90


def _last_error_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines()
             if re.match(r"\s*(ERROR|WARNING|E:|W:|Err:)", line)]
    return (lines[-1] if lines else text.strip().splitlines()[-1] if text.strip() else "")[:300]


def _refresh_package_index(vmid: int, install_method: str) -> str:
    """Read the package index once every repository answers. A container
    that has just started may not resolve names yet. Returns the last
    error, or an empty string."""
    command = ["apk", "update"] if install_method == "apk" else ["apt-get", "update"]
    deadline = time.monotonic() + INDEX_WAIT_SECONDS
    while True:
        rc, out, err = _run_pve_cmd(["pct", "exec", str(vmid), "--", *command], timeout=120)
        text = f"{out}\n{err}"
        failed = rc != 0 or (re.search(r"^WARNING:", text, re.M) if install_method == "apk"
                             else re.search(r"^(Err:|W: Failed|E:)", text, re.M))
        if not failed:
            return ""
        if time.monotonic() >= deadline:
            return _last_error_line(text)
        time.sleep(3)


def _install_packages_in_lxc(vmid: int, packages: List[str], install_method: str = "apk") -> str:
    """Install packages inside an LXC container. Returns the reason it
    failed, or an empty string."""
    if not packages:
        return ""
    if install_method not in ("apk", "apt"):
        logger.error(f"Unknown install method: {install_method}")
        return f"unknown install method {install_method}"

    print(f"[*] Installing packages: {', '.join(packages)}")
    failure = _refresh_package_index(vmid, install_method)
    if failure:
        logger.error(f"Package index unavailable in CT {vmid}: {failure}")
        return failure

    if install_method == "apk":
        cmd = ["pct", "exec", str(vmid), "--", "apk", "add"] + packages
    else:
        cmd = ["pct", "exec", str(vmid), "--", "apt-get", "install", "-y"] + packages
    rc, out, err = _run_pve_cmd(cmd, timeout=300)
    if rc != 0:
        failure = _last_error_line(f"{out}\n{err}") or "package installation failed"
        logger.error(f"Failed to install packages in CT {vmid}: {err}")
        return failure

    print(f"[OK] Packages installed")
    return ""


def _enable_services_in_lxc(vmid: int, services: List[str], install_method: str = "apk") -> bool:
    """Enable and start services inside an LXC container."""
    if not services:
        return True
    
    print(f"[*] Enabling services: {', '.join(services)}")
    
    for service in services:
        if install_method == "apk":
            # Alpine uses OpenRC
            _run_pve_cmd(["pct", "exec", str(vmid), "--", "rc-update", "add", service], timeout=30)
            _run_pve_cmd(["pct", "exec", str(vmid), "--", "service", service, "start"], timeout=30)
        else:
            # Debian/Ubuntu uses systemd
            _run_pve_cmd(["pct", "exec", str(vmid), "--", "systemctl", "enable", service], timeout=30)
            _run_pve_cmd(["pct", "exec", str(vmid), "--", "systemctl", "start", service], timeout=30)
    
    print(f"[OK] Services enabled")
    return True


# The auth key reaches tailscale through a file, never a command line
# that other processes of the host or the container can read.
TAILSCALE_KEY_FILE = "/run/proxmenux-tailscale-authkey"
# API access tokens share the tskey- prefix but cannot log a node in.
TAILSCALE_API_TOKEN_PREFIX = "tskey-api-"
TAILSCALE_API_TOKEN_REFUSAL = ("This is a Tailscale API access token, not an auth key. Generate an auth key "
                               "in the Tailscale admin console (Settings → Keys).")


def is_tailscale_api_token(auth_key: Any) -> bool:
    return isinstance(auth_key, str) and auth_key.startswith(TAILSCALE_API_TOKEN_PREFIX)


def _tailscale_flags(config: Dict[str, Any]) -> List[str]:
    flags = []
    hostname = config.get("hostname")
    if hostname:
        flags.append(f"--hostname={hostname}")
    advertise_routes = config.get("advertise_routes")
    if advertise_routes:
        if isinstance(advertise_routes, list):
            advertise_routes = ",".join(advertise_routes)
        flags.append(f"--advertise-routes={advertise_routes}")
    if config.get("exit_node"):
        flags.append("--advertise-exit-node")
    if config.get("accept_routes"):
        flags.append("--accept-routes")
    return flags


# A node waiting for the tailnet admin to approve it is logged in.
TAILSCALE_NEEDS_APPROVAL = "NeedsMachineAuth"
# What tailscale prints, with the flags that keep every current setting,
# when "tailscale up" would change a setting it was not given.
TAILSCALE_KEEP_SETTINGS = "requires mentioning all"
# Flags of "tailscale up" that are not settings of the node.
TAILSCALE_PREFLESS_FLAGS = {"auth-key", "authkey", "force-reauth", "reset", "timeout", "json",
                            "qr", "qr-format", "accept-risk"}
# Status reads, two seconds apart, for a node to connect to its control server.
TAILSCALE_CONNECT_CHECKS = 10
TAILSCALE_OFFLINE = "not connected to the control server"
# Health items about the login or the control connection; the others are
# about unrelated settings of the tailnet.
TAILSCALE_CONTROL_HEALTH = ("coordination server", "control", "login")


def _tailscale_status(vmid: int) -> Dict[str, Any]:
    """``tailscale status --json`` of the container, or an empty dict."""
    _, out, _ = _run_pve_cmd(["pct", "exec", str(vmid), "--", "tailscale", "status", "--json"], timeout=30)
    try:
        data = json.loads(out) if out else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _tailscale_disconnection(status: Dict[str, Any]) -> str:
    """Why the node is not connected to its control server, or "". A
    rejected key leaves it in BackendState Running, offline and logged out."""
    if str(status.get("BackendState") or "") != "Running":
        return f"state: {status.get('BackendState') or 'unknown'}"
    logged_out = _tailscale_logged_out(status)
    node = status.get("Self")
    if not logged_out and isinstance(node, dict) and node.get("Online") is True:
        return ""
    control = [item for item in _tailscale_health(status)
               if any(word in item.lower() for word in TAILSCALE_CONTROL_HEALTH)]
    return (logged_out or control or [TAILSCALE_OFFLINE])[0][:300]


def _tailscale_health(status: Dict[str, Any]) -> List[str]:
    return [str(item) for item in status.get("Health") or [] if item]


def _tailscale_logged_out(status: Dict[str, Any]) -> List[str]:
    return [item for item in _tailscale_health(status) if "logged out" in item.lower()]


def _tailscale_registered_offline(status: Dict[str, Any]) -> bool:
    """Logged in with its key, but not connected to its control server."""
    return (str(status.get("BackendState") or "") == "Running" and not _tailscale_logged_out(status)
            and bool(_tailscale_disconnection(status)))


def _disconnection_detail(disconnection: str) -> str:
    return "" if disconnection in ("", TAILSCALE_OFFLINE) else f" ({disconnection})"


def _tailscale_await_connection(vmid: int) -> Dict[str, Any]:
    """Status of the node once it is connected, or its last status when it
    does not connect in time."""
    status = _tailscale_status(vmid)
    for _ in range(TAILSCALE_CONNECT_CHECKS):
        if not _tailscale_disconnection(status):
            break
        time.sleep(2)
        status = _tailscale_status(vmid)
    return status


def _tailscale_node_key(status: Dict[str, Any]) -> str:
    """The node key the node is logged in with, or "". Until the control
    server answers, the node reports an all-zero key."""
    node = status.get("Self")
    key = str(node.get("PublicKey") or "") if isinstance(node, dict) else ""
    return key if key.rsplit(":", 1)[-1].strip("0") else ""


def _tailscale_control_unreachable(status: Dict[str, Any]) -> bool:
    """The node has not heard from its control server: it never got past
    starting, or it is up without a connection to the server."""
    state = str(status.get("BackendState") or "")
    return state in ("NoState", "Starting") or (
        state == "Running" and not _tailscale_logged_out(status)
        and any("coordination server" in item.lower() for item in _tailscale_health(status)))


def _pass_tailscale_key(vmid: int, auth_key: str) -> str:
    rc, _, err = _run_pve_cmd(
        ["pct", "exec", str(vmid), "--", "sh", "-c", f"umask 077 && cat > {TAILSCALE_KEY_FILE}"],
        timeout=30, input_text=auth_key)
    return "" if rc == 0 else f"the auth key could not be passed to the container: {err.strip()[:200]}"


def _drop_tailscale_key(vmid: int) -> None:
    _run_pve_cmd(["pct", "exec", str(vmid), "--", "rm", "-f", TAILSCALE_KEY_FILE], timeout=30)


def _tailscale_login_result(vmid: int, rc: int, out: str, err: str,
                            previous_key: str = "") -> Tuple[str, bool]:
    """(reason it failed or "", waits for approval) once ``tailscale up``
    returned. With a ``previous_key``, the login must have replaced it."""
    def renewed_in(status: Dict[str, Any]) -> bool:
        node_key = _tailscale_node_key(status)
        return not previous_key or bool(node_key and node_key != previous_key)

    status = _tailscale_status(vmid)
    if str(status.get("BackendState") or "") == "Running" and renewed_in(status):
        status = _tailscale_await_connection(vmid)
    state = str(status.get("BackendState") or "")
    renewed = renewed_in(status)
    disconnection = _tailscale_disconnection(status)
    if renewed and not disconnection:
        return "", False
    if renewed and state == TAILSCALE_NEEDS_APPROVAL:
        return "", True
    if rc != 0:
        return (err.strip() or out.strip())[:300] or "tailscale up failed", False
    if state == "Running" and not renewed:
        return "the new auth key was not used", False
    if state == "Running":
        return f"Tailscale is not connected to its control server{_disconnection_detail(disconnection)}", False
    return f"Tailscale is not logged in (state: {state or 'unknown'})", False


def _tailscale_up(vmid: int, config: Dict[str, Any], auth_key: str,
                  restart: Optional[Callable[[int], None]] = None) -> Tuple[str, bool, bool]:
    """Log the tailscale of a new container in with the settings of the
    deployment. Returns (reason it failed or "", waits for approval,
    the key was accepted but the node did not connect). ``restart`` is
    passed to _tailscale_resume."""
    failure = _pass_tailscale_key(vmid, auth_key)
    if failure:
        return failure, False, False
    command = ["tailscale", "up", "--reset", "--timeout=60s", f"--authkey=file:{TAILSCALE_KEY_FILE}",
               *_tailscale_flags(config)]
    try:
        rc, out, err = _run_pve_cmd(["pct", "exec", str(vmid), "--", *command], timeout=90)
    finally:
        _drop_tailscale_key(vmid)
    failure, pending = _tailscale_login_result(vmid, rc, out, err)
    if failure and _tailscale_registered_offline(_tailscale_status(vmid)):
        if _tailscale_resume(vmid, restart):
            return "", False, False
        return _tailscale_disconnection(_tailscale_status(vmid)) or TAILSCALE_OFFLINE, False, True
    return failure, pending, False


def _settings_flags(message: str) -> Optional[List[str]]:
    """The setting flags of the command tailscale suggests to keep every
    current setting, or None when the message names none."""
    for line in message.splitlines():
        line = line.strip()
        if not line.startswith("tailscale up"):
            continue
        try:
            args = shlex.split(line)[2:]
        except ValueError:
            return None
        return [arg for arg in args
                if arg.startswith("--") and arg[2:].split("=", 1)[0] not in TAILSCALE_PREFLESS_FLAGS]
    return None


def _tailscale_reauth(vmid: int, auth_key: str, previous_key: str) -> Tuple[str, bool, bool]:
    """Log tailscale in again with a new key, keeping every setting it has
    now, also those changed in the container. Returns (reason it failed
    or "", waits for approval, whether tailscale was touched)."""
    failure = _pass_tailscale_key(vmid, auth_key)
    if failure:
        return failure, False, False
    command = ["pct", "exec", str(vmid), "--", "tailscale", "up", "--force-reauth", "--timeout=60s",
               f"--authkey=file:{TAILSCALE_KEY_FILE}"]
    try:
        rc, out, err = _run_pve_cmd(command, timeout=90)
        if rc != 0 and TAILSCALE_KEEP_SETTINGS in f"{err}\n{out}":
            # Refused before changing anything: repeat with the flags that
            # keep the current settings.
            flags = _settings_flags(f"{err}\n{out}")
            if not flags:
                return "the current Tailscale settings could not be read; nothing was changed", False, False
            rc, out, err = _run_pve_cmd(command + flags, timeout=90)
            if rc != 0 and TAILSCALE_KEEP_SETTINGS in f"{err}\n{out}":
                return "the current Tailscale settings could not be kept; nothing was changed", False, False
    finally:
        _drop_tailscale_key(vmid)
    failure, pending = _tailscale_login_result(vmid, rc, out, err, previous_key)
    return failure, pending, True


def _restart_lxc_tailscaled(vmid: int) -> None:
    """Restart tailscaled of the LXC gateway, run by OpenRC."""
    _run_pve_cmd(["pct", "exec", str(vmid), "--", "rc-service", "tailscale", "restart"], timeout=60)


def _tailscale_resume(vmid: int, restart: Optional[Callable[[int], None]] = None) -> Dict[str, Any]:
    """Bring the login the node holds back up with its settings unchanged.
    ``restart`` restarts tailscaled in the container; by default the one
    of the LXC gateway. Returns the status once it is connected, or an
    empty dict."""
    status = _tailscale_status(vmid)
    if not _tailscale_disconnection(status):
        return status
    # A rejected key leaves tailscaled offline; a restart reconnects it with
    # the login kept in its state.
    (restart or _restart_lxc_tailscaled)(vmid)
    status = _tailscale_await_connection(vmid)
    if not _tailscale_disconnection(status):
        return status
    if str(status.get("BackendState") or "") != "Running":
        # A bare "tailscale up" changes no setting.
        _run_pve_cmd(["pct", "exec", str(vmid), "--", "tailscale", "up"], timeout=60)
        status = _tailscale_await_connection(vmid)
    return {} if _tailscale_disconnection(status) else status


def _configure_tailscale(vmid: int, config: Dict[str, Any]) -> Tuple[str, bool, bool]:
    """Log tailscale in with the auth key of the deployment. Returns
    (reason it failed or "", waits for approval in the tailnet, the key
    was accepted but the node did not connect)."""
    auth_key = config.get("auth_key", "")
    if not auth_key:
        return "no auth key was provided", False, False
    print(f"[*] Configuring Tailscale...")
    failure, pending, registered = _tailscale_up(vmid, config, auth_key)
    if failure:
        logger.error(f"Tailscale configuration failed: {failure}")
        print(f"[!] Tailscale error: {failure}")
        return failure, False, registered
    print("[OK] Tailscale logged in; approve the device in the Tailscale admin console" if pending
          else "[OK] Tailscale configured")
    return "", pending, False


def _discard_new_container(vmid: int) -> bool:
    """Remove a container this deploy created moments ago. It holds nothing
    yet; leaving it would make every retry add another untracked one."""
    _run_pve_cmd(["pct", "stop", str(vmid)], timeout=60)
    rc, _, err = _run_pve_cmd(["pct", "destroy", str(vmid), "--purge"], timeout=120)
    if rc != 0:
        logger.warning(f"Could not remove CT {vmid} after the failed deployment: {err}")
    return rc == 0


# =================================================================
# OCI Image Management
# =================================================================
def pull_oci_image(image: str, tag: str = "latest", storage: Optional[str] = None) -> Dict[str, Any]:
    """
    Pull an OCI image from a registry and store as LXC template.
    Uses Proxmox's pvesh API to download OCI images (same as GUI).
    
    Args:
        image: Image name (e.g., "docker.io/tailscale/tailscale")
        tag: Image tag (e.g., "stable")
        storage: Proxmox storage to save template
    
    Returns:
        Dict with success status and template path
    """
    storage = storage or _template_storage()
    result = {
        "success": False,
        "message": "",
        "template": None
    }
    
    # Check Proxmox OCI support
    pve_info = check_proxmox_version()
    if not pve_info["oci_support"]:
        result["message"] = pve_info.get("error", "OCI not supported")
        return result
    
    # Normalize image name - ensure full registry path
    if not image.startswith(("docker.io/", "ghcr.io/", "quay.io/", "registry.")):
        image = f"docker.io/{image}"
    
    # For docker.io, library images need explicit library/ prefix
    parts = image.split("/")
    if parts[0] == "docker.io" and len(parts) == 2:
        image = f"docker.io/library/{parts[1]}"
    
    full_ref = f"{image}:{tag}"
    
    logger.info(f"Pulling OCI image: {full_ref}")
    print(f"[*] Pulling OCI image: {full_ref}")
    
    # Create a safe filename from the image reference
    # e.g., docker.io/tailscale/tailscale:stable -> tailscale-tailscale-stable.tar
    # Note: Use .tar extension (not .tar.zst) - skopeo creates uncompressed tar
    filename = image.replace("docker.io/", "").replace("ghcr.io/", "").replace("library/", "").replace("/", "-")
    filename = f"{filename}-{tag}.tar"
    
    # Get hostname for API
    hostname = os.uname().nodename
    
    # Use Proxmox's pvesh API to download the OCI image
    # This is exactly what the GUI does
    rc, out, err = _run_pve_cmd([
        "pvesh", "create", 
        f"/nodes/{hostname}/storage/{storage}/download-url",
        "--content", "vztmpl",
        "--filename", filename,
        "--url", f"docker://{full_ref}"
    ], timeout=600)
    
    if rc != 0:
        # Fallback: try direct skopeo if pvesh API fails
        logger.warning(f"pvesh download failed: {err}, trying skopeo fallback")
        
        if not shutil.which("skopeo"):
            result["message"] = f"Failed to pull image via API: {err}"
            return result
        
        # Get template directory
        template_dir = "/var/lib/vz/template/cache"
        rc2, out2, _ = _run_pve_cmd(["pvesm", "path", f"{storage}:vztmpl/test"])
        if rc2 == 0 and out2.strip():
            template_dir = os.path.dirname(out2.strip())
        
        template_path = os.path.join(template_dir, filename)
        
        # Use skopeo with docker-archive format (works with multi-layer images in Proxmox 9.1)
        # Note: oci-archive fails with multi-layer images, docker-archive works
        try:
            proc = subprocess.run(
                ["skopeo", "copy", "--override-os", "linux", "--override-arch", "amd64",
                 f"docker://{full_ref}", f"docker-archive:{template_path}"],
                capture_output=True,
                text=True,
                timeout=600
            )
            
            if proc.returncode != 0:
                result["message"] = f"Failed to pull image: {proc.stderr}"
                logger.error(f"skopeo copy failed: {proc.stderr}")
                return result
        except subprocess.TimeoutExpired:
            result["message"] = "Image pull timed out after 10 minutes"
            return result
        except Exception as e:
            result["message"] = f"Failed to pull image: {e}"
            logger.error(f"Pull failed: {e}")
            return result
    
    # Template was created via API or skopeo
    result["success"] = True
    result["template"] = f"{storage}:vztmpl/{filename}"
    result["message"] = "Image pulled successfully"
    print(f"[OK] Image pulled: {result['template']}")
    
    return result


# =================================================================
# Catalog Management
# =================================================================
def load_catalog() -> Dict[str, Any]:
    """Load the OCI app catalog."""
    ensure_oci_directories()
    
    for path in [CATALOG_FILE, SCRIPTS_CATALOG, LEGACY_SCRIPTS_CATALOG, DEV_SCRIPTS_CATALOG]:
        if os.path.exists(path):
            try:
                with open(path, 'r') as f:
                    return json.load(f)
            except Exception as e:
                logger.error(f"Failed to load catalog from {path}: {e}")
    
    return {"version": "1.0.0", "apps": {}}


def get_app_definition(app_id: str) -> Optional[Dict[str, Any]]:
    """Get the definition for a specific app."""
    catalog = load_catalog()
    return catalog.get("apps", {}).get(app_id)


def list_available_apps() -> List[Dict[str, Any]]:
    """List all available apps from the catalog."""
    catalog = load_catalog()
    apps = []
    for app_id, app_def in catalog.get("apps", {}).items():
        apps.append({
            "id": app_id,
            "name": app_def.get("name", app_id),
            "short_name": app_def.get("short_name", app_def.get("name", app_id)),
            "category": app_def.get("category", "uncategorized"),
            "subcategory": app_def.get("subcategory", ""),
            "icon": app_def.get("icon", "box"),
            "color": app_def.get("color", "#6366F1"),
            "summary": app_def.get("summary", ""),
            "installed": is_installed(app_id)
        })
    return apps


# =================================================================
# Installed Apps Management
# =================================================================
def _load_installed() -> Dict[str, Any]:
    """Load the installed apps registry."""
    ensure_oci_directories()
    if not os.path.exists(INSTALLED_FILE):
        return {"version": "1.0.0", "instances": {}}
    try:
        with open(INSTALLED_FILE, 'r') as f:
            return json.load(f)
    except Exception:
        return {"version": "1.0.0", "instances": {}}


def _save_installed(data: Dict[str, Any]) -> bool:
    """Save the installed apps registry."""
    try:
        temp = f"{INSTALLED_FILE}.tmp.{os.getpid()}"
        with open(temp, 'w') as f:
            json.dump(data, f, indent=2)
        os.replace(temp, INSTALLED_FILE)
        return True
    except Exception as e:
        logger.error(f"Failed to save installed: {e}")
        return False


def is_installed(app_id: str) -> bool:
    """Check if an app is installed."""
    installed = _load_installed()
    return app_id in installed.get("instances", {})


def list_installed_apps() -> List[Dict[str, Any]]:
    """List all installed apps with their status."""
    installed = _load_installed()
    apps = []
    for app_id, instance in installed.get("instances", {}).items():
        status = get_app_status(app_id)
        apps.append({
            "id": app_id,
            "instance_name": instance.get("instance_name", app_id),
            "vmid": instance.get("vmid"),
            "installed_at": instance.get("installed_at"),
            "installed_by": instance.get("installed_by", "unknown"),
            "status": status
        })
    return apps


def get_installed_app(app_id: str) -> Optional[Dict[str, Any]]:
    """Get details of an installed app."""
    installed = _load_installed()
    instance = installed.get("instances", {}).get(app_id)
    if not instance:
        return None
    instance["status"] = get_app_status(app_id)
    return instance


# =================================================================
# Container Status
# =================================================================
def get_app_status(app_id: str) -> Dict[str, Any]:
    """Get the current status of an app's LXC container."""
    result = {
        "state": "not_installed",
        "health": "unknown",
        "uptime_seconds": 0,
        "last_check": datetime.now().isoformat()
    }
    
    entry = _load_installed().get("instances", {}).get(app_id)
    if not entry:
        return result
    
    vmid = entry.get("vmid")
    if not vmid:
        result["state"] = "error"
        result["health"] = "unknown"
        return result

    verdict, _, text = _entry_identity(entry)
    if verdict in (IDENTITY_GONE, IDENTITY_OTHER):
        # Another guest, or none, holds the VMID: never report it as the app.
        result.update(state="error", health="unhealthy", stale=True,
                      **_identity_refusal(app_id, vmid, verdict, ""))
        return result
    if verdict == IDENTITY_ADOPT:
        _record_identity(app_id, vmid)
    unverified = verdict == IDENTITY_UNVERIFIED and text is not None
    if unverified:
        # Possibly the app with a setting changed in Proxmox: shown, never
        # acted on until the user confirms it.
        result.update(unverified=True, hostname=_parse_lxc_config(text)["hostname"],
                      **_identity_refusal(app_id, vmid, verdict, ""))
    
    # Get LXC status using pct
    rc, out, _ = _run_pve_cmd(["pct", "status", str(vmid)])
    
    if rc != 0:
        result["state"] = "error"
        result["health"] = "unhealthy"
        return result
    
    # Parse status: "status: running" or "status: stopped"
    if "running" in out.lower():
        result["state"] = "running"
        result["health"] = "healthy"
        
        # Get uptime
        rc, out, _ = (1, "", "") if unverified else _run_pve_cmd(
            ["pct", "exec", str(vmid), "--", "cat", "/proc/uptime"])
        if rc == 0:
            try:
                uptime = float(out.split()[0])
                result["uptime_seconds"] = int(uptime)
            except:
                pass
    elif "stopped" in out.lower():
        result["state"] = "stopped"
        result["health"] = "stopped"
    else:
        result["state"] = "unknown"
    
    return result


# =================================================================
# Deployment
# =================================================================
def deploy_app(app_id: str, config: Dict[str, Any], installed_by: str = "web") -> Dict[str, Any]:
    """
    Deploy an OCI app as a Proxmox LXC container.
    
    Args:
        app_id: ID of the app from the catalog
        config: User configuration values (includes 'storage' for rootfs location)
        installed_by: Source of installation ('web' or 'cli')
    
    Returns:
        Dict with success status and details
    """
    result = {
        "success": False,
        "message": "",
        "app_id": app_id,
        "vmid": None
    }
    
    # Note: We don't require PVE 9.1+ here because secure-gateway uses standard LXC,
    # not OCI containers. OCI support will be checked when deploying actual OCI apps.
    
    # Get app definition
    app_def = get_app_definition(app_id)
    if not app_def:
        result["message"] = f"App '{app_id}' not found in catalog"
        return result
    
    # Check if already installed
    if is_installed(app_id):
        result["message"] = f"App '{app_id}' is already installed"
        return result
    
    container_def = app_def.get("container", {})
    container_type = container_def.get("type", "oci")
    
    # Get storage for rootfs - from config or auto-detect
    rootfs_storage = config.get("storage")
    if not rootfs_storage:
        # Auto-detect available storage
        available = get_available_storages()
        if available:
            # Use the first one (should be recommended)
            rootfs_storage = available[0]["name"]
            logger.info(f"Auto-detected rootfs storage: {rootfs_storage}")
        else:
            rootfs_storage = DEFAULT_ROOTFS_STORAGE
            logger.warning(f"No storage detected, using default: {rootfs_storage}")
    
    # Get next available VMID
    vmid = _get_next_vmid()
    result["vmid"] = vmid
    
    hostname = config.get("hostname", f"proxmenux-{app_id}")
    
    logger.info(f"Deploying {app_id} as LXC {vmid}")
    print(f"[*] Deploying {app_id} as LXC container (VMID: {vmid})")
    
    # Determine deployment method: LXC traditional or OCI image
    if container_type == "lxc":
        # Use traditional LXC with Alpine template + package installation
        # This is more reliable than OCI images which have bugs in Proxmox 9.1
        template = _find_alpine_template()
        if not template:
            result["message"] = "Alpine template not found. Please download it from CT Templates."
            return result
        
        print(f"[*] Using LXC template: {template}")
        use_oci = False
    else:
        # OCI image deployment (may have issues with multi-layer images)
        image = container_def.get("image", "")
        if not image:
            result["message"] = "No container image specified in app definition"
            return result
        
        if ":" in image:
            image_name, tag = image.rsplit(":", 1)
        else:
            image_name, tag = image, "latest"
        
        print(f"[*] Pulling OCI image: {image}")
        pull_result = pull_oci_image(image_name, tag)
        
        if not pull_result["success"]:
            result["message"] = pull_result["message"]
            return result
        
        template = pull_result["template"]
        use_oci = True
    
    # Step 2: Create LXC container
    print(f"[*] Creating LXC container...")
    
    pct_cmd = [
        "pct", "create", str(vmid), template,
        "--arch", _host_arch(),
        "--hostname", hostname,
        "--memory", str(container_def.get("memory", 512)),
        "--cores", str(container_def.get("cores", 1)),
        "--rootfs", f"{rootfs_storage}:{container_def.get('disk_size', 4)}",
        "--unprivileged", "0" if container_def.get("privileged") else "1",
        "--onboot", "1"
    ]
    
    # Add ostype for OCI containers
    if use_oci:
        pct_cmd.extend(["--ostype", "unmanaged"])
    
    # Add features (nesting, etc.)
    features = container_def.get("features", [])
    if features:
        pct_cmd.extend(["--features", ",".join(features)])
    
    # Network configuration - use simple bridge with DHCP
    pct_cmd.extend(["--net0", "name=eth0,bridge=vmbr0,ip=dhcp"])
    
    # Run pct create
    rc, out, err = _run_pve_cmd(pct_cmd, timeout=120)
    
    if rc != 0:
        result["message"] = f"Failed to create container: {err}"
        logger.error(f"pct create failed: {err}")
        return result
    
    # Step 3: Apply extra LXC configuration (for unprivileged containers)
    lxc_config = container_def.get("lxc_config", [])
    if lxc_config:
        conf_file = os.path.join(LXC_CONF_DIR, f"{vmid}.conf")
        try:
            with open(conf_file, 'a') as f:
                f.write("\n# ProxMenux OCI extra config\n")
                for config_line in lxc_config:
                    f.write(f"{config_line}\n")
            logger.info(f"Applied extra LXC config to {conf_file}")
        except Exception as e:
            logger.error(f"Could not apply extra LXC config: {e}")
            removed = _discard_new_container(vmid)
            result.update(code="lxc_config_failed", detail=str(e), removed=removed,
                          message=f"The container settings could not be written: {e}"
                                  + ("" if removed else f". Container {vmid} could not be removed; remove it in Proxmox."))
            return result
    
    # Step 3.1: Set HTML description for Proxmox Notes panel, with the
    # identity that tells this container apart from a later one with its VMID
    identity = str(uuid.uuid4())
    html_desc = _generate_html_description(app_def, container_def, hostname)
    notes = f"{html_desc}\n{_identity_comment(identity)}" if html_desc else _identity_comment(identity)
    rc, _, err = _run_pve_cmd(["pct", "set", str(vmid), "-description", notes])
    if rc == 0:
        logger.info(f"Set HTML description for container {vmid}")
    else:
        logger.warning(f"Could not set description: {err}")
    
    # Step 4: Configure environment variables (only for OCI containers)
    if use_oci:
        env_vars = []
        for env in container_def.get("environment", []):
            env_name = env.get("name", "")
            env_value = env.get("value", "")
            
            if env_value.startswith("$"):
                config_key = env_value[1:]
                env_value = config.get(config_key, env.get("default", ""))
            
            if env_name and env_value:
                env_vars.append(f"{env_name}={env_value}")
        
        if env_vars:
            for env in env_vars:
                _run_pve_cmd(["pct", "set", str(vmid), f"--lxc.environment", env])
    
    # Step 5: Start the container
    print(f"[*] Starting container...")
    rc, _, err = _run_pve_cmd(["pct", "start", str(vmid)])
    
    if rc != 0:
        logger.error(f"pct start failed: {err}")
        removed = _discard_new_container(vmid)
        result.update(code="start_failed", detail=err.strip()[:300], removed=removed,
                      message=f"The container could not start: {err}"
                              + ("" if removed else f". Container {vmid} could not be removed; remove it in Proxmox."))
        return result
    
    # Step 6: For LXC containers, install packages and configure
    if not use_oci:
        packages = container_def.get("packages", [])
        install_method = container_def.get("install_method", "apk")
        
        if packages:
            failure = _install_packages_in_lxc(vmid, packages, install_method)
            if failure:
                removed = _discard_new_container(vmid)
                result.update(code="package_install_failed", detail=failure, removed=removed,
                              message=f"The packages could not be installed in the container: {failure}")
                return result
        
        services = container_def.get("services", [])
        if services:
            _enable_services_in_lxc(vmid, services, install_method)

        if container_def.get("requires_ip_forward"):
            _ensure_forwarding_in_lxc(vmid)

        # Special handling for Tailscale
        if "tailscale" in packages:
            failure, needs_approval, registered = _configure_tailscale(vmid, config)
            if needs_approval:
                result["needs_approval"] = True
            if failure and registered:
                removed = _discard_new_container(vmid)
                result.update(code="tailscale_not_connected", detail=failure, removed=removed,
                              message="The auth key was accepted and the machine was registered in the tailnet, "
                                      "but the gateway did not connect to the Tailscale control server"
                                      f"{_disconnection_detail(failure)}. "
                                      + ("The container was removed. " if removed
                                         else f"Container {vmid} could not be removed; remove it in Proxmox. ")
                                      + "If the key is single-use, it is now used up. Remove the offline machine "
                                        "from the Machines list of the Tailscale admin console before deploying again.")
                return result
            if failure:
                removed = _discard_new_container(vmid)
                result.update(code="tailscale_login_failed", detail=failure, removed=removed,
                              message=f"Tailscale could not log in: {failure}. "
                                      + ("The container was removed; check the auth key and deploy again."
                                         if removed else f"Container {vmid} could not be removed; remove it in Proxmox."))
                return result
    
    # Step 7: Save instance data
    instance_dir = os.path.join(INSTANCES_DIR, app_id)
    os.makedirs(instance_dir, exist_ok=True)
    
    config_file = os.path.join(instance_dir, "config.json")
    config_schema = app_def.get("config_schema", {})
    encrypted_config = encrypt_config_sensitive_fields(config, config_schema)
    
    with open(config_file, 'w') as f:
        json.dump({
            "app_id": app_id,
            "vmid": vmid,
            "created_at": datetime.now().isoformat(),
            "values": encrypted_config
        }, f, indent=2)
    os.chmod(config_file, 0o600)
    
    # Update installed registry
    installed = _load_installed()
    installed["instances"][app_id] = {
        "app_id": app_id,
        "vmid": vmid,
        "instance_name": hostname,
        "installed_at": datetime.now().isoformat(),
        "installed_by": installed_by,
        "template": template,
        "container_type": container_type,
        "identity": identity
    }
    _save_installed(installed)
    
    result["success"] = True
    result["message"] = f"App deployed successfully as LXC {vmid}"
    if result.get("needs_approval"):
        result["message"] += ". Approve the device in the Tailscale admin console to connect it."
    print(f"[OK] Container {vmid} ({hostname}) deployed successfully!")
    
    return result


def _generate_html_description(app_def: Dict, container_def: Dict, hostname: str) -> str:
    """
    Generate HTML description for Proxmox Notes panel.
    
    Tries to use the shared description_templates module if available,
    otherwise falls back to inline implementation.
    """
    try:
        # Try to import the shared templates module
        import sys
        templates_path = Path("/usr/local/share/proxmenux/scripts/oci")
        if templates_path.exists():
            sys.path.insert(0, str(templates_path))
        
        from description_templates import generate_description
        return generate_description(app_def, container_def, hostname)
    except ImportError:
        pass
    
    # Fallback: inline implementation
    import urllib.parse
    
    app_name = app_def.get("name", "ProxMenux App")
    app_subtitle = app_def.get("subtitle", app_def.get("short_name", ""))
    app_color = app_def.get("color", "#0EA5E9")
    app_icon_type = app_def.get("icon_type", "default")
    doc_url = app_def.get("documentation_url", "https://macrimi.github.io/ProxMenux/")
    code_url = app_def.get("code_url", "https://github.com/MacRimi/ProxMenux")
    installer_url = app_def.get("installer_url", "")
    
    # Generate icon based on type
    if app_icon_type == "shield":
        icon_svg = f"""<svg xmlns='http://www.w3.org/2000/svg' width='48' height='48' viewBox='0 0 24 24' fill='none' stroke='{app_color}' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'><path d='M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z'/><path d='M9 12l2 2 4-4'/></svg>"""
    else:
        icon_svg = f"""<svg xmlns='http://www.w3.org/2000/svg' width='48' height='48' viewBox='0 0 24 24' fill='none' stroke='{app_color}' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'><path d='M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z'/><polyline points='3.27 6.96 12 12.01 20.73 6.96'/><line x1='12' y1='22.08' x2='12' y2='12'/></svg>"""
    
    icon_data = "data:image/svg+xml," + urllib.parse.quote(icon_svg)
    
    # Build badges
    badges = [
        f"<a href='{doc_url}' target='_blank'><img src='https://img.shields.io/badge/📚_Docs-blue' alt='Docs'></a>",
        f"<a href='{code_url}' target='_blank'><img src='https://img.shields.io/badge/💻_Code-green' alt='Code'></a>",
    ]
    if installer_url:
        badges.append(f"<a href='{installer_url}' target='_blank'><img src='https://img.shields.io/badge/📦_Installer-orange' alt='Installer'></a>")
    badges.append("<a href='https://ko-fi.com/macrimi' target='_blank'><img src='https://img.shields.io/badge/☕_Ko--fi-red' alt='Ko-fi'></a>")
    
    badges_html = "\n".join(badges)
    
    html_desc = f"""<div align='center'>
<table style='width: 100%; border-collapse: collapse;'>
<tr>
<td style='width: 100px; vertical-align: middle;'>
<img src="/images/design-mode/logo_desc.png" alt='ProxMenux Logo' style='height: 100px;'>
</td>
<td style='vertical-align: middle;'>
<h1 style='margin: 0;'>{app_name}</h1>
<p style='margin: 0;'>Created with ProxMenux</p>
</td>
</tr>
</table>

<div style='margin: 15px 0; padding: 10px; background: #2d2d2d; border-radius: 8px; display: inline-block;'>
<table style='border-collapse: collapse;'>
<tr>
<td style='vertical-align: middle; padding-right: 10px;'>
<img src='{icon_data}' alt='Icon' style='height: 48px;'>
</td>
<td style='vertical-align: middle; text-align: left;'>
<span style='font-size: 18px; font-weight: bold; color: {app_color};'>{app_name}</span><br>
<span style='color: #9ca3af;'>{app_subtitle}</span>
</td>
</tr>
</table>
</div>

<p>
{badges_html}
</p>

<p style='color: #6b7280; font-size: 12px;'>
Hostname: {hostname}
</p>
</div>"""
    
    return html_desc


# A container has its own network settings: forwarding turned on in the host
# does not reach IPv6 in it, so the gateway turns it on itself at every boot.
FORWARDING_SERVICE = "proxmenux-forwarding"
FORWARDING_SCRIPT = """#!/sbin/openrc-run
description="IP forwarding for the ProxMenux Secure Gateway"

depend() {
	after networking
	before tailscale
}

start() {
	ebegin "Enabling IP forwarding"
	echo 1 > /proc/sys/net/ipv4/ip_forward || { eend 1; return 1; }
	if [ -d /proc/sys/net/ipv6/conf ]; then
		echo 1 > /proc/sys/net/ipv6/conf/all/forwarding
		# A forwarding interface ignores router advertisements unless
		# accept_ra is 2, and would lose the IPv6 route of the LAN.
		for setting in /proc/sys/net/ipv6/conf/*/accept_ra; do
			[ "$(cat "$setting")" = 1 ] && echo 2 > "$setting"
		done
	fi
	eend 0
}
"""


def _ensure_forwarding_in_lxc(vmid: int) -> bool:
    """Install the boot service that turns on IP forwarding in the container
    and run it now. True when the service was added or changed."""
    path = f"/etc/init.d/{FORWARDING_SERVICE}"
    encoded = base64.b64encode(FORWARDING_SCRIPT.encode()).decode()
    script = (
        f'new="$(echo {encoded} | base64 -d)" || exit 1; '
        f'if [ "$(cat {path} 2>/dev/null)" != "$new" ]; then '
        f'printf "%s\\n" "$new" > {path} && chmod 755 {path} || exit 1; changed=1; fi; '
        f'rc-update add {FORWARDING_SERVICE} boot >/dev/null 2>&1; '
        f'{path} --nodeps restart >/dev/null 2>&1 || exit 1; '
        'if [ -n "$changed" ]; then echo changed; fi'
    )
    rc, out, err = _run_pve_cmd(["pct", "exec", str(vmid), "--", "sh", "-c", script], timeout=30)
    if rc != 0:
        logger.warning(f"Could not turn on IP forwarding in CT {vmid}: {err or out}")
        return False
    return out.strip() == "changed"


def _gateway_forwarding(app_id: str, vmid: int, restart_tailscale: bool = True) -> bool:
    """Bring a running gateway to the forwarding it needs; earlier versions
    only turned it on in the host. True when the service was added or
    changed, after restarting tailscale so it notices unless told not to."""
    container_def = (get_app_definition(app_id) or {}).get("container", {})
    if container_def.get("type") != "lxc" or not container_def.get("requires_ip_forward"):
        return False
    if not _ensure_forwarding_in_lxc(vmid):
        return False
    if restart_tailscale:
        _run_pve_cmd(["pct", "exec", str(vmid), "--", "rc-service", "tailscale", "restart"], timeout=60)
    return True


# =================================================================
# Container Control
# =================================================================
def start_app(app_id: str) -> Dict[str, Any]:
    """Start an app's LXC container."""
    result = {"success": False, "message": ""}
    
    vmid, refusal = _verified_vmid(app_id, adopt=True)
    if not vmid:
        result.update(refusal)
        return result
    
    rc, _, err = _run_pve_cmd(["pct", "start", str(vmid)])
    
    if rc == 0:
        _gateway_forwarding(app_id, vmid)
        result["success"] = True
        result["message"] = f"Container {vmid} started"
    else:
        result["message"] = f"Failed to start: {err}"
    
    return result


def stop_app(app_id: str) -> Dict[str, Any]:
    """Stop an app's LXC container."""
    result = {"success": False, "message": ""}
    
    vmid, refusal = _verified_vmid(app_id, adopt=True)
    if not vmid:
        result.update(refusal)
        return result
    
    rc, _, err = _run_pve_cmd(["pct", "stop", str(vmid)])
    
    if rc == 0:
        result["success"] = True
        result["message"] = f"Container {vmid} stopped"
    else:
        result["message"] = f"Failed to stop: {err}"
    
    return result


def restart_app(app_id: str) -> Dict[str, Any]:
    """Restart an app's LXC container."""
    result = {"success": False, "message": ""}
    
    vmid, refusal = _verified_vmid(app_id, adopt=True)
    if not vmid:
        result.update(refusal)
        return result
    
    rc, _, err = _run_pve_cmd(["pct", "reboot", str(vmid)])
    
    if rc == 0:
        _gateway_forwarding(app_id, vmid)
        result["success"] = True
        result["message"] = f"Container {vmid} restarted"
    else:
        result["message"] = f"Failed to restart: {err}"
    
    return result


def remove_app(app_id: str, remove_data: bool = True) -> Dict[str, Any]:
    """Remove an app's LXC container."""
    result = {"success": False, "message": ""}
    
    entry = _load_installed().get("instances", {}).get(app_id)
    if not entry or not entry.get("vmid"):
        if entry:
            _forget_app(app_id, remove_data)
            result.update(success=True, message=f"App {app_id} removed successfully")
            return result
        result["message"] = f"App '{app_id}' not found"
        return result
    vmid = entry["vmid"]
    verdict, detail, _ = _entry_identity(entry)
    if verdict == IDENTITY_UNKNOWN:
        result.update(_identity_refusal(app_id, vmid, verdict, detail))
        return result
    if verdict in (IDENTITY_GONE, IDENTITY_OTHER, IDENTITY_UNVERIFIED):
        # Only a container known to be the app's is destroyed; any other
        # guest that holds the VMID is not touched.
        _forget_app(app_id, remove_data)
        name = _app_name(app_id)
        messages = {
            IDENTITY_GONE: f"{name} removed. Container {vmid} no longer existed.",
            IDENTITY_OTHER: f"{name} removed. Container {vmid} is another guest and was left untouched.",
            IDENTITY_UNVERIFIED: (f"{name} removed. Container {vmid} could not be verified as {name} "
                                  f"and was left untouched."),
        }
        result.update(success=True, container_removed=False, code=f"identity_{verdict}", vmid=vmid,
                      message=messages[verdict])
        return result
    
    logger.info(f"Removing app {app_id} (VMID: {vmid})")
    
    rc, out, err = _run_pve_cmd(["pct", "status", str(vmid)])
    if rc != 0:
        result["message"] = f"Failed to read the container state: {err or out}"
        return result
    if "running" in out.lower():
        rc, _, err = _run_pve_cmd(["pct", "stop", str(vmid)])
        if rc != 0:
            result["message"] = f"Failed to stop container: {err}"
            return result
        time.sleep(2)
    
    # Destroy container
    rc, _, err = _run_pve_cmd(["pct", "destroy", str(vmid), "--purge"])
    
    if rc != 0:
        result["message"] = f"Failed to destroy container: {err}"
        return result
    
    _forget_app(app_id, remove_data)
    result["success"] = True
    result["container_removed"] = True
    result["message"] = f"App {app_id} removed successfully"

    return result


def _forget_app(app_id: str, remove_data: bool) -> None:
    """Drop the registry entry of an app and, if asked, its saved settings."""
    installed = _load_installed()
    if app_id in installed.get("instances", {}):
        del installed["instances"][app_id]
        _save_installed(installed)
    _app_update_cache.pop(app_id, None)
    if remove_data:
        instance_dir = os.path.join(INSTANCES_DIR, app_id)
        if os.path.exists(instance_dir):
            shutil.rmtree(instance_dir)


def get_app_logs(app_id: str, lines: int = 100) -> Dict[str, Any]:
    """Get logs from an app's LXC container."""
    result = {"success": False, "message": "", "logs": ""}
    
    vmid, refusal = _verified_vmid(app_id)
    if not vmid:
        result.update(refusal)
        return result
    
    # Try to get logs from inside container
    rc, out, err = _run_pve_cmd([
        "pct", "exec", str(vmid), "--",
        "tail", "-n", str(lines), "/var/log/messages"
    ])
    
    if rc != 0:
        # Try journalctl
        rc, out, err = _run_pve_cmd([
            "pct", "exec", str(vmid), "--",
            "journalctl", "-n", str(lines), "--no-pager"
        ])
    
    if rc == 0:
        result["success"] = True
        result["logs"] = out
    else:
        result["message"] = f"Failed to get logs: {err}"
        result["logs"] = err
    
    return result


# =================================================================
# Network Detection
# =================================================================
def detect_host_networks() -> List[Dict[str, Any]]:
    """Detect available networks on the Proxmox host."""
    networks = []
    
    try:
        # Get bridges from Proxmox
        rc, out, _ = _run_pve_cmd(["pvesh", "get", "/nodes/localhost/network", "--output-format", "json"])
        
        if rc == 0:
            ifaces = json.loads(out)
            for iface in ifaces:
                if iface.get("type") == "bridge":
                    networks.append({
                        "interface": iface.get("iface", ""),
                        "type": "bridge",
                        "address": iface.get("address", ""),
                        "cidr": iface.get("cidr", ""),
                        "recommended": True
                    })
        
    except Exception as e:
        logger.error(f"Failed to detect networks: {e}")
    
    return networks


# =================================================================
# Network Detection
# =================================================================
def detect_networks() -> List[Dict[str, str]]:
    """
    Detect available network interfaces and their subnets.
    Used for suggesting routes to advertise via Tailscale.
    
    Returns:
        List of dicts with interface name and subnet.
    """
    networks = []
    
    try:
        # Use ip command to get interfaces and their addresses
        proc = subprocess.run(
            ["ip", "-j", "addr", "show"],
            capture_output=True,
            text=True
        )
        
        if proc.returncode == 0:
            interfaces = json.loads(proc.stdout)
            
            for iface in interfaces:
                name = iface.get("ifname", "")
                
                # Skip loopback and virtual interfaces
                if name in ("lo", "docker0") or name.startswith(("veth", "br-", "tap", "fwbr", "fwpr")):
                    continue
                
                # Get IPv4 addresses
                for addr_info in iface.get("addr_info", []):
                    if addr_info.get("family") == "inet":
                        ip = addr_info.get("local", "")
                        prefix = addr_info.get("prefixlen", 24)
                        if ip and not ip.startswith("127."):
                            # Calculate network address
                            ip_parts = ip.split(".")
                            if len(ip_parts) == 4:
                                # Simple network calculation
                                if prefix >= 24:
                                    network = f"{ip_parts[0]}.{ip_parts[1]}.{ip_parts[2]}.0/{prefix}"
                                elif prefix >= 16:
                                    network = f"{ip_parts[0]}.{ip_parts[1]}.0.0/{prefix}"
                                else:
                                    network = f"{ip_parts[0]}.0.0.0/{prefix}"
                                networks.append({
                                    "interface": name,
                                    "subnet": network,
                                    "ip": ip
                                })
    except Exception as e:
        logger.error(f"Failed to detect networks: {e}")
    
    return networks


# =================================================================
# Update Auth Key (for Tailscale re-authentication)
# =================================================================
# ─── Update / upgrade subsystem ──────────────────────────────────────────────
#
# Sprint 14.6: the Tailscale gateway lives in a tiny Alpine LXC. Alpine
# itself doesn't ship a lot of moving parts, but the `tailscale` package
# does cut a release every few weeks (CVE fixes, MagicDNS tweaks, derp
# protocol bumps). We expose two operations:
#
#   * `check_app_update_available(app_id)` — readonly probe. Runs
#     `apk update` (refresh package index) followed by
#     `apk version -l '<' tailscale` (ask: is the installed version
#     older than the upstream one?). Returns the current/latest pair.
#     The raw probe takes ~2 seconds inside the CT, so we cache the
#     result for 24 h (per app_id) — the periodic notification poll
#     and the UI re-uses the same cache.
#
#   * `update_app(app_id)` — applies the upgrade. Runs `apk upgrade`
#     so Alpine + tailscale + libs all roll forward together. If the
#     tailscale package itself moved, we restart the service so the
#     new daemon picks up.

_APP_UPDATE_CACHE_TTL = 86400  # 24h — Tailscale ships maybe twice a month
_app_update_cache: Dict[str, Dict[str, Any]] = {}


def _check_running(app_id: str, adopt: bool = False) -> Tuple[bool, Optional[int], str]:
    """Resolve vmid + check the CT is running. Shared prelude for the
    update helpers below — both bail with the same message shape."""
    vmid, refusal = _verified_vmid(app_id, adopt=adopt)
    if not vmid:
        return False, None, refusal["message"]
    status = get_app_status(app_id)
    if status.get("state") != "running":
        return False, vmid, "Container must be running"
    return True, vmid, ""


def check_app_update_available(app_id: str, force: bool = False) -> Dict[str, Any]:
    """Probe whether the LXC has package updates pending.

    Returns ``{available, current_version, latest_version, packages,
    last_checked_iso, error}``. ``packages`` is the full list of
    upgradable packages so the UI can show a tooltip; ``available`` is
    a convenience boolean that's true whenever ``packages`` is
    non-empty.

    ``force`` bypasses the 24h cache. The notification poll calls with
    ``force=False`` so it doesn't hammer apk; the user clicking
    "re-check" in the UI passes ``force=True``.
    """
    import datetime as _dt

    now = time.time()
    cached = _app_update_cache.get(app_id)
    if not force and cached and now - cached.get("_cached_at", 0) < _APP_UPDATE_CACHE_TTL:
        return cached

    result: Dict[str, Any] = {
        "app_id": app_id,
        "available": False,
        "current_version": None,
        "latest_version": None,
        "packages": [],
        "last_checked_iso": _dt.datetime.utcnow().isoformat() + "Z",
        "error": None,
        "_cached_at": now,
    }

    ok, vmid, msg = _check_running(app_id)
    if not ok:
        result["error"] = msg
        return result

    # Step 1: refresh the apk index. Without this `apk version` checks
    # against whatever was cached at install time and reports stale data.
    rc, _, err = _run_pve_cmd(
        ["pct", "exec", str(vmid), "--", "apk", "update"], timeout=30,
    )
    if rc != 0:
        result["error"] = f"apk update failed: {err.strip()[:200]}"
        return result

    # Step 2: list packages whose installed version is < upstream.
    # `apk version -l '<'` outputs lines like:
    #   tailscale-1.74.0-r1                      < 1.78.3-r0
    rc, out, err = _run_pve_cmd(
        ["pct", "exec", str(vmid), "--", "apk", "version", "-l", "<"],
        timeout=30,
    )
    if rc != 0:
        result["error"] = f"apk version failed: {err.strip()[:200]}"
        return result

    packages: List[Dict[str, str]] = []
    import re as _re
    for line in (out or "").splitlines():
        line = line.strip()
        if not line or line.startswith("Installed:") or "<" not in line:
            continue
        # Split on `<` — left side is the installed pkg, right side is
        # the upstream version string.
        left, _, right = line.partition("<")
        left = left.strip()
        right = right.strip()
        # Left looks like `tailscale-1.74.0-r1` — the package name is
        # everything before the first `-<digit>` chunk.
        m = _re.match(r"^(.+?)-(\d.+)$", left)
        if not m:
            continue
        name = m.group(1)
        current = m.group(2)
        packages.append({"name": name, "current": current, "latest": right})
        if name == "tailscale":
            result["current_version"] = current
            result["latest_version"] = right

    result["packages"] = packages
    result["available"] = bool(packages)

    # Always surface the *installed* tailscale version, even when there
    # is no update pending — the UI uses it for the "Tailscale v… · No
    # updates available" line so the operator sees what's running
    # without scrolling through `pct exec`. Cheap (~50ms) so we run it
    # unconditionally; fail-soft keeps the rest of the result valid if
    # tailscale isn't installed in the CT for some reason.
    #
    # `apk info tailscale` (without -v) prints lines like:
    #   tailscale-1.90.9-r5 description:
    #   ...
    # The version comes off the first whitespace-separated token. We
    # avoid `apk info -v` here because on recent Alpine that flag
    # outputs the description+URL+size, not the version+release.
    if not result["current_version"]:
        try:
            rc_v, out_v, _ = _run_pve_cmd(
                ["pct", "exec", str(vmid), "--", "apk", "info", "tailscale"],
                timeout=10,
            )
            if rc_v == 0:
                for ln in (out_v or "").splitlines():
                    token = ln.strip().split()[0] if ln.strip() else ""
                    m_v = _re.match(r"^tailscale-(\d.+)$", token)
                    if m_v:
                        result["current_version"] = m_v.group(1)
                        break
        except Exception:
            pass

    # When Tailscale itself isn't in the update list but other packages
    # inside the container are, `latest_version` stays None and downstream
    # notification renders "— v" / "🟢 Latest: v" with a dangling prefix.
    # Anchor it to the installed version so the notification reads
    # cleanly ("current == latest" tells the operator Tailscale itself
    # is unchanged, only sidecar packages are updating).
    if result["current_version"] and not result["latest_version"]:
        result["latest_version"] = result["current_version"]

    _app_update_cache[app_id] = result
    return result


def update_app(app_id: str) -> Dict[str, Any]:
    """Run `apk upgrade` inside the LXC and restart the tailscale
    service if its package was updated.

    Returns ``{success, message, packages_updated, tailscale_restarted}``.
    Cache for `check_app_update_available` is invalidated on success
    so the next status read reflects reality.
    """
    result: Dict[str, Any] = {
        "app_id": app_id,
        "success": False,
        "message": "",
        "packages_updated": [],
        "tailscale_restarted": False,
    }

    ok, vmid, msg = _check_running(app_id, adopt=True)
    if not ok:
        result["message"] = msg
        return result

    # Installs from earlier versions get the forwarding of the gateway here,
    # also when no package is pending; tailscale restarts once below.
    forwarding_changed = _gateway_forwarding(app_id, vmid, restart_tailscale=False)

    # Snapshot of what's about to change so we can report back.
    pre = check_app_update_available(app_id, force=True)
    if pre.get("error"):
        result["message"] = pre["error"]
        return result
    pending = pre.get("packages", [])
    if not pending:
        # Even when there's nothing to apply, drop the cached result.
        # The frontend's "is there an update?" check might still be
        # serving an older "available: true" entry from before another
        # process or admin upgraded the CT manually — invalidating
        # ensures the next probe rebuilds from reality.
        _app_update_cache.pop(app_id, None)
        if forwarding_changed:
            rc2, _, _ = _run_pve_cmd(
                ["pct", "exec", str(vmid), "--", "rc-service", "tailscale", "restart"],
                timeout=60,
            )
            result["tailscale_restarted"] = rc2 == 0
        result["success"] = True
        result["message"] = "No updates pending"
        return result

    # Refresh + upgrade in a single shell so transient apk lock issues
    # surface only once. `--no-cache` skips persisting the index — the
    # CT is small, we don't want to bloat it.
    print(f"[*] Running apk upgrade in CT {vmid} for app {app_id}...")
    rc, out, err = _run_pve_cmd(
        ["pct", "exec", str(vmid), "--", "sh", "-c",
         "apk update && apk upgrade --no-cache"],
        timeout=300,  # bigger packages can take a minute or two on slow links
    )
    if rc != 0:
        result["message"] = f"apk upgrade failed: {err.strip()[:300] or out.strip()[:300]}"
        return result

    result["packages_updated"] = pending
    tailscale_changed = any(p["name"] == "tailscale" for p in pending)

    # Restart only when tailscale was the one that moved. Restarting
    # always would force a brief disconnect every cycle even when only
    # libs changed.
    if tailscale_changed or forwarding_changed:
        rc2, _, err2 = _run_pve_cmd(
            ["pct", "exec", str(vmid), "--", "rc-service", "tailscale", "restart"],
            timeout=60,
        )
        if rc2 == 0:
            result["tailscale_restarted"] = True
        else:
            # Upgrade itself succeeded; service restart didn't. Surface
            # both bits so the UI can show a partial-success banner.
            result["message"] = (
                f"Upgrade applied but tailscale restart failed: "
                f"{err2.strip()[:200]}"
            )

    # Drop the cached availability so the next probe picks up the new
    # state. Don't re-probe synchronously — the user just spent up to a
    # few minutes waiting; the UI can fetch when it's ready.
    _app_update_cache.pop(app_id, None)

    result["success"] = True
    if not result["message"]:
        n = len(pending)
        result["message"] = f"{n} package{'s' if n != 1 else ''} updated"
    return result


def update_auth_key(app_id: str, auth_key: str) -> Dict[str, Any]:
    """Log a running gateway in again with a new Tailscale auth key. Every
    Tailscale setting of the container is kept, also those changed in it
    after the deployment. Logging in again drops the connection for a
    moment; when the new key is rejected, the previous login is brought
    back up if the node still holds it."""
    result = {"success": False, "message": "", "app_id": app_id}
    
    vmid, refusal = _verified_vmid(app_id, adopt=True)
    if not vmid:
        result.update(refusal)
        return result
    
    # Check if container is running
    status = get_app_status(app_id)
    if status.get("state") != "running":
        result["message"] = "Container must be running to update auth key"
        return result
    
    logger.info(f"Updating auth key for {app_id} (VMID: {vmid})")
    _gateway_forwarding(app_id, vmid, restart_tailscale=False)
    print(f"[*] Updating auth key for {app_id}...")
    return _reauth_node(vmid, auth_key, result)


def _reauth_node(vmid: int, auth_key: str, result: Dict[str, Any],
                 restart: Optional[Callable[[int], None]] = None) -> Dict[str, Any]:
    """Log the tailscale of a running container in again with a new key and
    fill ``result`` with the outcome. Shared by the LXC and OCI gateways;
    ``restart`` is passed to _tailscale_resume."""
    before = _tailscale_status(vmid)
    previous_key = _tailscale_node_key(before)
    was_running = before.get("BackendState") == "Running"
    was_connected = not _tailscale_disconnection(before)
    print(f"[*] Authenticating with new key...")
    failure, needs_approval, touched = _tailscale_reauth(vmid, auth_key, previous_key)
    if failure:
        logger.error(f"Failed to update auth key: {failure}")
        restored = _tailscale_resume(vmid, restart) if was_running and touched else {}
        renewed = _tailscale_node_key(restored)
        if renewed and renewed != previous_key:
            failure = ""
    if failure:
        last = (restored or _tailscale_status(vmid)) if touched else before
        current_key = _tailscale_node_key(last)
        if current_key and current_key != previous_key:
            # The key was accepted and replaced the previous login; only the
            # connection is missing.
            replaced = " and replaced the previous login" if previous_key else ""
            result["message"] = (f"The new auth key was accepted{replaced}, but the gateway did not connect "
                                 "to the Tailscale control server"
                                 f"{_disconnection_detail(_tailscale_disconnection(last))}.")
            result["previous_login_kept"] = False
            return result
        if previous_key and touched and was_running and _tailscale_control_unreachable(last):
            # The restart dropped the new key before it reached the server;
            # the node still holds its previous login.
            result["message"] = (f"Failed to authenticate: {failure}. The Tailscale control server could not "
                                 "be reached, so the new auth key was not used and nothing was changed; the "
                                 "gateway connects again with its previous login once the server is reachable.")
            result["previous_login_kept"] = True
            return result
        kept = bool(restored) if touched else was_connected
        if kept:
            note = "The gateway keeps its previous login."
        elif not touched:
            note = "Nothing was changed; the gateway is still not connected to Tailscale."
        elif was_running:
            note = "The previous login could not be brought back; the gateway is not connected to Tailscale."
        else:
            note = "The gateway is not logged in to Tailscale."
        result["message"] = f"Failed to authenticate: {failure}. {note}"
        result["previous_login_kept"] = kept
        return result
    
    print(f"[OK] Auth key updated successfully")
    result["success"] = True
    result["needs_approval"] = needs_approval
    result["message"] = ("Auth key updated. Approve the device in the Tailscale admin console to connect it."
                         if needs_approval else "Auth key updated successfully")
    return result


# =================================================================
# Runtime Detection (for backward compatibility)
# =================================================================
def detect_runtime() -> Dict[str, Any]:
    """Check if Proxmox OCI support is available."""
    pve_info = check_proxmox_version()
    
    return {
        "available": pve_info["oci_support"],
        "runtime": "proxmox-lxc" if pve_info["oci_support"] else None,
        "version": pve_info.get("version"),
        "path": shutil.which("pct"),
        "error": pve_info.get("error")
    }


# =================================================================
# CLI Interface
# =================================================================
if __name__ == "__main__":
    import argparse
    
    parser = argparse.ArgumentParser(description="ProxMenux OCI Manager")
    subparsers = parser.add_subparsers(dest="command", help="Commands")
    
    # Deploy command
    deploy_parser = subparsers.add_parser("deploy", help="Deploy an app")
    deploy_parser.add_argument("--app-id", required=True, help="App ID")
    deploy_parser.add_argument("--config", default="{}", help="JSON config")
    
    # Status command
    status_parser = subparsers.add_parser("status", help="Get app status")
    status_parser.add_argument("--app-id", required=True, help="App ID")
    
    # Control commands
    start_parser = subparsers.add_parser("start", help="Start app")
    start_parser.add_argument("--app-id", required=True)
    
    stop_parser = subparsers.add_parser("stop", help="Stop app")
    stop_parser.add_argument("--app-id", required=True)
    
    remove_parser = subparsers.add_parser("remove", help="Remove app")
    remove_parser.add_argument("--app-id", required=True)
    
    # List commands
    subparsers.add_parser("list", help="List available apps")
    subparsers.add_parser("installed", help="List installed apps")
    subparsers.add_parser("runtime", help="Check runtime")
    
    args = parser.parse_args()
    
    if args.command == "deploy":
        config = json.loads(args.config)
        result = deploy_app(args.app_id, config, "cli")
        print(json.dumps(result, indent=2))
    elif args.command == "status":
        print(json.dumps(get_app_status(args.app_id), indent=2))
    elif args.command == "start":
        print(json.dumps(start_app(args.app_id), indent=2))
    elif args.command == "stop":
        print(json.dumps(stop_app(args.app_id), indent=2))
    elif args.command == "remove":
        print(json.dumps(remove_app(args.app_id), indent=2))
    elif args.command == "list":
        print(json.dumps(list_available_apps(), indent=2))
    elif args.command == "installed":
        print(json.dumps(list_installed_apps(), indent=2))
    elif args.command == "runtime":
        print(json.dumps(detect_runtime(), indent=2))
    else:
        parser.print_help()
