"""Herdr 안에서 도는 세션: 훅이 Herdr 터미널 주소를 기록하고, 칸을 누르면 Herdr 창의 그 에이전트로 간다."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import platform_compat as pc


def run_hook(home: Path, env_extra: dict, session: str) -> dict:
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), **env_extra}
    if not env_extra.get("HC_TERMINAL_ID"):
        env.pop("HC_TERMINAL_ID", None)  # 이 테스트를 Herdr 안에서 돌려도 섞이지 않게
    payload = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": session, "cwd": str(ROOT)})
    subprocess.run(pc.python_cmd() + [str(ROOT / "hooks" / "agent_hook.py"), "claude"], input=payload,
                   text=True, env=env, timeout=30)
    return json.loads((home / ".cache" / "d200" / "agents" / f"claude-code-{session}.json").read_text())


class HookRecordTest(unittest.TestCase):
    def test_records_herdr_terminal(self):
        home = Path(tempfile.mkdtemp())
        rec = run_hook(home, {"HC_TERMINAL_ID": "t7"}, "h1")
        self.assertEqual(rec["herdr_terminal"], "t7")
        if pc.IS_WINDOWS:
            self.assertEqual(rec["app"], "herdr")

    def test_no_herdr_outside(self):
        home = Path(tempfile.mkdtemp())
        rec = run_hook(home, {}, "h2")
        self.assertEqual(rec["herdr_terminal"], "")
        if pc.IS_WINDOWS:
            self.assertNotEqual(rec["app"], "herdr")

    def test_records_rex_block(self):
        home = Path(tempfile.mkdtemp())
        rec = run_hook(home, {"TERM_PROGRAM": "rex", "REX_BLOCK": "block:b1", "REX_SERVER": "local"}, "r1")
        self.assertEqual((rec["rex_block"], rec["rex_server"]), ("block:b1", "local"))
        self.assertEqual((rec["status_provider"], rec["provider_location"]), ("rex", "rex:block:b1"))
        if pc.IS_WINDOWS:
            self.assertEqual(rec["app"], "rex")
        if pc.IS_MAC:
            self.assertEqual(rec["bundle"], "com.superlogical.rex")


class FocusTest(unittest.TestCase):
    def test_newest_completed_agent_is_focused_before_working_agent(self):
        import hook_agents
        from remote_herdr import Workspace

        ws = Workspace("mixed")
        ws.add("older-done", "codex", "done")
        ws.add("newer-done", "codex", "done")
        ws.add("working", "claude-code", "working")
        sessions = {"older-done": {"updated": 10}, "newer-done": {"updated": 20},
                    "working": {"updated": 30}}
        with mock.patch.dict(hook_agents._sessions, sessions, clear=True), \
                mock.patch.object(hook_agents, "focus_session", return_value=True) as focus:
            self.assertTrue(hook_agents.focus(ws))
        focus.assert_called_once_with("newer-done")
        self.assertEqual(ws.focus_target, "older-done")  # Herdr 직접 모드는 원래 창 순서, 훅 모드는 updated 우선

    def test_press_focuses_agent_in_herdr(self):
        """Herdr 세션: agent.focus 로 그 에이전트를 보여 주고 Herdr 창을 앞으로. 다른 이동 방법은 쓰지 않는다."""
        import hook_agents
        import remote_herdr

        d = {"platform": sys.platform, "agent": "claude-code", "pid": 11, "herdr_terminal": "t7",
             "app": "herdr", "app_pid": 0, "_ssh": None}
        with mock.patch.dict(hook_agents._sessions, {"local:a": d}, clear=True), \
                mock.patch.object(remote_herdr, "_do", return_value=True) as do, \
                mock.patch.object(pc, "raise_herdr", return_value=True) as raise_, \
                mock.patch.object(hook_agents, "_focus_windows") as win, \
                mock.patch.object(hook_agents, "_osa") as osa:
            self.assertTrue(hook_agents.focus_session("local:a"))
        do.assert_called_once_with("agent.focus", "--terminal", "t7")
        raise_.assert_called_once()
        win.assert_not_called()
        osa.assert_not_called()

    def test_remote_session_untouched(self):
        """다른 컴퓨터의 Herdr 세션은 이 컴퓨터의 Herdr 창으로 보내지 않는다 (원래대로)."""
        import hook_agents
        import remote_herdr

        d = {"platform": "darwin", "agent": "claude-code", "herdr_terminal": "t7", "_ssh": "studio"}
        with mock.patch.dict(hook_agents._sessions, {"studio:a": d}, clear=True), \
                mock.patch.object(remote_herdr, "_do") as do:
            self.assertFalse(hook_agents.focus_session("studio:a"))
        do.assert_not_called()


class SeenTest(unittest.TestCase):
    """Herdr 창에서 본 세션은 덱에서도 확인한 것으로 친다 (깜빡임 끄기)."""

    def test_seen_in_herdr_uses_seen_label(self):
        import remote_herdr

        cases = [
            ({"state": "live", "turn": 2, "labels": {"herdr.seen": "2"}}, True),   # 마지막 완료를 봄
            ({"state": "live", "turn": 3, "labels": {"herdr.seen": "2"}}, False),  # 새 완료는 아직 안 봄
            ({"state": "live", "turn": 1, "labels": {}}, False),                    # 한 번도 안 봄
            ({"state": "finished", "turn": 1, "labels": {"herdr.seen": "1"}}, False),
            (None, False),                                                          # hc 없음 · 오류
        ]
        for got, want in cases:
            with mock.patch.object(remote_herdr, "_json", return_value=got):
                self.assertEqual(remote_herdr.seen_in_herdr("t2"), want, got)

    def test_focused_terminal_only_when_herdr_in_front(self):
        import remote_herdr

        with mock.patch.object(pc, "foreground_exe", return_value="windowsterminal.exe"), \
                mock.patch.object(remote_herdr, "_json") as js:
            self.assertEqual(remote_herdr.focused_terminal(), "")
        js.assert_not_called()  # Herdr 가 맨 앞이 아니면 묻지도 않는다
        with mock.patch.object(pc, "foreground_exe", return_value="herdr-app.exe"), \
                mock.patch.object(remote_herdr, "_json", return_value={"agent": "t3", "space": "sp1"}):
            self.assertEqual(remote_herdr.focused_terminal(), "t3")

    def test_seen_terms_herdr(self):
        import hook_agents
        import remote_herdr

        sessions = {
            "local:done": {"platform": "win32", "status": "done", "herdr_terminal": "t2", "_ssh": None, "title": "같은 제목"},
            "local:ask": {"platform": "win32", "status": "blocked", "herdr_terminal": "t3", "_ssh": None},
            "local:wt": {"platform": "win32", "status": "done", "title": "같은 제목", "_ssh": None},
            "local:editor": {"platform": "win32", "status": "done", "title": "같은 제목",
                             "app": "cursor", "herdr_terminal": "t2", "_ssh": None},
            "local:relay": {"platform": "win32", "status": "done", "herdr_terminal": "windows/t2", "_ssh": None},
            "studio:x": {"platform": "win32", "status": "done", "herdr_terminal": "t2", "_ssh": "studio"},
        }
        seen = {"t2": True, "t3": False}
        with mock.patch.dict(hook_agents._sessions, sessions, clear=True), \
                mock.patch.dict(hook_agents._tab_ids, {}, clear=True), \
                mock.patch.object(pc, "IS_WINDOWS", True), \
                mock.patch.object(pc, "foreground_terminal_tab_info", return_value=("42.1", "같은 제목")), \
                mock.patch.object(remote_herdr, "seen_in_herdr", side_effect=lambda t: seen[t]), \
                mock.patch.object(remote_herdr, "focused_terminal", return_value=""):
            # 본 완료(t2) + 맨 앞 Windows Terminal 탭(wt). 결정 필요(t3)는 지금 보고 있지 않으니 아님.
            # Herdr 세션은 이름이 같은 Windows Terminal 탭으로 잘못 확인되지 않는다
            self.assertEqual(sorted(hook_agents.seen_terms()), ["local:done", "local:wt"])
            with mock.patch.object(remote_herdr, "focused_terminal", return_value="t3"):
                self.assertIn("local:ask", hook_agents.seen_terms())  # 지금 Herdr 창에서 보고 있음


class HerdrSessionsTest(unittest.TestCase):
    """훅 기록이 없는 Herdr 에이전트도 덱에 올린다."""

    TERMS = [
        {"address": "t2", "agent": "claude-code", "cwd": "C:\\work\\alpha", "status": "working", "where": "alpha / 1"},
        {"address": "t3", "agent": "C:\\pwsh.exe", "cwd": "C:\\work\\beta", "where": "beta / 1"},  # 셸만
        {"address": "t4", "agent": "codex", "cwd": "C:\\work\\beta", "status": "blocked", "where": "beta / 2"},
        {"address": "t5", "agent": "claude-code", "cwd": "C:\\work\\gamma", "status": "done", "where": "gamma / 1"},
        {"address": "t6", "agent": "claude-code", "cwd": "C:\\work\\gamma", "status": "working", "where": "gamma / 2",
         "parent": "t5", "name": "worker"},
    ]

    def run_state(self, hook_items, pids=None, enabled=True):
        import hook_agents
        import remote_herdr

        pids = pids or {}
        with mock.patch.object(hook_agents, "HERDR_SESSIONS", enabled), \
                mock.patch.object(hook_agents, "_scan", return_value=[dict(d, _ssh=None) for d in hook_items]), \
                mock.patch.object(hook_agents, "_project_name", side_effect=lambda cwd, fb: fb), \
                mock.patch.object(hook_agents.osc_providers, "scan", return_value=[]), \
                mock.patch.dict(hook_agents._herdr_pids, {}, clear=True), \
                mock.patch.object(remote_herdr, "local_terminals", return_value=[dict(t) for t in self.TERMS]) as ls, \
                mock.patch.object(remote_herdr, "foreground_pid", side_effect=lambda a: pids.get(a, 0)):
            s = hook_agents.state([None])
            return s, dict(hook_agents._sessions), ls

    def test_adds_agents_without_hook_record(self):
        s, sessions, _ = self.run_state([])
        self.assertEqual(sorted(sessions), ["local:herdr-t2", "local:herdr-t4", "local:herdr-t5", "local:herdr-t6"])
        by = {w.name: w for w in s.workspaces}
        self.assertEqual((by["alpha"].working, by["beta"].attention, by["gamma"].done), (1, 1, 1))
        self.assertEqual(by["gamma"].done_terms, ["local:herdr-t5"])  # 하위 작업자(t6)는 알림 없이 작업 중으로만
        self.assertEqual(by["gamma"].working, 1)
        self.assertEqual(sessions["local:herdr-t4"]["herdr_terminal"], "t4")  # 누르면 Herdr 의 그 에이전트로

    def test_hook_record_merges_with_authoritative_herdr_status(self):
        """훅 기록은 한 번만 표시하고 turn 시작까지 아는 Herdr 상태를 사용한다."""
        hook = [
            {"id": "claude-code-a", "agent": "claude-code", "status": "done", "project": "alpha", "pid": 100,
             "herdr_terminal": "t2", "platform": "win32"},
            {"id": "codex-b", "agent": "codex", "status": "working", "project": "beta", "pid": 400,
             "herdr_terminal": "", "platform": "win32"},
        ]
        s, sessions, _ = self.run_state(hook, pids={"t4": 400, "t5": 500})
        self.assertEqual(sorted(sessions), ["local:claude-code-a", "local:codex-b", "local:herdr-t5", "local:herdr-t6"])
        self.assertEqual(sessions["local:codex-b"]["herdr_terminal"], "t4")  # 주소를 채워서 누르면 Herdr 로
        by = {w.name: w for w in s.workspaces}
        self.assertEqual((by["alpha"].done, by["alpha"].working), (0, 1))
        self.assertEqual(by["beta"].attention, 1)

    def test_stale_shared_codex_terminal_id_is_rebound_by_project_context(self):
        terms = [
            {"address": "t11", "agent": "codex", "cwd": "C:\\work\\other",
             "status": "idle", "where": "other / 1"},
            {"address": "t18", "agent": "codex", "cwd": "C:\\work\\target",
             "status": "working", "where": "target / 1"},
        ]
        hook = [{"id": "codex-main", "agent": "codex", "status": "done", "project": "target",
                 "cwd": "C:\\work\\target", "pid": 999, "herdr_terminal": "t11",
                 "platform": "win32", "top": True}]
        with mock.patch.object(self, "TERMS", terms):
            state, sessions, _ = self.run_state(hook)
        self.assertEqual(sessions["local:codex-main"]["herdr_terminal"], "t18")
        self.assertEqual(sessions["local:codex-main"]["status"], "working")
        self.assertEqual(next(w for w in state.workspaces if w.name == "target").working, 1)

    def test_herdr_space_beats_process_cwd_and_completed_ghost_is_removed(self):
        terms = [{"address": "t1c", "agent": "codex", "cwd": "C:\\work\\VulnLedger",
                  "status": "working", "where": "brushknight-agentdeck / 1"}]
        hooks = [
            {"id": "brush", "agent": "codex", "status": "done", "project": "brushknight-agentdeck",
             "cwd": "C:\\work\\brushknight-agentdeck", "pid": 900, "herdr_terminal": "stale",
             "app": "herdr", "platform": "win32", "top": True},
            {"id": "vuln", "agent": "codex", "status": "done", "project": "VulnLedger",
             "cwd": "C:\\work\\VulnLedger", "pid": 900, "herdr_terminal": "stale",
             "app": "herdr", "platform": "win32", "top": True},
        ]
        with mock.patch.object(self, "TERMS", terms):
            state, sessions, _ = self.run_state(hooks)
        self.assertEqual(sessions["local:brush"]["herdr_terminal"], "t1c")
        self.assertEqual(sessions["local:brush"]["status"], "working")
        self.assertNotIn("local:vuln", sessions)
        self.assertNotIn("VulnLedger", {w.name for w in state.workspaces})

    def test_off_and_remote_only(self):
        _, sessions, ls = self.run_state([], enabled=False)
        self.assertEqual(sessions, {})
        ls.assert_not_called()
        import hook_agents
        import remote_herdr

        with mock.patch.object(hook_agents, "HERDR_SESSIONS", True), \
                mock.patch.object(hook_agents, "_scan", return_value=[]), \
                mock.patch.object(remote_herdr, "local_terminals") as ls2:
            hook_agents.state(["studio"])  # 이 컴퓨터를 보지 않는 설정이면 Herdr 도 읽지 않는다
        ls2.assert_not_called()

    def test_local_terminals_without_herdr_core(self):
        import remote_herdr

        with mock.patch.object(remote_herdr, "HC", str(Path(tempfile.mkdtemp()) / "hc.exe")), \
                mock.patch.object(remote_herdr, "_json") as js:
            self.assertEqual(remote_herdr.local_terminals(), [])
        js.assert_not_called()


class HerdrAppTest(unittest.TestCase):
    def test_herdr_app_default_location(self):
        tmp = Path(tempfile.mkdtemp())
        if pc.IS_WINDOWS:
            exe = tmp / "Programs" / "herdr-app" / "herdr-app.exe"
            env = {"LOCALAPPDATA": str(tmp)}
        else:
            exe = tmp / ".local" / "bin" / "herdr-app"
            env = {"HOME": str(tmp)}
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"")
        with mock.patch.dict(os.environ, env):
            self.assertEqual(Path(pc.herdr_app()), exe)

    def test_unavailable_windows_app_is_not_launched(self):
        with mock.patch.object(pc, "IS_WINDOWS", True), \
                mock.patch.object(pc, "find_app_window", return_value=0), \
                mock.patch.object(pc, "herdr_app", return_value=""), \
                mock.patch.object(pc, "open_target") as launch:
            self.assertFalse(pc.raise_herdr())
        launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
