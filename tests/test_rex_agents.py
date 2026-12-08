"""Rex OSC 7501 collection, deduplication and navigation."""

import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import rex_agents
import osc7501
import osc_providers
from agent_status import canonical_agent


class RexScanTest(unittest.TestCase):
    def setUp(self):
        rex_agents._cache_at = 0
        rex_agents._cache = []

    def test_windows_scheduled_task_can_find_standard_install_without_path(self):
        with mock.patch.object(rex_agents.shutil, "which", return_value=None), \
                mock.patch.object(rex_agents.sys, "platform", "win32"), \
                mock.patch.dict(rex_agents.os.environ, {"LOCALAPPDATA": "C:\\Local"}, clear=True), \
                mock.patch.object(rex_agents.os.path, "isfile", side_effect=lambda p: p.endswith("rex.com")):
            self.assertEqual(rex_agents._rex_executable(), "C:\\Local\\Superlogical\\Rex\\rex.com")

    def test_rex_bin_dir_wins_over_path(self):
        expected = "/matching/rex"
        with mock.patch.object(rex_agents.shutil, "which", return_value="/other/rex"), \
                mock.patch.object(rex_agents.sys, "platform", "darwin"), \
                mock.patch.dict(rex_agents.os.environ, {"REX_BIN_DIR": "/matching"}), \
                mock.patch.object(rex_agents.os.path, "isfile", side_effect=lambda p: p == expected), \
                mock.patch.object(rex_agents.os, "access", return_value=True):
            self.assertEqual(rex_agents._rex_executable(), expected)

    def test_macos_launch_agent_finds_cli_inside_app_bundle(self):
        suffix = "Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex"
        with mock.patch.object(rex_agents.shutil, "which", return_value=None), \
                mock.patch.object(rex_agents.sys, "platform", "darwin"), \
                mock.patch.dict(rex_agents.os.environ, {}, clear=True), \
                mock.patch.object(rex_agents.os.path, "isfile", side_effect=lambda p: p.endswith(suffix)), \
                mock.patch.object(rex_agents.os, "access", return_value=True):
            self.assertEqual(
                rex_agents._rex_executable(),
                "/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex",
            )

    def test_macos_finds_current_server_cli_in_application_support(self):
        expected = ("/Users/me/Library/Application Support/com.superlogical.rex/RexServer/Versions/Current/"
                    "Rex Server.app/Contents/MacOS/rex")
        with mock.patch.object(rex_agents.shutil, "which", return_value=None), \
                mock.patch.object(rex_agents.sys, "platform", "darwin"), \
                mock.patch.dict(rex_agents.os.environ, {}, clear=True), \
                mock.patch.object(rex_agents.os.path, "expanduser",
                                  side_effect=lambda p: p.replace("~", "/Users/me", 1)), \
                mock.patch.object(rex_agents.os.path, "isfile", side_effect=lambda p: p == expected), \
                mock.patch.object(rex_agents.os, "access", return_value=True):
            self.assertEqual(rex_agents._rex_executable(), expected)

    def test_macos_rejects_non_executable_cli_candidate(self):
        with mock.patch.object(rex_agents.shutil, "which", return_value=None), \
                mock.patch.object(rex_agents.sys, "platform", "darwin"), \
                mock.patch.dict(rex_agents.os.environ, {}, clear=True), \
                mock.patch.object(rex_agents.os.path, "isfile", return_value=True), \
                mock.patch.object(rex_agents.os, "access", return_value=False):
            self.assertEqual(rex_agents._rex_executable(), "")

    def test_scan_uses_program_status_and_aggregates_records(self):
        session = {"sessions": [{"session_id": "session:s1", "label": "work"}]}
        clients = {"clients": [{
            "client_id": "client:c1", "connection_state": "connected",
            "info": {"kind": "app", "name": "rex-win32"},
            "principal": {"pid": 700}, "session_ids": ["session:s1"],
        }]}
        snap = {"session_id": "session:s1", "session_label": "work", "blocks": [{
            "block_id": "block:b1", "window_id": "window:w1", "owner": "client:c1",
            "active": True, "focused": True,
            "status": {"records": [
                {"state": "idle", "app": "claude-code", "effective_app": "claude-code",
                 "updated_at": "2026-12-06T01:00:00+09:00", "owner": {"pid": 11, "name": "claude"}},
                {"state": "blocked", "effective_app": "claude-code", "id": "tool",
                 "updated_at": "2026-12-06T01:01:00+09:00", "owner": {"pid": 11, "name": "claude"}},
            ]},
            "process": {"foreground": {"pid": 11, "name": "claude", "cwd": "C:\\work\\alpha"}},
        }]}

        def result(args, *_a, **_kw):
            if args[:2] == ["ls", "--json"]:
                return session
            if args[:3] == ["client", "ls", "--json"]:
                return clients
            if args[0] == "do":
                return snap
            return None

        with mock.patch.object(rex_agents, "REX", "rex"), mock.patch.object(rex_agents, "_json", side_effect=result):
            got = rex_agents.scan()
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0]["agent"], got[0]["status"], got[0]["pid"]),
                         ("claude-code", "blocked", 11))
        self.assertEqual((got[0]["rex_session"], got[0]["rex_window"], got[0]["rex_block"]),
                         ("session:s1", "window:w1", "block:b1"))
        self.assertEqual((got[0]["app_pid"], got[0]["cwd"], got[0]["rex_client_sessions"]),
                         (700, "C:\\work\\alpha", 1))

    def test_remote_owner_uses_local_attached_client_for_navigation(self):
        session = {"sessions": [{"session_id": "session:s1", "label": "work"}]}
        clients = {"clients": [
            {"client_id": "client:ipad", "connection_state": "connected",
             "info": {"kind": "app", "platform": "ios"}, "principal": {},
             "session_ids": ["session:s1"]},
            {"client_id": "client:mac", "connection_state": "connected",
             "info": {"kind": "app", "platform": "macos"}, "principal": {"pid": 700},
             "session_ids": ["session:s1"]},
        ]}
        snap = {"session_id": "session:s1", "blocks": [{
            "block_id": "block:b1", "window_id": "window:w1", "owner": "client:ipad",
            "active": True, "focused": True,
            "status": {"records": [{"state": "done", "app": "codex"}]}, "process": {},
        }]}

        def result(args, *_a, **_kw):
            if args[:2] == ["ls", "--json"]:
                return session
            if args[:3] == ["client", "ls", "--json"]:
                return clients
            return snap if args and args[0] == "do" else None

        with mock.patch.object(rex_agents, "_json", side_effect=result):
            got = rex_agents._scan_now()[1]
        self.assertEqual((got[0]["rex_client"], got[0]["app_pid"]), ("client:mac", 700))

    def test_unknown_osc_app_is_not_an_agent_tile(self):
        programs = osc7501.aggregate([{
            "state": "working", "app": "terraform", "updated_at": "2026-12-06T01:00:00Z",
        }])
        self.assertEqual([(p.app, p.state) for p in programs], [("terraform", "working")])
        self.assertEqual(canonical_agent(programs[0].app), "")

    def test_transient_failure_keeps_recent_complete_snapshot(self):
        item = {"id": "rex-b1-codex", "agent": "codex"}
        with mock.patch.object(rex_agents, "REX", "rex"), \
                mock.patch.object(rex_agents, "_scan_now", side_effect=[(True, [item]), (False, [])]), \
                mock.patch.object(rex_agents.time, "monotonic", side_effect=[100.0, 105.0]):
            first = rex_agents.scan()
            first[0]["agent"] = "mutated by caller"
            second = rex_agents.scan()
        self.assertEqual(second, [{"id": "rex-b1-codex", "agent": "codex"}])

    def test_expired_cache_is_not_shown(self):
        rex_agents._cache_at = 100.0
        rex_agents._cache = [{"id": "old"}]
        with mock.patch.object(rex_agents, "REX", "rex"), \
                mock.patch.object(rex_agents, "_scan_now", return_value=(False, [])), \
                mock.patch.object(rex_agents.time, "monotonic", return_value=116.0):
            self.assertEqual(rex_agents.scan(), [])

    def test_empty_session_list_skips_client_lookup(self):
        with mock.patch.object(rex_agents, "_json", return_value={"sessions": []}) as query:
            self.assertEqual(rex_agents._scan_now(), (True, []))
        query.assert_called_once_with(["ls", "--json"])

    def test_missing_blocks_is_incomplete_but_empty_lua_table_is_valid(self):
        for snap, complete in (({}, False), ({"blocks": None}, False), ({"blocks": {}}, True)):
            replies = [{"sessions": [{"session_id": "s1"}]}, {"clients": []}, snap]
            with self.subTest(snap=snap), mock.patch.object(rex_agents, "_json", side_effect=replies):
                self.assertEqual(rex_agents._scan_now(), (complete, []))

    def test_malformed_reply_uses_recent_cache(self):
        rex_agents._cache_at, rex_agents._cache = 100, [{"id": "good"}]
        with mock.patch.object(rex_agents, "REX", "rex"), \
                mock.patch.object(rex_agents, "_scan_now", side_effect=ValueError("invalid reply")), \
                mock.patch.object(rex_agents.time, "monotonic", return_value=103):
            self.assertEqual(rex_agents.scan(), [{"id": "good"}])

    def test_scan_rediscovers_rex_installed_after_import(self):
        with mock.patch.object(rex_agents, "REX", ""), \
                mock.patch.object(rex_agents, "_rex_executable", return_value="rex") as discover, \
                mock.patch.object(rex_agents, "_scan_now", return_value=(True, [])):
            self.assertEqual(rex_agents.scan(), [])
        discover.assert_called_once_with()


class Osc7501Test(unittest.TestCase):
    def test_hierarchy_surfaces_urgent_child_and_keeps_apps_separate(self):
        records = [
            {"state": "idle", "app": "claude-code", "effective_app": "claude-code",
             "updated_at": "2026-12-06T01:00:00Z"},
            {"state": "working", "app": "claude-code", "id": "tool",
             "updated_at": "2026-12-06T01:00:30Z"},
            {"state": "blocked", "id": "tool/question",
             "updated_at": "2026-12-06T01:01:00Z", "kind": "question"},
            {"state": "working", "app": "codex", "effective_app": "codex",
             "updated_at": "2026-12-06T01:02:00Z", "progress": 42},
        ]
        got = osc7501.aggregate(records)
        self.assertEqual([(x.app, x.state) for x in got], [("claude-code", "blocked"), ("codex", "working")])
        self.assertEqual((got[0].record_id, got[0].kind, got[1].progress), ("tool/question", "question", 42))

    def test_unknown_state_is_absent(self):
        self.assertEqual(osc7501.aggregate([{
            "state": "future-state", "app": "codex", "updated_at": "bad", "msg": "x" * 2000,
            "progress": 255, "owner": {"pid": "bad"},
        }]), [])

    def test_text_progress_and_owner_are_validated_to_protocol_limits(self):
        got = osc7501.aggregate([{
            "state": "done", "app": "codex", "updated_at": "bad",
            "title": "가" * 100, "msg": "나" * 1000, "progress": 42,
            "owner": {"pid": "bad"},
        }])[0]
        self.assertEqual((got.state, got.updated_ts, got.progress, got.owner_pid), ("done", 0.0, None, 0))
        self.assertLessEqual(len(got.title.encode("utf-8")), 192)
        self.assertLessEqual(len(got.message.encode("utf-8")), 2048)

    def test_invalid_app_identifier_is_absent(self):
        self.assertEqual(osc7501.aggregate([{"state": "working", "app": "not an app"}]), [])
        self.assertEqual(osc7501.aggregate([{"state": "working", "app": "a" * 33}]), [])

    def test_invalid_or_overlong_record_id_is_not_truncated_into_hierarchy(self):
        records = [
            {"state": "idle", "app": "codex"},
            {"state": "blocked", "id": "a" * 129},
            {"state": "error", "id": "valid/has space"},
        ]
        got = osc7501.aggregate(records)
        self.assertEqual([(x.app, x.state, x.record_id) for x in got], [("codex", "idle", "")])

    def test_alert_version_distinguishes_repeated_done(self):
        from remote_herdr import StudioState, Workspace, alert_keys, apply_ack

        first = Workspace("p")
        first.add("t", "codex", "done", alert_token="v1")
        acked = alert_keys(first)
        self.assertEqual(apply_ack(StudioState(True, [first]), acked).done, 0)

        second = Workspace("p")
        second.add("t", "codex", "done", alert_token="v2")
        self.assertEqual(apply_ack(StudioState(True, [second]), acked).done, 1)


class ProviderRegistryTest(unittest.TestCase):
    def test_provider_transport_is_dispatched_without_dashboard_knowing_rex(self):
        provider = mock.Mock()
        provider.scan.return_value = [{"id": "one"}]
        provider.focus.return_value = True
        provider.seen.return_value = True
        with mock.patch.dict(osc_providers.PROVIDERS, {"future-terminal": provider}, clear=True):
            items = osc_providers.scan()
            self.assertEqual(items, [{"id": "one", "status_provider": "future-terminal"}])
            self.assertTrue(osc_providers.focus(items[0]))
            self.assertTrue(osc_providers.seen(items[0]))

    def test_broken_optional_provider_is_isolated(self):
        broken = mock.Mock()
        broken.scan.side_effect = RuntimeError("offline")
        with mock.patch.dict(osc_providers.PROVIDERS, {"broken": broken}, clear=True):
            self.assertEqual(osc_providers.scan(), [])


class RexFocusTest(unittest.TestCase):
    RECORD = {"rex_session": "session:s1", "rex_window": "window:w1", "rex_block": "block:b1",
              "rex_client": "client:c1", "app_pid": 700}

    def test_focus_selects_exact_block_and_raises_client(self):
        done = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch.object(rex_agents, "_run", return_value=done) as run, \
                mock.patch.object(rex_agents.platform_compat, "IS_WINDOWS", True), \
                mock.patch.object(rex_agents.platform_compat, "activate_pid", return_value=True) as activate:
            self.assertTrue(rex_agents.focus(dict(self.RECORD)))
        self.assertEqual(run.call_args_list[0].args[0],
                         ["-C", "client:c1", "focus", "block:b1", "-s", "session:s1"])
        self.assertIn('"window_id":"window:w1"', run.call_args_list[1].args[0][-1])
        activate.assert_called_once_with(700)

    def test_seen_only_for_foreground_unambiguous_client(self):
        record = {**self.RECORD, "rex_active": True, "rex_focused": True, "rex_client_sessions": 1}
        with mock.patch.object(rex_agents.platform_compat, "IS_WINDOWS", True), \
                mock.patch.object(rex_agents.platform_compat, "foreground_pid", return_value=700):
            self.assertTrue(rex_agents.seen(record))
            self.assertFalse(rex_agents.seen({**record, "rex_client_sessions": 2}))
            self.assertFalse(rex_agents.seen({**record, "rex_focused": False}))

    def test_macos_focus_activates_rex_by_bundle_id(self):
        done = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch.object(rex_agents, "_run", return_value=done), \
                mock.patch.object(rex_agents.platform_compat, "IS_WINDOWS", False), \
                mock.patch.object(rex_agents.platform_compat, "IS_MAC", True), \
                mock.patch.object(rex_agents.subprocess, "run", return_value=done) as run:
            self.assertTrue(rex_agents.focus(dict(self.RECORD)))
        run.assert_called_once_with(["open", "-b", "com.superlogical.rex"],
                                    capture_output=True, timeout=5)

    def test_macos_seen_requires_frontmost_rex_and_one_session(self):
        record = {**self.RECORD, "rex_active": True, "rex_focused": True, "rex_client_sessions": 1}
        with mock.patch.object(rex_agents.platform_compat, "IS_WINDOWS", False), \
                mock.patch.object(rex_agents.platform_compat, "IS_MAC", True), \
                mock.patch.object(rex_agents.platform_compat, "foreground_bundle",
                                  return_value="com.superlogical.rex"):
            self.assertTrue(rex_agents.seen(record))
            self.assertFalse(rex_agents.seen({**record, "rex_client_sessions": 2}))

    def test_failed_selection_does_not_raise_mac_app(self):
        with mock.patch.object(rex_agents, "_run", return_value=None), \
                mock.patch.object(rex_agents.platform_compat, "IS_WINDOWS", False), \
                mock.patch.object(rex_agents.platform_compat, "IS_MAC", True), \
                mock.patch.object(rex_agents.subprocess, "run") as open_app:
            self.assertFalse(rex_agents.focus(self.RECORD))
        open_app.assert_not_called()

    def test_option_like_ids_rejected_before_cli(self):
        for key in ("rex_session", "rex_block", "rex_client", "rex_window"):
            with self.subTest(key=key), mock.patch.object(rex_agents, "_run") as run:
                self.assertFalse(rex_agents.focus({**self.RECORD, key: "--help"}))
                run.assert_not_called()

    def test_macos_foreground_bundle_uses_launchservices_without_apple_events(self):
        front = subprocess.CompletedProcess([], 0, 'ASN:0x0-0x123:', "")
        info = subprocess.CompletedProcess([], 0, '"bundleID"="com.superlogical.rex"\n', "")
        with mock.patch.object(rex_agents.platform_compat, "IS_MAC", True), \
                mock.patch.object(rex_agents.platform_compat.subprocess, "run",
                                  side_effect=[front, info]) as run:
            self.assertEqual(rex_agents.platform_compat.foreground_bundle(), "com.superlogical.rex")
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[0].args[0], ["/usr/bin/lsappinfo", "front"])


class HookMergeTest(unittest.TestCase):
    def test_rex_location_wins_over_inherited_herdr_address(self):
        import hook_agents

        provided = {"agent": "codex", "app": "rex", "provider_location": "rex:b1", "pid": 11, "id": "rex"}
        hook = {**provided, "id": "hook", "herdr_terminal": "t1", "title": "Rex session"}
        editor = {"id": "editor", "agent": "codex", "app": "cursor", "pid": 11}
        with mock.patch.object(hook_agents, "OSC7501_ENABLED", True), \
                mock.patch.object(osc_providers, "scan", return_value=[provided]):
            self.assertEqual(hook_agents._merge_osc([hook, editor]), [editor, provided])
            self.assertEqual(provided["title"], "Rex session")
            self.assertEqual(hook_agents._merge_osc([editor]), [editor, provided])

    def test_shared_pid_alone_cannot_identify_a_rex_session(self):
        import hook_agents

        hook = {"agent": "codex", "pid": 11, "id": "one"}
        other = {**hook, "id": "two"}
        supplied = {**hook, "id": "rex", "app": "rex"}
        with mock.patch.object(hook_agents, "OSC7501_ENABLED", True), \
                mock.patch.object(osc_providers, "scan", return_value=[supplied]):
            self.assertEqual(hook_agents._merge_osc([hook, other]), [hook, other, supplied])

    def test_macos_seen_terms_includes_safe_provider_result(self):
        import hook_agents

        record = {"_ssh": None, "status_provider": "rex"}
        with mock.patch.dict(hook_agents._sessions, {"local:rex-b1": record}, clear=True), \
                mock.patch.object(hook_agents.platform_compat, "IS_WINDOWS", False), \
                mock.patch.object(hook_agents.osc_providers, "seen", return_value=True):
            self.assertEqual(hook_agents.seen_terms(), ["local:rex-b1"])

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

    def test_osc_record_replaces_duplicate_hook_record(self):
        import hook_agents

        hook = {"id": "claude-code-thread", "agent": "claude-code", "status": "done", "pid": 11,
                "project": "alpha", "cwd": "C:\\work\\alpha", "updated": 2, "_ssh": None,
                "rex_block": "block:b1"}
        rex = {"id": "rex-b1", "agent": "claude-code", "status": "working", "pid": 11,
               "project": "work", "cwd": "", "_ssh": None, "rex_block": "block:b1"}
        with mock.patch.object(hook_agents, "OSC7501_ENABLED", True), \
                mock.patch.object(hook_agents.osc_providers, "scan", return_value=[rex]):
            got = hook_agents._merge_osc([hook])
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0]["id"], got[0]["status"], got[0]["project"], got[0]["cwd"]),
                         ("rex-b1", "working", "alpha", "C:\\work\\alpha"))

    def test_disabled_standard_provider_does_not_poll(self):
        import hook_agents

        hook = {"id": "h1"}
        with mock.patch.object(hook_agents, "OSC7501_ENABLED", False), \
                mock.patch.object(hook_agents.osc_providers, "scan") as scan:
            self.assertEqual(hook_agents._merge_osc([hook]), [hook])
        scan.assert_not_called()

    def test_child_hook_at_same_location_survives_merge(self):
        import hook_agents

        parent = {"agent": "codex", "provider_location": "rex:b1", "id": "parent"}
        child = {**parent, "top": False, "id": "child"}
        provided = {**parent, "id": "rex"}
        with mock.patch.object(hook_agents, "OSC7501_ENABLED", True), \
                mock.patch.object(osc_providers, "scan", return_value=[provided]):
            self.assertEqual(hook_agents._merge_osc([parent, child]), [child, provided])

    def test_disabled_provider_skips_focus(self):
        import hook_agents

        with mock.patch.object(hook_agents, "OSC7501_ENABLED", False), \
                mock.patch.dict(hook_agents._sessions, {"test": {"status_provider": "rex"}}), \
                mock.patch.object(osc_providers, "focus") as focus:
            self.assertFalse(hook_agents.focus_session("test"))
        focus.assert_not_called()

    def test_focus_session_routes_rex_before_terminal_logic(self):
        import hook_agents

        record = {"_ssh": None, "platform": "win32", "rex_block": "block:b1", "status_provider": "rex"}
        with mock.patch.dict(hook_agents._sessions, {"local:rex-b1": record}, clear=True), \
                mock.patch.object(hook_agents.osc_providers, "focus", return_value=True) as focus, \
                mock.patch.object(hook_agents, "_focus_windows") as windows:
            self.assertTrue(hook_agents.focus_session("local:rex-b1"))
        focus.assert_called_once_with(record)
        windows.assert_not_called()

    def test_macos_provider_focus_failure_falls_back_to_bundle(self):
        import hook_agents

        record = {"_ssh": None, "status_provider": "rex", "bundle": "com.superlogical.rex"}
        with mock.patch.dict(hook_agents._sessions, {"local:rex-b1": record}, clear=True), \
                mock.patch.object(hook_agents.osc_providers, "focus", return_value=False), \
                mock.patch.object(hook_agents.platform_compat, "IS_WINDOWS", False), \
                mock.patch.object(hook_agents.subprocess, "run") as run:
            self.assertTrue(hook_agents.focus_session("local:rex-b1"))
        run.assert_called_once_with(["open", "-b", "com.superlogical.rex"], timeout=10)

if __name__ == "__main__":
    unittest.main()
