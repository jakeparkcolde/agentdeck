"""Alert navigation stays bound to the frame the user actually pressed."""

import threading
import unittest
from concurrent.futures import Future
from unittest import mock

import dashboard
import hook_agents
from remote_herdr import StudioState, Workspace, alert_key, alert_keys, apply_ack


class ImmediatePool:
    def submit(self, fn, *args, **kwargs):
        future = Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except Exception as exc:  # pragma: no cover - Future behavior under test, not the helper
            future.set_exception(exc)
        return future


def workspace(name, *members):
    ws = Workspace(name)
    for term, status, updated in members:
        ws.add(term, "codex", status, alert_token=f"v{updated}", updated=updated)
    return ws


class NavigationTest(unittest.TestCase):
    def make_dashboard(self):
        dash = dashboard.Dashboard.__new__(dashboard.Dashboard)
        dash._studio_lock = threading.RLock()
        dash.raw_studio = StudioState(False, [])
        dash.studio = StudioState(False, [])
        dash.acked = set()
        dash._current_alerts = set()
        dash._alert_order = {}
        dash._alert_seq = 0
        dash._summary_alert_target = None
        dash._studio_key_targets = {}
        dash.last_focus = ("", 0, 0.0)
        dash.row_lock_until = 0.0
        dash.pool = ImmediatePool()
        dash.render = mock.Mock()
        return dash

    def test_summary_chooses_new_alert_not_workspace_with_more_old_alerts(self):
        dash = self.make_dashboard()
        pyrit = workspace("PyRIT", ("old-app", "done", 10), ("old-herdr", "done", 20))
        dash.set_studio(StudioState(True, [pyrit], "hooks"))

        sosori = workspace("sosori", ("new-herdr", "done", 30))
        dash.set_studio(StudioState(True, [pyrit, sosori], "hooks"))

        target = dash.newest_alert_target(dash.studio)
        self.assertIsNotNone(target)
        self.assertEqual((target[0].name, target[1]), ("sosori", "new-herdr"))

    def test_studio_press_uses_rendered_mapping_after_live_order_changes(self):
        dash = self.make_dashboard()
        shown = workspace("sosori", ("sosori-term", "done", 30))
        dash._studio_key_targets = {1: ("workspace", shown, "")}
        dash.studio = StudioState(True, [workspace("PyRIT", ("pyrit-term", "done", 40))], "hooks")
        dash.focus_ws = mock.Mock()

        dash.on_studio_press(1)

        dash.focus_ws.assert_called_once_with(shown)

    def test_tower_pane_press_uses_rendered_terminal_mapping(self):
        dash = self.make_dashboard()
        shown = workspace("tower", ("shown-pane", "done", 30))
        dash._studio_key_targets = {0: ("pane", shown, "shown-pane")}
        dash.focus_pane = mock.Mock()

        dash.on_studio_press(0)

        dash.focus_pane.assert_called_once_with(shown, "shown-pane")

    def test_live_herdr_alert_beats_older_app_alert_in_same_workspace(self):
        dash = self.make_dashboard()
        ws = workspace("PyRIT", ("old-chatgpt", "done", 10), ("live-herdr", "done", 30))
        dash.set_studio(StudioState(True, [ws], "hooks"))

        self.assertEqual(dash._ordered_terms(ws)[:2], ["live-herdr", "old-chatgpt"])

    def test_success_acknowledges_only_the_focused_alert(self):
        dash = self.make_dashboard()
        ws = workspace("sosori", ("first", "done", 10), ("second", "done", 20))
        dash.set_studio(StudioState(True, [ws], "hooks"))
        key = alert_key(ws, "second", "done")

        with mock.patch.object(dashboard, "focus_term", return_value=True):
            dash.focus_ws(ws, explicit=("second", key))

        self.assertEqual(dash.acked, {key})
        self.assertEqual(dash.studio.workspaces[0].done_terms, ["first"])
        dash.render.assert_called_once()

    def test_failed_focus_keeps_alert_visible(self):
        dash = self.make_dashboard()
        ws = workspace("remote", ("unreachable", "done", 10))
        dash.set_studio(StudioState(True, [ws], "hooks"))
        key = alert_key(ws, "unreachable", "done")

        with mock.patch.object(dashboard, "focus_term", return_value=False):
            dash.focus_ws(ws, explicit=("unreachable", key))

        self.assertEqual(dash.acked, set())
        self.assertEqual(dash.studio.workspaces[0].done_terms, ["unreachable"])
        dash.render.assert_not_called()

    def test_provider_versions_are_namespaced_by_terminal(self):
        first = Workspace("one")
        first.add("term-a", "codex", "done", alert_token="same-version")
        second = Workspace("two")
        second.add("term-b", "codex", "done", alert_token="same-version")
        state = StudioState(True, [first, second])

        visible = apply_ack(state, alert_keys(first))

        self.assertEqual(visible.workspaces[0].done, 0)
        self.assertEqual(visible.workspaces[1].done, 1)

    def test_herdr_turn_makes_repeated_completion_a_new_alert(self):
        base = {"address": "t7", "agent": "codex", "cwd": r"C:\work\demo", "state": "live",
                "status": "done", "turn": 4, "where": "demo / 1"}
        with mock.patch.object(hook_agents, "HERDR_SESSIONS", True), \
                mock.patch.object(hook_agents.remote_herdr, "local_terminals", return_value=[base]), \
                mock.patch.object(hook_agents, "_project_name", return_value="demo"), \
                mock.patch.dict(hook_agents._herdr_observed, {}, clear=True):
            first = hook_agents._herdr_sessions([])[0]["alert_token"]
            base["turn"] = 5
            second = hook_agents._herdr_sessions([])[0]["alert_token"]

        self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()
