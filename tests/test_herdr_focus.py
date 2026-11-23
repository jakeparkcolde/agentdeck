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
