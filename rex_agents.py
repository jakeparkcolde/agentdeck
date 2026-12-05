"""Rex terminal sessions reported through the OSC 7501 Program Status Protocol.

Rex keeps OSC 7501 records in its server.  Read those records through the Rex
CLI so AgentDeck can show agents without a product-specific status hook, and
keep enough Rex ids to jump back to the exact session, window and block.
"""

from __future__ import annotations

import copy
import json
import os
import posixpath
import shutil
import socket
import subprocess
import sys
import threading
import time

from agent_status import canonical_agent
import osc7501
import platform_compat


def _rex_executable() -> str:
    def usable(path: str) -> bool:
        return os.path.isfile(path) and (sys.platform == "win32" or os.access(path, os.X_OK))

    # Rex terminals set REX_BIN_DIR to the server-matching CLI directory.  It
    # must win over PATH, which can contain a different Rex release.
    bin_dir = os.environ.get("REX_BIN_DIR", "")
    if bin_dir:
        join = os.path.join if sys.platform == "win32" else posixpath.join
        for name in (("rex.com", "rex.exe") if sys.platform == "win32" else ("rex",)):
            candidate = join(bin_dir, name)
            if usable(candidate):
                return candidate
    found = shutil.which("rex")
    if found:
        return found
    # Scheduled tasks can inherit an older PATH than the interactive shell.
    if sys.platform == "win32":
        root = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Superlogical", "Rex")
        for name in ("rex.com", "rex.exe"):
            candidate = os.path.join(root, name)
            if usable(candidate):
                return candidate
    elif sys.platform == "darwin":
        # LaunchAgents and apps do not inherit the PATH that Rex injects into
        # its own terminals.  The CLI is shipped inside the standard app
        # bundle; Homebrew's rex-app cask links this same executable.
        relative = "Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex"
        candidates = [posixpath.join(apps, relative)
                      for apps in ("/Applications", os.path.expanduser("~/Applications"))]
        candidates += [
            os.path.expanduser("~/Library/Application Support/com.superlogical.rex/RexServer/Versions/Current/"
                               "Rex Server.app/Contents/MacOS/rex"),
            "/opt/homebrew/bin/rex",
            "/usr/local/bin/rex",
        ]
        for candidate in candidates:
            if usable(candidate):
                return candidate
    return ""


REX = _rex_executable()
CACHE_TTL = 15.0  # transient CLI/API failures must not make every tile disappear
_cache_at = 0.0
_cache: list[dict] = []
_scan_lock = threading.Lock()

# One Rex process per session, rather than one CLI process per block.  A block
# method is optional: older Rex versions simply return nil and that block is
# skipped.  Only terminal blocks can carry OSC 7501 records.
SCAN_LUA = r'''
local view, err = rex.session.view{}
if err ~= nil then error(err, 0) end
local out = {}
for _, window in ipairs(view.windows or {}) do
  for _, layer in ipairs(window.layers or {}) do
    for _, block in ipairs(layer.blocks or {}) do
      if block.creator_name == "com.superlogical.terminal" then
        local status = rex.block.call("com.superlogical.terminal", "program_status", {block_id=block.block_id})
        if status ~= nil then
          local process = rex.block.call("com.superlogical.terminal", "process", {block_id=block.block_id})
          table.insert(out, {
            block_id=block.block_id,
            block_label=block.label,
            owner=block.owner,
            window_id=window.window_id,
            window_label=window.label,
            active=view.active_window_id == window.window_id,
            focused=window.focused_block_id == block.block_id,
            status=status,
            process=process,
          })
        end
      end
    end
  end
end
return {session_id=view.session_id, session_label=view.label, blocks=out}
'''


def _creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def _run(args: list[str], input_text: str | None = None, timeout: float = 8) -> subprocess.CompletedProcess | None:
    if not REX:
        return None
    try:
        env = {**os.environ, "REX_AUTOSTART": "0"}  # polling must not start a stopped Rex server
        return subprocess.run([REX, "--autostart=false", *args], input=input_text, capture_output=True,
                              text=True, encoding="utf-8", timeout=timeout, env=env,
                              creationflags=_creationflags())
    except (OSError, subprocess.SubprocessError):
        return None


def _json(args: list[str], input_text: str | None = None, timeout: float = 8) -> dict | None:
    r = _run(args, input_text, timeout)
    if not r or r.returncode:
        return None
    try:
        value = json.loads(r.stdout)
        return value if isinstance(value, dict) else None
    except (TypeError, json.JSONDecodeError):
        return None


def _app_clients() -> list[dict] | None:
    data = _json(["client", "ls", "--json"])
    if data is None:
        return None
    # A shared server can also have an iPad or another Mac attached.  Only a
    # local OS peer has a server-observed process id that AgentDeck can raise;
    # never send navigation/ack decisions to a remote app client by accident.
    def local_app(c: object) -> bool:
        if not isinstance(c, dict) or (c.get("info") or {}).get("kind") != "app" \
                or c.get("connection_state") != "connected":
            return False
        try:
            return int((c.get("principal") or {}).get("pid") or 0) > 0
        except (TypeError, ValueError):
            return False

    return [c for c in data.get("clients") or [] if local_app(c)]


def _client_for(session_id: str, owner: str, clients: list[dict]) -> dict:
    exact = next((c for c in clients if c.get("client_id") == owner), None)
    if exact:
        return exact
    return next((c for c in clients if session_id in (c.get("session_ids") or [])), {})


def _scan_now() -> tuple[bool, list[dict]]:
    """Return (complete snapshot, items). False means keep a recent cache."""
    data = _json(["ls", "--json"])
    if data is None:
        return False, []
    clients = _app_clients()
    if clients is None:
        return False, []
    out: list[dict] = []
    for session in data.get("sessions") or []:
        if not isinstance(session, dict):
            continue
        session_id = str(session.get("session_id") or "")
        if not session_id:
            continue
        snap = _json(["do", "-", "-s", session_id, "--json"], SCAN_LUA, timeout=8)
        if snap is None:
            return False, []  # a partial snapshot would flicker and break acknowledgement state
        session_label = str(snap.get("session_label") or session.get("label") or "Rex")
        for block in snap.get("blocks") or []:
            if not isinstance(block, dict):
                continue
            process = block.get("process") or {}
            foreground = process.get("foreground") or {}
            child = process.get("child") or {}
            cwd = str(foreground.get("cwd") or child.get("cwd") or "")
            client = _client_for(session_id, str(block.get("owner") or ""), clients)
            principal = client.get("principal") or {}
            block_id = str(block.get("block_id") or "")
            if not block_id:
                continue
            programs = osc7501.aggregate((block.get("status") or {}).get("records") or [])
            for program in programs:
                agent = canonical_agent(program.app)
                if not agent:
                    continue  # AgentDeck is an agent view, not a generic build/process monitor
                pid = program.owner_pid or int(foreground.get("pid") or 0)
                out.append({
                    "id": f"rex-{block_id.split(':', 1)[-1]}-{agent}",
                    "agent": agent,
                    "session": block_id,
                    "status": program.state,
                    "status_updated": program.updated_at,
                    "status_title": program.title,
                    "status_message": program.message,
                    "alert_token": f"{block_id}:{program.alert_token}",
                    "cwd": cwd,
                    "project": session_label,
                    "host": socket.gethostname().split(".")[0],
                    "pid": pid,
                    "platform": sys.platform,
                    "term_program": "rex",
                    "app": "rex",
                    "bundle": "com.superlogical.rex" if sys.platform == "darwin" else "",
                    "app_pid": int(principal.get("pid") or 0),
                    "rex_session": session_id,
                    "rex_window": str(block.get("window_id") or ""),
                    "rex_block": block_id,
                    "provider_location": f"rex:{block_id}",
                    "rex_client": str(client.get("client_id") or ""),
                    "rex_client_sessions": len(client.get("session_ids") or []),
                    "rex_active": bool(block.get("active")),
                    "rex_focused": bool(block.get("focused")),
                    "top": True,
                    "started": 0,
                    "updated": program.updated_ts,
                    "_ssh": None,
                    "_rex_only": True,
                })
    return True, out


def scan() -> list[dict]:
    """Return a complete Rex OSC snapshot, smoothing brief API failures."""
    global REX, _cache_at, _cache
    if not REX:  # Rex may have been installed after the dashboard started.
        REX = _rex_executable()
    if not REX:
        return []
    if not _scan_lock.acquire(blocking=False):
        return copy.deepcopy(_cache) if time.monotonic() - _cache_at <= CACHE_TTL else []
    try:
        complete, items = _scan_now()
        now = time.monotonic()
        if complete:
            _cache_at, _cache = now, copy.deepcopy(items)
            return items
        return copy.deepcopy(_cache) if now - _cache_at <= CACHE_TTL else []
    finally:
        _scan_lock.release()


def focus(record: dict) -> bool:
    """Show the record's exact Rex session/window/block in its connected app."""
    session = str(record.get("rex_session") or "")
    window = str(record.get("rex_window") or "")
    block = str(record.get("rex_block") or "")
    client = str(record.get("rex_client") or "")
    if not block:
        return False

    prefix = ["-C", client] if client else []
    focus_args = [*prefix, "focus", block]
    if session:
        focus_args += ["-s", session]
    focused = bool((r := _run(focus_args)) and r.returncode == 0)

    selected = False
    if client and session:
        args = {"session_id": session}
        if window:
            args["window_id"] = window
        r = _run(["-C", client, "do", "session.select", "--args", json.dumps(args, separators=(",", ":"))])
        selected = bool(r and r.returncode == 0)

    pid = int(record.get("app_pid") or 0)
    if platform_compat.IS_WINDOWS and pid:
        platform_compat.activate_pid(pid)
    elif platform_compat.IS_MAC:
        try:
            # Bundle id is stable if the localized/display name ever changes.
            subprocess.run(["open", "-b", "com.superlogical.rex"], capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
    # Raising a window alone is not a successful exact navigation.
    return focused or selected


def seen(record: dict) -> bool:
    """Whether an unambiguous foreground Rex app is visibly showing this block."""
    if not record.get("rex_active") or not record.get("rex_focused"):
        return False
    # A client attached to several sessions does not expose its selected session
    # through the server API.  Avoid acknowledging the wrong session.
    if int(record.get("rex_client_sessions") or 0) != 1:
        return False
    if platform_compat.IS_WINDOWS:
        pid = int(record.get("app_pid") or 0)
        return bool(pid and platform_compat.foreground_pid() == pid)
    if platform_compat.IS_MAC:
        return platform_compat.foreground_bundle() == "com.superlogical.rex"
    return False
