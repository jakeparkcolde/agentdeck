"""Herdr 훅 세션 기록, live 상태 병합, 오래된 주소 교정, 정확한 창 이동."""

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
        env.pop("HC_TERMINAL_ID", None)
    payload = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": session, "cwd": str(ROOT)})
    subprocess.run(pc.python_cmd() + [str(ROOT / "hooks" / "agent_hook.py"), "claude"], input=payload,
                   text=True, env=env, timeout=30, check=True)
    path = home / ".cache" / "d200" / "agents" / f"claude-code-{session}.json"
    return json.loads(path.read_text(encoding="utf-8"))


class HookRecordTest(unittest.TestCase):
    def test_records_herdr_terminal(self):
        from hooks import agent_hook
        with mock.patch.object(agent_hook, "_win_lineage", return_value=(42, "codex", 0, "")), \
                mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t7", "TERM_PROGRAM": ""}):
            rec = agent_hook._base_windows("codex", "h1", str(ROOT))
        self.assertEqual(rec["herdr_terminal"], "t7")
        self.assertEqual(rec["app"], "herdr")

    def test_editor_ancestry_overrides_inherited_pane(self):
        from hooks import agent_hook
        with mock.patch.object(agent_hook, "_win_lineage", return_value=(42, "codex", 73, "cursor")), \
                mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t7"}):
            rec = agent_hook._base_windows("codex", "h1", str(ROOT))
        self.assertEqual((rec["app"], rec["herdr_terminal"]), ("cursor", ""))

    def test_records_empty_terminal_outside_herdr(self):
        rec = run_hook(Path(tempfile.mkdtemp()), {}, "h2")
        self.assertEqual(rec["herdr_terminal"], "")
        if pc.IS_WINDOWS:
            self.assertNotEqual(rec["app"], "herdr")

    def test_non_windows_hook_also_records_terminal_address(self):
        from hooks import agent_hook

        with mock.patch.object(agent_hook, "IS_WINDOWS", False), \
                mock.patch.object(agent_hook.os, "getppid", return_value=123), \
                mock.patch.object(agent_hook, "_ps", side_effect=lambda pid, field: ""), \
                mock.patch.object(agent_hook, "_project", return_value="project"), \
                mock.patch.dict(agent_hook.os.environ,
                                {"HC_TERMINAL_ID": "t9", "__CFBundleIdentifier": "com.superlogical.herdr"},
                                clear=False):
            record = agent_hook._base("claude-code", "session", "/work/project")
        self.assertEqual(record["herdr_terminal"], "t9")
        self.assertEqual(record["bundle"], "com.superlogical.herdr")


class FocusTest(unittest.TestCase):
    def test_press_focuses_exact_herdr_agent(self):
        import hook_agents
        import remote_herdr

        record = {"platform": sys.platform, "agent": "claude-code", "herdr_terminal": "t7",
                  "app": "herdr", "app_pid": 0, "_ssh": None}
        with mock.patch.dict(hook_agents._sessions, {"local:a": record}, clear=True), \
                mock.patch.object(remote_herdr, "_do", return_value=True) as do, \
                mock.patch.object(pc, "raise_herdr", return_value=True) as raise_, \
                mock.patch.object(hook_agents, "_focus_windows") as win, \
                mock.patch.object(hook_agents, "_osa") as osa:
            self.assertTrue(hook_agents.focus_session("local:a"))
        do.assert_called_once_with("agent.focus", "--terminal", "t7")
        raise_.assert_called_once_with()
        win.assert_not_called()
        osa.assert_not_called()

    def test_remote_herdr_session_is_not_focused_locally(self):
        import hook_agents
        import remote_herdr

        record = {"platform": "darwin", "agent": "claude-code", "herdr_terminal": "t7", "_ssh": "studio"}
        with mock.patch.dict(hook_agents._sessions, {"studio:a": record}, clear=True), \
                mock.patch.object(remote_herdr, "_do") as do:
            self.assertFalse(hook_agents.focus_session("studio:a"))
        do.assert_not_called()

    def test_iterm_hook_focuses_its_tty_despite_inherited_address(self):
        import hook_agents
        record = {"bundle": "com.googlecode.iterm2", "tty": "ttys007", "herdr_terminal": "t7"}
        with mock.patch.dict(hook_agents._sessions, {"local:b": record}, clear=True), \
                mock.patch.object(hook_agents.remote_herdr, "focus_terminal") as focus, \
                mock.patch.object(hook_agents, "_osa") as select:
            self.assertTrue(hook_agents.focus_session("local:b"))
        self.assertIn("/dev/ttys007", select.call_args.args[0])
        focus.assert_not_called()


class HerdrSessionsTest(unittest.TestCase):
    TERMS = [
        {"address": "t2", "agent": "claude-code", "cwd": r"C:\work\alpha",
         "status": "working", "where": "alpha / 1"},
        {"address": "t3", "agent": r"C:\pwsh.exe", "cwd": r"C:\work\beta", "where": "beta / 1"},
        {"address": "t4", "agent": "codex", "cwd": r"C:\work\beta",
         "status": "blocked", "where": "beta / 2"},
        {"address": "t5", "agent": "claude-code", "cwd": r"C:\work\gamma",
         "status": "done", "where": "gamma / 1"},
        {"address": "t6", "agent": "claude-code", "cwd": r"C:\work\gamma",
         "status": "working", "where": "gamma / 2", "parent": "t5", "name": "worker"},
    ]

    def run_state(self, hook_items, pids=None, enabled=True):
        import hook_agents
        import remote_herdr

        pids = pids or {}
        with mock.patch.object(hook_agents, "HERDR_SESSIONS", enabled), \
                mock.patch.object(hook_agents.osc_providers, "scan", return_value=[]), \
                mock.patch.object(hook_agents, "_scan", return_value=[dict(d, _ssh=None) for d in hook_items]), \
                mock.patch.object(hook_agents, "_project_name", side_effect=lambda cwd, fallback: fallback), \
                mock.patch.dict(hook_agents._herdr_pids, {}, clear=True), \
                mock.patch.object(remote_herdr, "local_terminals",
                                  return_value=[dict(t) for t in self.TERMS]) as listing, \
                mock.patch.object(remote_herdr, "foreground_pid", side_effect=lambda addr: pids.get(addr, 0)):
            state = hook_agents.state([None])
            return state, dict(hook_agents._sessions), listing

    def test_adds_live_agents_without_hook_records(self):
        state, sessions, _ = self.run_state([])
        self.assertEqual(sorted(sessions),
                         ["local:herdr-t2", "local:herdr-t4", "local:herdr-t5", "local:herdr-t6"])
        by_name = {workspace.name: workspace for workspace in state.workspaces}
        self.assertEqual((by_name["alpha"].working, by_name["beta"].attention, by_name["gamma"].done),
                         (1, 1, 1))
        self.assertEqual(by_name["gamma"].working, 1)
        self.assertEqual(sessions["local:herdr-t4"]["herdr_terminal"], "t4")

    def test_live_status_is_authoritative_and_duplicates_merge(self):
        hooks = [
            {"id": "claude-code-a", "agent": "claude-code", "status": "done", "project": "alpha",
             "pid": 100, "herdr_terminal": "t2", "platform": "win32"},
            {"id": "codex-b", "agent": "codex", "status": "working", "project": "beta",
             "pid": 400, "herdr_terminal": "", "platform": "win32"},
        ]
        state, sessions, _ = self.run_state(hooks, pids={"t4": 400, "t5": 500})
        self.assertEqual(sorted(sessions),
                         ["local:claude-code-a", "local:codex-b", "local:herdr-t5", "local:herdr-t6"])
        self.assertEqual(sessions["local:codex-b"]["herdr_terminal"], "t4")
        by_name = {workspace.name: workspace for workspace in state.workspaces}
        self.assertEqual((by_name["alpha"].done, by_name["alpha"].working), (0, 1))
        self.assertEqual(by_name["beta"].attention, 1)

    def test_stale_shared_codex_address_is_rebound_by_project(self):
        terms = [
            {"address": "t11", "agent": "codex", "cwd": r"C:\work\other",
             "status": "idle", "where": "other / 1"},
            {"address": "t18", "agent": "codex", "cwd": r"C:\work\target",
             "status": "working", "where": "target / 1"},
        ]
        hooks = [{"id": "codex-main", "agent": "codex", "status": "done", "project": "target",
                  "cwd": r"C:\work\target", "pid": 999, "herdr_terminal": "t11",
                  "platform": "win32", "top": True}]
        with mock.patch.object(self, "TERMS", terms):
            state, sessions, _ = self.run_state(hooks)
        self.assertEqual(sessions["local:codex-main"]["herdr_terminal"], "t18")
        self.assertEqual(sessions["local:codex-main"]["status"], "working")
        self.assertEqual(next(w for w in state.workspaces if w.name == "target").working, 1)

    def test_herdr_space_wins_and_completed_ghost_is_removed(self):
        terms = [{"address": "t1c", "agent": "codex", "cwd": r"C:\work\VulnLedger",
                  "status": "working", "where": "brushknight-agentdeck / 1"}]
        hooks = [
            {"id": "vuln", "agent": "codex", "status": "done", "project": "VulnLedger",
             "cwd": r"C:\work\VulnLedger", "pid": 900, "herdr_terminal": "stale",
             "app": "herdr", "platform": "win32", "top": True},
            {"id": "brush", "agent": "codex", "status": "done", "project": "brushknight-agentdeck",
             "cwd": r"C:\work\brushknight-agentdeck", "pid": 900, "herdr_terminal": "stale",
             "app": "herdr", "platform": "win32", "top": True},
        ]
        with mock.patch.object(self, "TERMS", terms):
            state, sessions, _ = self.run_state(hooks)
        self.assertEqual(sessions["local:brush"]["herdr_terminal"], "t1c")
        self.assertEqual(sessions["local:brush"]["status"], "working")
        self.assertNotIn("local:vuln", sessions)
        self.assertNotIn("VulnLedger", {workspace.name for workspace in state.workspaces})

    def test_empty_live_snapshot_does_not_prune_hook_records(self):
        hooks = [{"id": "kept", "agent": "codex", "status": "done", "project": "kept",
                  "pid": 900, "herdr_terminal": "t9", "app": "herdr", "platform": "win32"}]
        with mock.patch.object(self, "TERMS", []):
            _, sessions, _ = self.run_state(hooks)
        self.assertIn("local:kept", sessions)

    def test_matching_protects_other_apps_and_conflicting_pids(self):
        hooks = [
            {"id": "editor", "agent": "codex", "status": "done", "project": "beta",
             "pid": 100, "app": "code", "herdr_terminal": "t4"},
            {"id": "old", "agent": "codex", "status": "working", "project": "beta",
             "pid": 101, "app": "herdr"},
        ]
        _, sessions, _ = self.run_state(hooks, pids={"t4": 100})
        self.assertEqual(sessions["local:editor"]["status"], "done")
        self.assertNotIn("herdr_terminal", sessions["local:old"])
        self.assertIn("local:herdr-t4", sessions)

    def test_exact_match_uses_context_and_preserves_live_child_status(self):
        hooks = [
            {"id": "wrong", "agent": "claude-code", "status": "done", "project": "elsewhere",
             "herdr_terminal": "t6", "updated": 999},
            {"id": "child", "agent": "claude-code", "status": "done", "project": "gamma",
             "herdr_terminal": "t6"},
        ]
        _, sessions, _ = self.run_state(hooks)
        self.assertFalse(sessions["local:child"]["top"])
        self.assertEqual(sessions["local:child"]["status"], "working")
        self.assertNotIn("local:wrong", sessions)

    def test_conflicting_inherited_address_yields_to_actual_owner(self):
        hooks = [
            {"id": "wrong", "agent": "codex", "status": "done", "project": "alpha",
             "herdr_terminal": "t4", "updated": 999},
            {"id": "owner", "agent": "codex", "status": "done", "project": "beta",
             "app": "herdr", "pid": 400},
            {"id": "editor", "agent": "codex", "status": "done", "project": "beta",
             "app": "herdr", "term_program": "vscode", "herdr_terminal": "t4"},
        ]
        _, sessions, _ = self.run_state(hooks, {"t4": 400})
        self.assertEqual(sessions["local:owner"]["herdr_terminal"], "t4")
        self.assertEqual(sessions["local:editor"]["status"], "done")
        self.assertNotIn("local:wrong", sessions)

    def test_exact_match_and_empty_hooks_skip_pid_probes(self):
        import hook_agents
        hook = {"id": "exact", "agent": "codex", "status": "idle", "project": "beta",
                "herdr_terminal": "t4", "pid": 42}
        with mock.patch.object(hook_agents, "_herdr_pid", side_effect=AssertionError):
            self.run_state([hook])
            self.run_state([])

    def test_disabled_and_remote_only_skip_local_herdr(self):
        _, sessions, listing = self.run_state([], enabled=False)
        self.assertEqual(sessions, {})
        listing.assert_not_called()

        import hook_agents
        import remote_herdr
        with mock.patch.object(hook_agents, "HERDR_SESSIONS", True), \
                mock.patch.object(hook_agents, "_scan", return_value=[]), \
                mock.patch.object(remote_herdr, "local_terminals") as listing2:
            hook_agents.state(["studio"])
        listing2.assert_not_called()

    def test_local_terminals_filters_non_live_entries(self):
        import remote_herdr

        tmp = Path(tempfile.mkdtemp()) / "hc.exe"
        tmp.write_bytes(b"")
        response = {"terminals": [{"address": "t1", "state": "live"},
                                  {"address": "macmini/t5", "state": "live"},
                                  {"address": "t2", "state": "finished"},
                                  {"state": "live"}]}
        with mock.patch.object(remote_herdr, "HC", str(tmp)), \
                mock.patch.object(remote_herdr, "_json", return_value=response):
            self.assertEqual(remote_herdr.local_terminals(), [{"address": "t1", "state": "live"}])


class HerdrAppTest(unittest.TestCase):
    def test_default_app_location_for_current_platform(self):
        tmp = Path(tempfile.mkdtemp())
        if pc.IS_WINDOWS:
            executable = tmp / "Programs" / "herdr-app" / "herdr-app.exe"
            env = {"LOCALAPPDATA": str(tmp)}
        else:
            executable = tmp / ".local" / "bin" / "herdr-app"
            env = {"HOME": str(tmp)}
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b"")
        with mock.patch.dict(os.environ, env):
            self.assertEqual(Path(pc.herdr_app()), executable)

    def test_raise_herdr_windows_focuses_or_opens(self):
        with mock.patch.object(pc, "IS_WINDOWS", True), \
                mock.patch.object(pc, "find_app_window", return_value=123) as find, \
                mock.patch.object(pc, "activate_hwnd", return_value=True) as activate, \
                mock.patch.object(pc, "open_target") as open_:
            self.assertTrue(pc.raise_herdr())
        find.assert_called_once_with("herdr-app.exe")
        activate.assert_called_once_with(123)
        open_.assert_not_called()

        with mock.patch.object(pc, "IS_WINDOWS", True), \
                mock.patch.object(pc, "find_app_window", return_value=0), \
                mock.patch.object(pc, "herdr_app", return_value=r"C:\Herdr\herdr-app.exe"), \
                mock.patch.object(pc, "open_target", return_value=True) as open_:
            self.assertTrue(pc.raise_herdr())
        open_.assert_called_once_with(r"C:\Herdr\herdr-app.exe")

    def test_macos_default_cli_paths_are_preserved(self):
        paths = {
            "~/.local/bin/herdr-app": "/Users/test/.local/bin/herdr-app",
            "~/.local/bin/hc": "/Users/test/.local/bin/hc",
        }
        with mock.patch.object(pc, "IS_WINDOWS", False), \
                mock.patch.object(pc.os.path, "expanduser", side_effect=lambda path: paths[path]), \
                mock.patch.object(pc.os.path, "exists", return_value=True):
            self.assertEqual(pc.herdr_app(), paths["~/.local/bin/herdr-app"])
            self.assertEqual(pc.herdr_core(), paths["~/.local/bin/hc"])

    def test_raise_herdr_macos_keeps_open_app_behavior(self):
        with mock.patch.object(pc, "IS_WINDOWS", False), mock.patch.object(pc.subprocess, "run") as run:
            run.return_value.returncode = 0
            self.assertTrue(pc.raise_herdr())
            run.return_value.returncode = 1
            self.assertFalse(pc.raise_herdr())
        run.assert_called_with(["open", "-a", "Herdr"], capture_output=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
