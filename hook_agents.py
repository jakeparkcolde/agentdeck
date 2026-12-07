"""훅 방식 에이전트 현황: hooks/agent_hook.py 가 남긴 상태 파일을 모아 세션별 버튼으로 표시한다.

Herdr 없이도 VS Code·Cursor·iTerm·Ghostty·터미널 등 어디서 도는 Claude Code / Codex 세션을 볼 수 있다.
  - 이 맥: ~/.cache/d200/agents/*.json
  - 원격 맥(config hooks.hosts): SSH 로 같은 폴더를 읽는다
  - 프로세스가 끝난 세션(pid 없음)과 하루 넘게 갱신 없는 세션은 정리한다
눌렀을 때 이동: 그 세션이 도는 앱(iTerm·Terminal 은 해당 탭, VS Code·Cursor 는 프로젝트 창,
Herdr 는 그 에이전트, 그 외는 앱 활성화)
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys

import platform_compat
import remote_herdr
from config import CFG
from remote_herdr import StudioState, Workspace

AGENTS_DIR = "~/.cache/d200/agents"
# Windows: Herdr 안에서 도는데 훅 기록이 없는 에이전트도 덱에 올린다 (false 로 끌 수 있음).
HERDR_SESSIONS = platform_compat.IS_WINDOWS and CFG.get("herdr_sessions", True)
STALE_SEC = 24 * 3600

# 원격(또는 로컬)에서 실행: 살아 있는 세션만 JSON 목록으로 출력, 죽은 세션 파일은 삭제
# (원격에서도 돌아서 platform_compat 를 못 쓴다. Windows 에서 os.kill(pid, 0) 은 그 프로세스를 강제 종료하므로
#  Windows 는 OpenProcess 로 확인한다 — platform_compat.pid_alive 와 같은 방법)
SCAN = r'''
import glob, json, os, time
def alive(pid):
    if pid <= 1:
        return False  # 기록에 세션 프로세스가 없음
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True  # 권한이 없어 확인 못 함: 끝났다고 단정하지 않는다
    except Exception:
        return False
out = []
for p in glob.glob(os.path.expanduser("%s/*.json.*")):  # 훅이 덮어쓰다 남긴 임시 파일 (1분 지나면 버려진 것)
    try:
        if time.time() - os.path.getmtime(p) > 60:
            os.remove(p)
    except Exception:
        pass
for p in glob.glob(os.path.expanduser("%s/*.json")):
    try:
        with open(p) as f:  # 바로 닫는다: 열려 있는 동안엔 Windows 에서 훅이 덮어쓰지 못한다
            d = json.load(f)
        if not alive(int(d.get("pid") or 0)) or time.time() - d.get("updated", 0) > %d:
            os.remove(p)
            continue
        out.append(d)
    except Exception:
        pass
print(json.dumps(out))
''' % (AGENTS_DIR, AGENTS_DIR, STALE_SEC)

# 세션 정보 (term id → 기록) : 눌렀을 때 이동에 쓴다
_sessions: dict[str, dict] = {}
LOCAL_HOST = socket.gethostname().split(".")[0]


def _scan(host: str | None) -> list[dict]:
    cmd = platform_compat.python_cmd() + ["-"] if host is None else \
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host, "python3", "-"]
    try:
        r = subprocess.run(cmd, input=SCAN, capture_output=True, text=True, timeout=15)
        items = json.loads(r.stdout)
    except Exception:
        return []
    for d in items:
        d["_ssh"] = host
    return items


_herdr_pids: dict[str, tuple[float, int]] = {}  # Herdr 터미널 주소 → (확인한 시각, 에이전트 pid)
_projects: dict[str, str] = {}  # 폴더 → 프로젝트 이름 (git 을 매번 부르지 않게)
HERDR_PID_TTL = 60


def _herdr_pid(addr: str) -> int:
    import time

    at, pid = _herdr_pids.get(addr, (0.0, 0))
    if time.time() - at > HERDR_PID_TTL:
        pid = remote_herdr.foreground_pid(addr)
        _herdr_pids[addr] = (time.time(), pid)
    return pid


def _project_name(cwd: str, fallback: str) -> str:
    """훅과 같은 규칙의 프로젝트 이름. 훅 세션과 같은 칸에 묶이게 한다."""
    if cwd not in _projects:
        mod = _hook()
        try:
            _projects[cwd] = (mod._project(cwd) if mod else "") or fallback
        except Exception:
            _projects[cwd] = fallback
    return _projects[cwd]


def _other_app(d: dict) -> bool:
    app = (d.get("app") or "").lower()
    bundle = (d.get("bundle") or "").lower()
    program = (d.get("term_program") or "").lower()
    if program == "vscode":
        return True
    if app:
        return app not in ("herdr", "herdr-app")
    if bundle:
        return "herdr" not in bundle.split(".") and not bundle.endswith(".herdr-app")
    return program in ("vscode", "apple_terminal", "iterm.app", "ghostty", "wezterm")


def _herdr_sessions(items: list[dict]) -> list[dict]:
    """살아 있는 Herdr 세션을 훅 기록과 합치고, Herdr 상태와 주소를 권위값으로 쓴다.

    Codex 데스크톱은 여러 대화가 한 프로세스를 공유해 오래된 HC_TERMINAL_ID 를 물려줄 수 있다.
    실제 Herdr 스페이스·프로젝트 문맥이 맞는 터미널로 주소를 교정하고, 더는 어느 live 터미널에도
    대응하지 않는 완료 기록은 유령 프로젝트로 남기지 않는다.
    """
    if not HERDR_SESSIONS:
        return []
    local = [d for d in items if d.get("_ssh") is None and not _other_app(d)]
    herdr_hook_ids = {id(d) for d in local if d.get("herdr_terminal") or d.get("app") == "herdr"}
    terminals = [t for t in remote_herdr.local_terminals() if t.get("agent") in remote_herdr.AGENTS]

    def space_of(t: dict) -> str:
        return (t.get("where") or "").split(" / ")[0].strip()

    def same_context(d: dict, t: dict) -> bool:
        space = space_of(t)
        if space and d.get("project") == space:
            return True
        left, right = str(d.get("cwd") or ""), str(t.get("cwd") or "")
        return bool(left and right and os.path.normcase(os.path.abspath(left)) ==
                    os.path.normcase(os.path.abspath(right)))

    terminal_by_addr = {t["address"]: t for t in terminals}
    for d in local:
        addr = d.get("herdr_terminal")
        if not addr:
            continue
        current = terminal_by_addr.get(addr)
        if current and current.get("agent") == d.get("agent") and same_context(d, current):
            continue
        alternatives = [t for t in terminals if t["address"] != addr
                        and t.get("agent") == d.get("agent") and same_context(d, t)]
        if alternatives:
            d["herdr_terminal"] = ""

    matched: set[int] = set()
    out, live = [], set()
    for t in terminals:
        addr, agent = t["address"], t.get("agent")
        live.add(addr)
        available = [d for d in local if id(d) not in matched and d.get("agent") == agent]
        exact = [d for d in available if d.get("herdr_terminal") == addr]
        candidates = [d for d in exact if same_context(d, t)]
        pid = 0
        if not candidates:
            unbound = [d for d in available if not d.get("herdr_terminal")]
            if any(d.get("pid") for d in unbound):
                pid = _herdr_pid(addr)
            by_pid = [d for d in unbound if pid and int(d.get("pid") or 0) == pid]
            if len(by_pid) == 1:
                candidates = by_pid
            else:
                # Context alone is evidence only for a hook already identified as Herdr.
                context = [d for d in (by_pid or unbound) if (by_pid or id(d) in herdr_hook_ids)
                           and (not pid or not d.get("pid") or int(d["pid"]) == pid)
                           and same_context(d, t)]
                by_space = [d for d in context if d.get("project") == space_of(t)]
                unique = by_space or context
                if len(unique) == 1:
                    candidates = unique
            if not candidates:
                candidates = exact
        if candidates:
            best = max(candidates, key=lambda d: (d.get("project") == space_of(t), same_context(d, t),
                                                  bool(d.get("top", True)), float(d.get("updated") or 0)))
            best["herdr_terminal"] = addr
            best["top"] = bool(best.get("top", True)) and not (t.get("name") or t.get("parent"))
            best["status"] = t.get("status") or best.get("status") or "idle"
            matched.add(id(best))
            continue
        cwd = t.get("cwd") or ""
        space = space_of(t)
        out.append({
            "id": f"herdr-{addr}", "agent": agent, "session": addr, "status": t.get("status") or "idle",
            "cwd": cwd, "project": space or _project_name(cwd, os.path.basename(cwd.rstrip("\\/")) or "?"),
            "host": LOCAL_HOST, "pid": pid, "platform": sys.platform, "app": "herdr", "app_pid": 0,
            "herdr_terminal": addr, "top": not t.get("name") and not t.get("parent"),
            "started": 0, "_ssh": None, "_herdr_only": True,
        })

    # An empty result can also mean a transient hc failure.  Prune ghosts only when a usable live snapshot exists.
    stale_ids = {id(d) for d in local if terminals and id(d) in herdr_hook_ids and id(d) not in matched
                 and d.get("status") in (None, "idle", "done")}
    if stale_ids:
        items[:] = [d for d in items if id(d) not in stale_ids]
    for addr in [a for a in _herdr_pids if a not in live]:
        _herdr_pids.pop(addr, None)
    return out


def state(hosts: list[str | None]) -> StudioState:
    items = [d for h in hosts for d in _scan(h)]
    if None in hosts:
        items += _herdr_sessions(items)
    groups: dict[str, Workspace] = {}
    _sessions.clear()
    for d in sorted(items, key=lambda x: x.get("started", 0)):
        local = d.get("_ssh") is None
        name = d.get("project") or "?"
        if not local:
            name = f"{name} · {d.get('host', d['_ssh'])}"
        term = f"{d.get('_ssh') or 'local'}:{d['id']}"
        label = {"claude-code": "Claude", "codex": "Codex", "gemini": "Gemini", "antigravity": "AGY"}.get(d.get("agent"))
        if label is None:
            continue
        session = d.get("session") or d["id"]
        ws = Workspace(term, display_name=name, session_label=f"{label} · {session[:6]}")
        groups[term] = ws
        _sessions[term] = d
        ws.add(term, d.get("agent"), d.get("status"), bool(d.get("top", True)))
    # 알림·작업 중인 세션을 앞쪽에 (같은 상태면 안정적인 세션 키 순)
    ordered = sorted(groups.values(), key=lambda w: (-w.attention, -w.done, -w.working, w.name))
    return StudioState(True, ordered, "hooks")


# ---------- 눌렀을 때 이동 ----------
def _osa(script: str) -> None:
    subprocess.run(["osascript", "-e", script], capture_output=True, timeout=10)


def focus_session(term: str) -> bool:
    d = _sessions.get(term)
    if not d:
        return False
    if d.get("_ssh") is not None:
        return False  # 다른 맥에서 도는 세션: 이 맥에서 창을 띄울 수 없음
    addr = d.get("herdr_terminal") or ""
    if addr and "/" not in addr and not _other_app(d):
        return remote_herdr.focus_terminal(addr)
    if d.get("platform") == "win32":
        return _focus_windows(d)
    bundle, tty, cwd = d.get("bundle", ""), d.get("tty", ""), d.get("cwd", "")
    dev = f"/dev/{tty}" if tty and tty not in ("??", "-") else ""
    if bundle == "com.googlecode.iterm2" and dev:
        _osa(f'''tell application "iTerm2"
  activate
  repeat with w in windows
    repeat with t in tabs of w
      repeat with s in sessions of t
        if tty of s is "{dev}" then
          select t
          select s
          set index of w to 1
          return
        end if
      end repeat
    end repeat
  end repeat
end tell''')
        return True
    if bundle == "com.apple.Terminal" and dev:
        _osa(f'''tell application "Terminal"
  activate
  repeat with w in windows
    repeat with t in tabs of w
      if tty of t is "{dev}" then
        set selected of t to true
        set index of w to 1
        return
      end if
    end repeat
  end repeat
end tell''')
        return True
    if bundle and cwd and ("VSCode" in bundle or "vscodium" in bundle.lower() or "cursor" in bundle.lower()
                           or bundle.startswith("com.todesktop.")):
        subprocess.run(["open", "-b", bundle, cwd], timeout=10)  # 그 프로젝트 창으로
        return True
    if bundle:
        subprocess.run(["open", "-b", bundle], timeout=10)  # 앱만 앞으로 (Ghostty, Herdr 등)
        return True
    return False


_hook_mod = None


def _hook():
    """hooks/agent_hook.py 를 훅과 같은 규칙을 재사용할 수 있는 모듈로 읽는다."""
    global _hook_mod
    try:
        if _hook_mod is None:
            import importlib.util

            path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hooks", "agent_hook.py")
            spec = importlib.util.spec_from_file_location("_agentdeck_hook", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _hook_mod = mod
    except Exception:
        return None
    return _hook_mod


def _window_app(pid: int) -> tuple[int, str]:
    """Windows: 에이전트 pid 에서 위로 올라가 창을 가진 앱 (앱 pid, 종류)."""
    mod = _hook()
    if not mod:
        return 0, ""
    try:
        _, _, app_pid, app = mod._win_lineage(start=pid)
        return app_pid, app
    except Exception:
        return 0, ""


def _focus_windows(d: dict) -> bool:
    """Windows: VS Code · Cursor 는 그 프로젝트 창을 열고, 그 밖(Windows Terminal 등)은 세션이 도는 앱 창을 앞으로."""
    app, cwd, app_pid = d.get("app", ""), d.get("cwd", ""), int(d.get("app_pid") or 0)
    if not app and not app_pid and d.get("pid"):
        # 기록에 앱이 없다 (예전 훅이 쓴 기록, 또는 그때 창이 없었음): 지금 다시 찾는다
        app_pid, app = _window_app(int(d["pid"]))
    if app in ("code", "cursor") and cwd and platform_compat.run_cli(app, cwd):
        return True
    return platform_compat.activate_pid(app_pid)


def focus(ws: Workspace, step: int = 0) -> bool:
    """처음: 결정 필요 > 완료 > 작업 중 세션으로 / 반복 누름: 그 프로젝트의 세션을 차례로."""
    order = ws.attention_terms + ws.done_terms + ws.working_terms
    order += [m.term for m in ws.members if m.term not in order]
    return focus_session(order[step % len(order)]) if order else False


if __name__ == "__main__":
    s = state([None])
    for w in s.workspaces:
        print(w.name, "working", w.working, "attention", w.attention, "done", w.done, w.agents)
