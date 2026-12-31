#!/usr/bin/env python3
"""
ProxMenux Terminal WebSocket Routes
Provides a WebSocket endpoint for interactive terminal sessions
"""

from flask import Blueprint, g, jsonify, request
from flask_sock import Sock
import subprocess
import os
import pty
import queue
import re
import secrets
import select
import socket
import struct
import fcntl
import termios
import threading
import time
import requests
import json
import tempfile
import base64

import permissions
from jwt_middleware import require_admin_scope, require_auth

# Allowed shape for interaction_id used as a file path component when writing
# the response file. Bounded length, no separators, no path traversal. See
# audit Tier 1 #11.
_SAFE_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')

# ─── WebSocket auth ticket pattern ───────────────────────────────────────
#
# The WebSocket browser API does not allow custom request headers, so we
# cannot send `Authorization: Bearer <jwt>` on the handshake. Instead the
# client first POSTs to /api/terminal/ticket (which DOES require the JWT) to
# receive a single-use, short-lived ticket. The ticket is then passed as a
# `?ticket=...` query string when opening the WebSocket. The handshake
# atomically consumes the ticket — if the ticket is missing, expired, or
# already used, the WS is closed immediately.
#
# Tickets live in an in-memory dict guarded by a lock. TTL is intentionally
# short (5 s) — the client should issue and use the ticket immediately.
# See audit Tier 1 #2 + #17d.

_TERMINAL_TICKETS = {}     # ticket (str) -> (created_at_ts, permissions, account key)
_TICKETS_LOCK = threading.Lock()
_TICKET_TTL = 5            # seconds
_TICKET_MAX_INFLIGHT = 256 # sanity cap to keep memory bounded


def _issue_terminal_ticket(granted=frozenset(permissions.PERMISSIONS), owner=None):
    """Issue a fresh ticket carrying the permissions of whoever asked for it,
    and prune expired entries while holding the lock."""
    now = time.time()
    cutoff = now - _TICKET_TTL
    ticket = secrets.token_urlsafe(32)
    with _TICKETS_LOCK:
        # Prune expired tickets first.
        if _TERMINAL_TICKETS:
            for k in [k for k, v in _TERMINAL_TICKETS.items() if v[0] < cutoff]:
                _TERMINAL_TICKETS.pop(k, None)
        # Hard cap as a defense against accidental leaks.
        if len(_TERMINAL_TICKETS) >= _TICKET_MAX_INFLIGHT:
            # Drop the oldest to make room (FIFO-ish; dict preserves insertion order).
            try:
                oldest = next(iter(_TERMINAL_TICKETS))
                _TERMINAL_TICKETS.pop(oldest, None)
            except StopIteration:
                pass
        _TERMINAL_TICKETS[ticket] = (now, frozenset(granted), owner)
    return ticket


def _take_terminal_ticket(ticket, *, account=False):
    """Atomically consume a ticket and return the permissions it carries, or
    None when it is missing, expired or already used."""
    if not ticket or not isinstance(ticket, str):
        return None
    now = time.time()
    with _TICKETS_LOCK:
        entry = _TERMINAL_TICKETS.pop(ticket, None)
    if entry is None:
        return None
    issued_at, granted, owner = entry
    if now - issued_at > _TICKET_TTL:
        return None
    return (granted, owner) if account else granted


def _consume_terminal_ticket(ticket, need):
    """Validate and atomically consume a ticket. Returns True iff valid, fresh
    and issued to someone with the permission `need`."""
    granted = _take_terminal_ticket(ticket)
    return granted is not None and need in granted


def _ws_auth_check(need):
    """Return True iff the current WebSocket handshake is authorized to proceed.

    Every WebSocket runs something: a root terminal, a script or an update.
    An open Monitor lets it through, as its owner chose; with an account a
    single-use ticket in the `ticket` query parameter is required, and a
    Monitor that is read-only or not yet set up refuses it.
    """
    granted = _ws_granted()
    return granted is not None and need in granted


def _ws_granted(*, account=False):
    """The permissions of the current WebSocket handshake: all of them on an
    open Monitor, those of its ticket otherwise, None when not authorized."""
    try:
        from auth_manager import access_mode
        mode = access_mode()
    except Exception:
        # If auth status can't be loaded (DB error / missing module), fail
        # closed — better to refuse a terminal than to grant root unauth.
        return None
    if mode == 'open':
        grants = frozenset(permissions.PERMISSIONS)
        if account:
            from catalog_collections import LOCAL_OWNER
            return grants, LOCAL_OWNER
        return grants
    if mode not in ('password', 'proxmox'):
        return None
    ticket = request.args.get('ticket', '')
    return _take_terminal_ticket(ticket, account=True) if account else _take_terminal_ticket(ticket)


# The scripts /ws/script runs, each with the parameters it accepts and the
# permission it needs. No other script is run: a menu reaches every option of
# ProxMenux, whatever the page that opened it. The parameters become variables
# of a root bash, so nothing else is passed: a name such as BASH_FUNC_*,
# BASH_ENV, LD_PRELOAD or PATH would run code of the client's choice.
_SCRIPT_PARAMS = {
    'oci/manage_instance.sh': frozenset({'VMID', 'ACTION', 'KEEP_BACKUP'}),
    'catalog/run_item.sh': frozenset({'KIND', 'ITEM', 'ADVANCED', 'ACTION'}),
    'post_install/update_post_install_function.sh': frozenset({'FUNCTIONS_BATCH'}),
    'backup_restore/restore/monitor_apply.sh': frozenset({'STAGING', 'MODE', 'PATHS', 'ROLLBACK_EXECUTE'}),
    'gpu_tpu/switch_gpu_mode_direct.sh': frozenset({'GPU_SWITCH_PARAMS'}),
    'gpu_tpu/intel_igpu_sriov.sh': frozenset({'SRIOV_ACTION', 'SRIOV_VFS', 'SRIOV_VF', 'SRIOV_VMID'}),
    'gpu_tpu/nvidia_installer.sh': frozenset(),
    'gpu_tpu/amd_gpu_tools.sh': frozenset(),
    'gpu_tpu/intel_gpu_tools.sh': frozenset(),
    'gpu_tpu/install_coral.sh': frozenset(),
    'security/fail2ban_installer.sh': frozenset(),
    'security/lynis_installer.sh': frozenset(),
    'utilities/proxmox_update.sh': frozenset(),
}
# What each script needs, as the page that runs it asks; the others need
# `execute`.
_SCRIPT_NEEDS = {
    'post_install/update_post_install_function.sh': 'update',
    # Restoring a host backup rewrites the host as root.
    'backup_restore/restore/monitor_apply.sh': 'admin',
    # It changes the boot configuration and gives VMs raw PCI devices.
    'gpu_tpu/intel_igpu_sriov.sh': 'admin',
    'utilities/proxmox_update.sh': 'update',
}
_SCRIPT_COMMON_PARAMS = frozenset({'EXECUTION_MODE'})
_SCRIPT_PARAM_NAME_RE = re.compile(r'^[A-Z][A-Z0-9_]{0,63}$')
_SCRIPT_PARAM_MAX_LEN = 65536
# What an OCI instance action needs, as the same action needs elsewhere in
# the Monitor: removing a container is administering, updating is `update`.
_OCI_ACTION_NEEDS = {
    'remove': 'admin',
    'update': 'update',
    'upgrade-database': 'update',
    'recreate': 'update',
    'recover': 'update',
    'modify': 'guests',
    # Finishing an installation kept when its start check ran out of time.
    'check': 'execute',
}
_UNSAFE_ENV_NAMES = frozenset({'BASH_ENV', 'ENV', 'SHELLOPTS', 'BASHOPTS', 'PS4'})


def _script_params(relative, params):
    """The validated parameters of a script, as strings, or raise ValueError."""
    if relative not in _SCRIPT_PARAMS:
        raise ValueError('This script is not run from the Monitor')
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ValueError('Invalid script parameters')
    allowed = _SCRIPT_PARAMS[relative] | _SCRIPT_COMMON_PARAMS
    clean = {}
    for name, value in params.items():
        if (not isinstance(name, str) or not _SCRIPT_PARAM_NAME_RE.match(name)
                or name not in allowed):
            raise ValueError(f'Parameter not accepted by this script: {str(name)[:64]}')
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ValueError(f'Invalid value for {name}')
        value = str(value)
        if '\x00' in value or len(value) > _SCRIPT_PARAM_MAX_LEN:
            raise ValueError(f'Invalid value for {name}')
        clean[name] = value
    return clean


def _script_need(relative, params):
    """The permission a script run needs, from the script and its action."""
    if relative == 'oci/manage_instance.sh':
        return _OCI_ACTION_NEEDS.get(params.get('ACTION', ''), 'admin')
    if relative == 'catalog/run_item.sh':
        # Installing an OCI application or running a Community Scripts script
        # is running a tool. A ProxMenux option opens its menu, which reaches
        # every option, removing guests and resetting the Monitor's password
        # among them; a plugin's app is administered as every plugin route is.
        # The Secure Gateway joins the host's network to a tailnet.
        if params.get('KIND') == 'oci-queue':
            entries = params.get('ITEM', '').split(',')
            if len(entries) > 50 or any(
                    not re.fullmatch(r'(?:custom|unattended):[A-Za-z0-9][A-Za-z0-9._-]{0,127}', entry)
                    or entry.split(':')[1].casefold() == 'tailscale-gateway' for entry in entries):
                raise ValueError('Invalid installation queue')
            return 'execute'
        if params.get('KIND') == 'oci' and params.get('ITEM', '').casefold() == 'tailscale-gateway':
            return 'admin'
        return 'execute' if params.get('KIND') in ('oci', 'cs') else 'admin'
    return _SCRIPT_NEEDS.get(relative, 'execute')


def _script_env(params, web_log_path, granted=None):
    """The environment of a script: the Monitor's own, without what changes
    how bash starts, plus the validated parameters and the permissions of
    the account, so a menu the script opens offers no more than they allow."""
    env = {k: v for k, v in os.environ.items()
           if k not in _UNSAFE_ENV_NAMES and not k.startswith('BASH_FUNC_')
           and k not in ('PROXMENUX_MONITOR_PERMISSIONS', 'PROXMENUX_QUEUE_FD',
                         'PROXMENUX_QUEUE_EXIT_CODES', 'PROXMENUX_QUEUE_PROMPTS')}
    env.update(params)
    if granted is not None:
        env['PROXMENUX_MONITOR_PERMISSIONS'] = ' '.join(sorted(granted))
    env['EXECUTION_MODE'] = 'web'
    env['WEB_LOG'] = web_log_path
    env['PYTHONUNBUFFERED'] = '1'
    env['TERM'] = 'xterm-256color'
    return env

terminal_bp = Blueprint('terminal', __name__)
sock = Sock()

# Active terminal sessions
active_sessions = {}

_script_completion_hook = None
_script_completion_hook_lock = threading.Lock()


def set_script_completion_hook(callback):
    """Register the backend hook invoked after a streamed script exits."""
    global _script_completion_hook
    with _script_completion_hook_lock:
        _script_completion_hook = callback


def _run_script_completion_hook(script_path, params, exit_code, duration_seconds):
    with _script_completion_hook_lock:
        callback = _script_completion_hook
    if callback is None:
        return
    try:
        callback(
            script_path=script_path,
            params=dict(params or {}),
            exit_code=int(exit_code),
            duration_seconds=max(0, int(duration_seconds)),
        )
    except Exception as exc:
        print(f"[ProxMenux] script completion hook failed: {exc}", flush=True)


@terminal_bp.route('/api/lxc-update-jobs', methods=['GET'])
@require_admin_scope
def lxc_update_jobs_status():
    """Read-only recovery after login. This never creates or restarts a job."""
    from lxc_update_jobs import list_jobs
    return jsonify({'jobs': list_jobs()})


@sock.route('/ws/lxc-update/<run_id>')
def lxc_update_viewer(ws, run_id):
    """An authenticated viewer, deliberately not the owner of the update."""
    if not _ws_auth_check("update"):
        ws.close(reason=1008, message="Authentication required")
        return
    from lxc_update_jobs import get, start
    try:
        init = json.loads(ws.receive(timeout=10))
        if not isinstance(init, dict) or type(init.get('resume')) is not bool:
            raise ValueError("Invalid update job request")
        offset = init.get('offset', 0)
        if type(offset) is not int or offset < 0:
            raise ValueError("Invalid update output cursor")
        if init['resume']:
            job = get(run_id, init.get('vmid'))
        else:
            job = start(run_id, init.get('script_path'), init.get('params'),
                        _run_script_completion_hook)
        revision = -1
        while True:
            view = job.read(offset)
            if view['text'] or view['offset'] != offset:
                ws.send(json.dumps({'type': 'job_output', 'text': view['text'],
                                    'offset': view['offset'], 'truncated': view['truncated']}))
                offset = view['offset']
            if view['revision'] != revision:
                revision = view['revision']
                # A second viewer must also dismiss a question already
                # answered elsewhere, or cleared when the job ends.
                ws.send(json.dumps({'type': 'web_interaction',
                                    'interaction': view['interaction']}))
            if view['state'] == 'complete':
                ws.send(json.dumps({'type': 'script_complete', 'exit_code': view['exit_code']}))
                break
            data = ws.receive(timeout=0.2)
            if data is None:
                continue
            try:
                message = json.loads(data)
            except (TypeError, ValueError):
                message = data
            if isinstance(message, dict) and message.get('type') == 'ping':
                ws.send('{"type":"pong"}')
            else:
                job.input(message if isinstance(message, dict) else data)
    except (ValueError, KeyError, OSError, TypeError) as exc:
        try:
            ws.send(json.dumps({'type': 'job_unavailable', 'message': str(exc)}))
        except Exception:
            pass
    except Exception:
        # Viewer loss, including auth expiry/reload, has no job side effects.
        pass
    # No process termination, PTY close or completion callback here. The job's
    # worker alone owns those, even while no viewer is authenticated/connected.

def _host_update_completed(script_path, params, exit_code, duration_seconds):
    """Invalidate health even when no viewer is left to close its modal."""
    from health_monitor import health_monitor
    for key in ('updates_check', 'overall_health', '_bg_overall', '_bg_detailed'):
        health_monitor.last_check_times.pop(key, None)
        health_monitor.cached_results.pop(key, None)


@terminal_bp.route('/api/host-update-jobs', methods=['GET'])
@require_admin_scope
def host_update_jobs_status():
    from host_update_jobs import list_jobs
    return jsonify({'jobs': list_jobs()})


@terminal_bp.route('/api/host-update-jobs/<run_id>/result', methods=['GET'])
@require_admin_scope
def host_update_result(run_id):
    """Read a completed owner's retained output; never create or resume a job."""
    from host_update_jobs import get
    try:
        view = get(run_id).read(0)
    except (ValueError, KeyError):
        return jsonify({'error': 'Host update result is unavailable'}), 404
    if view['state'] != 'complete' or type(view['exit_code']) is not int:
        return jsonify({'error': 'Host update has not completed'}), 409
    response = jsonify({key: view[key] for key in ('state', 'exit_code', 'text', 'truncated')})
    response.headers['Cache-Control'] = 'no-store'
    return response


@sock.route('/ws/host-update/<run_id>')
def host_update_viewer(ws, run_id):
    """New fixed-script contract; existing script/LXC routes stay intact."""
    if not _ws_auth_check("update"):
        ws.close(reason=1008, message="Authentication required")
        return
    from host_update_jobs import get, start
    try:
        init = json.loads(ws.receive(timeout=10))
        if (not isinstance(init, dict) or set(init) - {'resume', 'offset'}
                or type(init.get('resume')) is not bool):
            raise ValueError("Invalid host update request")
        offset = init.get('offset', 0)
        if type(offset) is not int or offset < 0:
            raise ValueError("Invalid host update cursor")
        job = get(run_id) if init['resume'] else start(run_id, _host_update_completed)
        revision = -1
        while True:
            view = job.read(offset)
            if view['text'] or view['offset'] != offset:
                ws.send(json.dumps({'type': 'job_output', 'text': view['text'],
                                    'offset': view['offset'], 'truncated': view['truncated']}))
                offset = view['offset']
            if view['revision'] != revision:
                revision = view['revision']
                ws.send(json.dumps({'type': 'web_interaction', 'interaction': view['interaction']}))
                ws.send(json.dumps({'type': 'host_update_state', 'state': view['state'],
                                    'attention_reason': view['attention_reason']}))
            if view['state'] == 'complete':
                ws.send(json.dumps({'type': 'script_complete', 'exit_code': view['exit_code']}))
                break
            data = ws.receive(timeout=.2)
            if data is None:
                if getattr(ws, 'connected', True) is False or getattr(ws, 'closed', False) is True:
                    break
                continue
            try:
                message = json.loads(data)
            except (TypeError, ValueError):
                message = data
            if isinstance(message, dict) and message.get('type') == 'ping':
                ws.send('{"type":"pong"}')
            else:
                job.input(message)
    except (ValueError, KeyError, OSError, TypeError) as exc:
        try:
            ws.send(json.dumps({'type': 'job_unavailable', 'message': str(exc)}))
        except Exception:
            pass
    except Exception:
        pass  # An observer disconnect never signals the owner or its PTY.


@terminal_bp.route('/api/terminal/health', methods=['GET'])
@require_auth
def terminal_health():
    """Health check for terminal service"""
    return {'success': True, 'active_sessions': len(active_sessions)}


@terminal_bp.route('/api/terminal/ticket', methods=['POST'])
@require_admin_scope
def issue_terminal_ticket_route():
    """Issue a single-use, short-lived ticket for opening a terminal WebSocket.

    The browser WebSocket API doesn't support custom request headers, so the
    Bearer token we use for REST calls cannot be sent on the handshake. The
    client POSTs here (with the Bearer token), receives a one-shot ticket,
    and immediately opens the WS appending `?ticket=<value>`. See audit
    Tier 1 #17d.
    """
    import auth_manager
    # Internal cache refreshes have no user and never need a ticket.
    if not hasattr(g, "identity"):
        return jsonify(error="identity_required"), 403
    granted = g.identity["permissions"]
    username = g.identity["username"]
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    shell = data.get("shell") is True
    if shell and "terminal" not in granted:
        return jsonify(error="terminal_required"), 403

    # Backup and update tickets use this route too. Removing the terminal
    # grant even when no shell was requested keeps generic tickets separate.
    confirm = False
    if ("terminal" in granted and username and not username.startswith(auth_manager.OIDC_PREFIX)
            and os.path.lexists(auth_manager.CONFIG_DIR / "terminal-reauth")):
        import pve_auth
        bearer = request.headers.get("Authorization", "").split()
        if len(bearer) != 2 or not pve_auth.is_ticket(bearer[1]):
            account = auth_manager.find_user(username)
            if not account or account.get("disabled"):
                return jsonify(error="session_changed"), 403
            granted = granted - {"terminal"}
            confirm = shell
            if confirm and "password" not in data:
                return jsonify(confirm_terminal=True, username=username,
                               requires_totp=bool(account.get("totp_enabled")))
    if "password" in data:
        if not confirm or data.get("username") != username:
            return jsonify(error="session_changed"), 403
        from flask_auth_routes import confirm_terminal
        refusal = confirm_terminal(username, data)
        if refusal is not None:
            return refusal
        granted = {"terminal"}
    return jsonify({
        'success': True,
        'ticket': _issue_terminal_ticket(granted, auth_manager.account_owner_key(username)),
        'ttl_seconds': _TICKET_TTL,
    })

@terminal_bp.route('/api/terminal/search-command', methods=['GET'])
@require_admin_scope
def search_command():
    """Proxy endpoint for cheat.sh API to avoid CORS issues"""
    query = request.args.get('q', '')
    
    if not query or len(query) < 2:
        return jsonify({'error': 'Query too short'}), 400
    
    try:
        url = f'https://cht.sh/{query.replace(" ", "+")}?QT'
        headers = {
            'User-Agent': 'curl/7.68.0'
        }
        
        response = requests.get(url, headers=headers, timeout=10)
        
        if response.status_code == 200:
            content = response.text
            examples = []
            current_description = []
            
            for line in content.split('\n'):
                stripped = line.strip()
                
                # Ignorar líneas vacías
                if not stripped:
                    continue
                
                # Si es un comentario
                if stripped.startswith('#'):
                    # Acumular descripciones
                    current_description.append(stripped[1:].strip())
                # Si no es comentario, es un comando
                elif stripped and not stripped.startswith('http'):
                    # Unir las descripciones acumuladas
                    description = ' '.join(current_description) if current_description else ''
                    
                    examples.append({
                        'description': description,
                        'command': stripped
                    })
                    
                    # Reset the descriptions for the next command
                    current_description = []
            
            return jsonify({
                'success': True,
                'examples': examples
            })
        else:
            return jsonify({
                'success': False,
                'error': f'API returned status {response.status_code}'
            }), response.status_code
            
    except requests.Timeout:
        return jsonify({
            'success': False,
            'error': 'Request timeout'
        }), 504
    except Exception as e:
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500

def set_winsize(fd, rows, cols):
    """Set terminal window size"""
    try:
        winsize = struct.pack('HHHH', rows, cols, 0, 0)
        fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)
    except Exception as e:
        print(f"Error setting window size: {e}")

def read_and_forward_output(master_fd, ws):
    """Read from PTY and send to WebSocket"""
    while True:
        try:
            # Use select with timeout to check if data is available
            r, _, _ = select.select([master_fd], [], [], 0.01)
            if master_fd in r:
                try:
                    data = os.read(master_fd, 4096)
                    if data:
                        ws.send(data.decode('utf-8', errors='ignore'))
                    else:
                        break
                except OSError:
                    break
        except Exception as e:
            print(f"Error reading from PTY: {e}")
            break

@sock.route('/ws/terminal')
def terminal_websocket(ws):
    """WebSocket endpoint for terminal sessions"""

    # Validate the single-use auth ticket BEFORE opening any pty / spawning bash.
    # If the ticket is missing or invalid (and auth is enabled), refuse the
    # handshake — otherwise this endpoint is a root shell available to anyone
    # who can reach the port. See audit Tier 1 #2.
    if not _ws_auth_check("terminal"):
        try:
            ws.send(json.dumps({"type": "error", "message": "Unauthorized"}))
        except Exception:
            pass
        try:
            ws.close()
        except Exception:
            pass
        return

    # Create pseudo-terminal
    master_fd, slave_fd = pty.openpty()

    # Start bash process. Issue #182:
    # - `-li` (login + interactive) so /etc/profile + ~/.bash_profile +
    #   ~/.profile + ~/.bashrc all run — without this, Starship / atuin /
    #   ble.sh / nerd font configurations never load.
    # - PS1 was hardcoded in env, which overrode the user's ~/.bashrc
    #   PS1 every time. Drop it so the user's prompt wins.
    # - COLORTERM=truecolor unlocks 24-bit (true color) rendering in
    #   xterm.js, required by Nerd Fonts / Starship icons.
    # - LANG/LC_ALL UTF-8 fallback so non-ASCII glyphs (Nerd Font icons,
    #   accented hostnames) render correctly even on systems where the
    #   user's profile didn't already set a locale.
    _term_env = os.environ.copy()
    _term_env.setdefault('TERM', 'xterm-256color')
    _term_env.setdefault('COLORTERM', 'truecolor')
    _term_env.setdefault('LANG', 'C.UTF-8')
    _term_env.setdefault('LC_ALL', 'C.UTF-8')
    # Inherited by every child of this shell (including `menu`), so the
    # update path can tell it's running inside a WebSocket-backed session
    # that would be cut mid-install if the Monitor service restarted.
    _term_env['PROXMENUX_TERMINAL'] = 'monitor'
    _term_env.pop('PS1', None)
    _home = _term_env.get('HOME') or os.path.expanduser('~') or '/root'

    shell_process = subprocess.Popen(
        ['/bin/bash', '-li'],
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        preexec_fn=os.setsid,
        cwd=_home,
        env=_term_env,
    )
    
    session_id = id(ws)
    active_sessions[session_id] = {
        'process': shell_process,
        'master_fd': master_fd
    }
    
    # Set non-blocking mode for master_fd
    flags = fcntl.fcntl(master_fd, fcntl.F_GETFL)
    fcntl.fcntl(master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)
    
    # Set initial terminal size
    set_winsize(master_fd, 30, 120)
    
    # Start thread to read PTY output and forward to WebSocket
    output_thread = threading.Thread(
        target=read_and_forward_output,
        args=(master_fd, ws),
        daemon=True
    )
    output_thread.start()
    
    try:
        while True:
            # Receive data from WebSocket (blocking)
            data = ws.receive(timeout=None)
            
            if data is None:
                # Client closed connection
                break

            handled = False

            # Try to handle JSON control messages (e.g. resize)
            if isinstance(data, str):
                try:
                    msg = json.loads(data)
                except Exception:
                    msg = None

                if isinstance(msg, dict):
                    msg_type = msg.get('type')
                    
                    # Handle ping messages (heartbeat to keep connection alive)
                    if msg_type == 'ping':
                        try:
                            ws.send(json.dumps({'type': 'pong'}))
                        except:
                            pass
                        handled = True
                    
                    # Handle resize messages
                    elif msg_type == 'resize':
                        cols = int(msg.get('cols', 120))
                        rows = int(msg.get('rows', 30))
                        set_winsize(master_fd, rows, cols)
                        handled = True

            if handled:
                # Control message processed, do not send to bash
                continue

            # Optional: legacy resize escape sequence support
            if isinstance(data, str) and data.startswith('\x1b[8;'):
                try:
                    parts = data[4:-1].split(';')
                    rows, cols = int(parts[0]), int(parts[1])
                    set_winsize(master_fd, rows, cols)
                    continue
                except Exception:
                    pass
            
            # Send input to bash
            try:
                os.write(master_fd, data.encode('utf-8'))
            except OSError as e:
                print(f"Error writing to PTY: {e}")
                break
            
            # Check if process is still alive
            if shell_process.poll() is not None:
                break
                
    except Exception as e:
        print(f"Terminal session error: {e}")
    finally:
        # Cleanup
        try:
            shell_process.terminate()
            shell_process.wait(timeout=1)
        except:
            try:
                shell_process.kill()
            except:
                pass
        
        try:
            os.close(master_fd)
        except:
            pass
        
        try:
            os.close(slave_fd)
        except:
            pass
        
        if session_id in active_sessions:
            del active_sessions[session_id]

@sock.route('/ws/script/<session_id>')
def script_websocket(ws, session_id):
    """WebSocket endpoint for executing scripts with hybrid web mode"""

    # Auth gate first — see /ws/terminal for the rationale. Without this an
    # unauth attacker who can craft an `init_data` payload pointing at any
    # bash script gets remote code execution as root. See audit Tier 1 #2.
    granted, owner = _ws_granted(account=True) or (None, None)
    if not granted or not granted & {'execute', 'guests', 'update', 'backup', 'admin'}:
        try:
            ws.send('{"type": "error", "message": "Unauthorized"}\r\n')
        except Exception:
            pass
        try:
            ws.close()
        except Exception:
            pass
        return

    # Limit script execution to a known directory. The previous code accepted
    # any absolute path and ran it as root via `bash <path>`. See audit Tier 1 #3.
    BASE_SCRIPTS_DIR = '/usr/local/share/proxmenux/scripts'
    try:
        _SCRIPTS_DIR_REAL = os.path.realpath(BASE_SCRIPTS_DIR)
    except (OSError, ValueError):
        _SCRIPTS_DIR_REAL = BASE_SCRIPTS_DIR

    try:
        init_data = ws.receive(timeout=10)

        if not init_data:
            error_msg = '{"type": "error", "message": "No script data received"}\r\n'
            ws.send(error_msg)
            return

        script_data = json.loads(init_data)

        script_path = script_data.get('script_path')
        params = script_data.get('params', {})

        if not script_path or not isinstance(script_path, str):
            error_msg = '{"type": "error", "message": "No script_path provided"}\r\n'
            ws.send(error_msg)
            return

        # Confine script_path to BASE_SCRIPTS_DIR. realpath collapses `..`
        # and resolves symlinks; commonpath catches both `/some/other/dir`
        # and `/usr/local/share/proxmenux/scripts-evil` (which a startswith
        # check would miss).
        try:
            real_script = os.path.realpath(script_path)
            if os.path.commonpath([real_script, _SCRIPTS_DIR_REAL]) != _SCRIPTS_DIR_REAL:
                ws.send('{"type": "error", "message": "Script path is outside the allowed directory"}\r\n')
                return
        except (OSError, ValueError):
            ws.send('{"type": "error", "message": "Invalid script path"}\r\n')
            return

        if not os.path.exists(real_script):
            error_msg = '{"type": "error", "message": "Script not found"}\r\n'
            ws.send(error_msg)
            return
        # Use the resolved path for execution downstream so a symlink swap
        # between this check and Popen() cannot redirect us elsewhere.
        script_path = real_script

        relative = os.path.relpath(real_script, _SCRIPTS_DIR_REAL)
        try:
            params = _script_params(relative, params)
        except ValueError as e:
            ws.send(json.dumps({'type': 'error', 'message': str(e)}) + '\r\n')
            return
        if _script_need(relative, params) not in granted:
            ws.send('{"type": "error", "message": "Unauthorized"}\r\n')
            return

    except Exception as e:
        error_msg = f'{{"type": "error", "message": "Invalid init data: {str(e)}"}}\r\n'
        ws.send(error_msg)
        return
    
    from catalog_queue_history import checkpoints, queue_snapshot, startup_batch
    queue_owner = None
    entries = None
    if relative == "catalog/run_item.sh" and params.get("KIND") == "oci-queue":
        from catalog_collections import CollectionError

        if not owner:
            ws.send(json.dumps({"type": "error", "message": "Unauthorized"}))
            return
        queue_owner = owner
        try:
            entries = queue_snapshot(owner, params["ITEM"])
            # Another tab may remove and re-add the same app while the
            # terminal connects. Older browsers only send the names and modes.
            if "queue_ids" in script_data:
                ids = script_data["queue_ids"]
                if (not isinstance(ids, list) or not all(type(value) is int for value in ids)
                        or ids != [entry_id for _, _, entry_id in entries]):
                    raise CollectionError("queue_changed", 409)
            batch = startup_batch(owner, params["ITEM"])
        except Exception as exc:
            error = {"type": "error", "message": "Invalid installation queue"}
            if isinstance(exc, CollectionError) and exc.code == "queue_changed":
                error["code"] = exc.code
            ws.send(json.dumps(error))
            return

    web_log_fd, web_log_path = tempfile.mkstemp(suffix='.log', prefix='proxmenux_web_')
    
    # Create pseudo-terminal for script execution
    master_fd, slave_fd = pty.openpty()
    
    env = _script_env(params, web_log_path, granted)

    script_started_at = time.monotonic()
    if queue_owner:
        env["ITEM"] = batch
    detached = threading.Event()
    prompts = queue.SimpleQueue() if queue_owner and script_data.get("queue_prompts") is True else None
    with checkpoints(queue_owner, entries, env, detached, prompts) as descriptors:
        script_process = subprocess.Popen(
            ['/bin/bash', script_path],
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            start_new_session=True,
            env=env,
            pass_fds=descriptors,
        )

    # The child inherited the slave side of the PTY.  Keeping the parent's
    # duplicate open can prevent the reader from seeing EOF after the script
    # exits, which in turn hides the final script_complete message.
    try:
        os.close(slave_fd)
        slave_fd = None
    except OSError:
        pass
    
    # Set non-blocking mode for master_fd
    flags = fcntl.fcntl(master_fd, fcntl.F_GETFL)
    fcntl.fcntl(master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)
    
    # Set terminal size
    set_winsize(master_fd, 30, 120)
    
    def monitor_web_log():
        last_position = 0
        
        while script_process.poll() is None:
            try:
                if os.path.exists(web_log_path):
                    with open(web_log_path, 'r') as f:
                        f.seek(last_position)
                        new_lines = f.readlines()
                        last_position = f.tell()
                        
                        for line in new_lines:
                            line = line.strip()
                            if line.startswith('WEB_INTERACTION:'):
                                try:
                                    # Parse: WEB_INTERACTION:type:id:title_b64:message_b64[:options_json]
                                    parts = line[16:].split(':', 4)
                                    interaction_type = parts[0]
                                    interaction_id = parts[1]
                                    title_b64 = parts[2]
                                    message_b64 = parts[3]
                                    
                                    title = base64.b64decode(title_b64).decode('utf-8')
                                    message = base64.b64decode(message_b64).decode('utf-8')
                                    
                                    interaction_data = {
                                        'type': 'web_interaction',
                                        'interaction': {
                                            'type': interaction_type,
                                            'id': interaction_id,
                                            'title': title,
                                            'message': message
                                        }
                                    }
                                    
                                    # Parse options for menu
                                    if interaction_type == 'menu' and len(parts) > 4:
                                        options_json = parts[4]
                                        interaction_data['interaction']['options'] = json.loads(options_json)
                                    
                                    # Parse default for inputbox
                                    if interaction_type == 'inputbox' and len(parts) > 4:
                                        default_b64 = parts[4]
                                        interaction_data['interaction']['default'] = base64.b64decode(default_b64).decode('utf-8')
                                    
                                    # Send interaction to WebSocket
                                    ws.send(json.dumps(interaction_data))
                                    
                                except Exception as e:
                                    pass
                
                time.sleep(0.01)
            except Exception as e:
                break
    
    web_log_thread = threading.Thread(target=monitor_web_log, daemon=True)
    web_log_thread.start()
    
    # Thread to read script output and forward to WebSocket
    def read_script_output():
        while True:
            try:
                # Binary positions are local to this socket. PTY text cannot
                # impersonate a prompt, and the checkpoint thread never waits on the browser.
                while prompts is not None and not prompts.empty():
                    ws.send(bytes([prompts.get_nowait()]))
                r, _, _ = select.select([master_fd], [], [], 0.01)
                if master_fd in r:
                    try:
                        data = os.read(master_fd, 4096)
                        if not data:
                            break
                        
                        text = data.decode('utf-8', errors='ignore')
                        
                        # Send raw text to terminal
                        try:
                            ws.send(text)
                        except Exception as e:
                            break
                            
                    except OSError as e:
                        break
            except Exception as e:
                break
        
        script_process.wait()
        exit_code = script_process.returncode if script_process.returncode is not None else 0

        threading.Thread(
            target=_run_script_completion_hook,
            args=(
                script_path,
                params,
                exit_code,
                time.monotonic() - script_started_at,
            ),
            daemon=True,
            name=f'script-complete-{session_id}',
        ).start()
        
        try:
            ws.send(f'\r\n[Script exited with code {exit_code}]\r\n')
            # Send an explicit terminal result before the connection is
            # closed.  The browser previously saw the worker disappear as a
            # generic WebSocket failure even when the script exited with 0.
            ws.send(json.dumps({
                'type': 'script_complete',
                'exit_code': exit_code,
            }))
        except Exception as e:
            pass
    
    output_thread = threading.Thread(target=read_script_output, daemon=True)
    output_thread.start()
    
    try:
        while True:
            data = ws.receive(timeout=0.25)
            
            if data is None:
                if script_process.poll() is not None:
                    # The output worker owns the final PTY drain and emits
                    # both `[Script exited with code N]` and
                    # `script_complete`.  Wait briefly for it before cleanup.
                    output_thread.join(timeout=2.0)
                    break
                continue
            
            # Keystrokes arrive as raw text. A lone number or word such as
            # "4" or "true" is valid JSON too, so only an object is a
            # control message.
            try:
                msg = json.loads(data)
            except (json.JSONDecodeError, TypeError):
                msg = None
            if not isinstance(msg, dict):
                try:
                    os.write(master_fd, data.encode('utf-8'))
                except OSError:
                    break
            else:
                if msg.get('type') == 'interaction_response':
                    interaction_id = msg.get('id')
                    value = msg.get('value')

                    # interaction_id is interpolated into a /tmp/ filename; if
                    # the client supplies traversal characters they could write
                    # arbitrary files as root (e.g. poison /etc/proxmenux/auth.json).
                    # Reject anything that doesn't match the safe-id shape.
                    if not isinstance(interaction_id, str) or not _SAFE_ID_RE.match(interaction_id):
                        continue
                    if not isinstance(value, str):
                        continue

                    # Write response to the file the script is waiting for.
                    response_file = f"/tmp/proxmenux_response_{interaction_id}"

                    with open(response_file, 'w') as f:
                        f.write(value)

                    continue
                
                # Handle resize
                if msg.get('type') == 'resize':
                    cols = int(msg.get('cols', 120))
                    rows = int(msg.get('rows', 30))
                    set_winsize(master_fd, rows, cols)
                    continue
            
            if script_process.poll() is not None:
                # The output worker owns the final PTY drain and emits both
                # `[Script exited with code N]` and `script_complete`.  A
                # resize/ping arriving just after process exit used to make
                # this receive loop enter cleanup immediately, closing the
                # socket before those final frames were sent.  Wait briefly
                # for the worker so a normal script exit is delivered before
                # teardown.
                output_thread.join(timeout=2.0)
                break
                
    except Exception as e:
        pass
    finally:
        # The child can outlive its launcher to finish rollback. It must
        # never be authorized to start another app after disconnection.
        detached.set()
        try:
            script_process.terminate()
            script_process.wait(timeout=1)
        except:
            try:
                script_process.kill()
            except:
                pass
        
        try:
            os.close(master_fd)
        except:
            pass
        
        if slave_fd is not None:
            try:
                os.close(slave_fd)
            except:
                pass
        
        try:
            os.close(web_log_fd)
            os.unlink(web_log_path)
        except:
            pass

def gevent_websocket_handler():
    from gevent.pywsgi import WSGIHandler

    class WebSocketWSGIHandler(WSGIHandler):
        def get_environ(self):
            # The request target as the client sent it, as Werkzeug gives
            # it: the apps of the plugins receive their path unchanged.
            environ = super().get_environ()
            environ['RAW_URI'] = self.path
            return environ

        def handle_one_response(self):
            super().handle_one_response()
            if self.status is None and self.environ.get('HTTP_UPGRADE', '').lower() == 'websocket':
                # Flask-Sock already sent the close frame on the upgraded socket.
                # Stop the HTTP request loop and wake its reader without letting
                # gevent's HTTP cleanup read raw bytes from the TLS connection.
                transport = self.socket
                self.socket = None
                self.close_connection = True
                try:
                    transport.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # The peer already closed the connection.
                finally:
                    try:
                        self.rfile.close()
                    finally:
                        transport.close()

    return WebSocketWSGIHandler


def init_terminal_routes(app):
    """Initialize terminal routes with Flask app"""
    sock.init_app(app)
    app.register_blueprint(terminal_bp)
