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


class FocusTest(unittest.TestCase):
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

    def test_raise_herdr(self):
        if pc.IS_WINDOWS:
            with mock.patch.object(pc, "open_app", return_value=True) as op:
                self.assertTrue(pc.raise_herdr())
            op.assert_called_once_with(pc.herdr_app(), "herdr-app.exe")  # 켜져 있으면 그 창, 없으면 실행
        else:
            with mock.patch.object(pc.subprocess, "run") as run:
                self.assertTrue(pc.raise_herdr())
            run.assert_called_once_with(["open", "-a", "Herdr"], timeout=10)  # macOS 는 원래와 같다


if __name__ == "__main__":
    unittest.main()
