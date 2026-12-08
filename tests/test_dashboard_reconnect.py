"""장치가 끊겼을 때 인트로와 화면 그리기를 건너뛰는지 확인한다."""

import threading
import unittest
from concurrent.futures import Future
from types import SimpleNamespace
from unittest import mock

import dashboard
from remote_herdr import StudioState, Workspace


class DashboardReconnectTest(unittest.TestCase):
    def setUp(self):
        self.dash = dashboard.Dashboard.__new__(dashboard.Dashboard)
        self.dash.deck = SimpleNamespace(connected=threading.Event(), set_buttons=mock.Mock())

    def test_studio_poll_returns_while_busy_then_publishes_finished_result(self):
        pending = Future()
        self.dash._studio_lock = threading.RLock()
        self.dash._studio_poll = None
        self.dash.pool = mock.Mock()
        self.dash.pool.submit.return_value = pending
        self.dash.raw_studio = StudioState(False, [])
        self.dash.acked = set()
        self.assertFalse(self.dash.poll_studio(start=True))
        self.assertFalse(self.dash.poll_studio(start=True))
        self.dash.pool.submit.assert_called_once_with(dashboard.studio_state)
        result = StudioState(True, [])
        pending.set_result(result)
        self.assertTrue(self.dash.poll_studio(start=False))
        self.assertIs(self.dash.raw_studio, result)
        self.assertIsNone(self.dash._studio_poll)

    def test_play_intro_skips_sound_and_mark_seen_while_disconnected(self):
        self.dash.page = 1
        with (mock.patch.object(dashboard, "play") as play,
              mock.patch.object(dashboard, "intro") as intro):
            self.dash.play_intro()

        self.assertEqual(self.dash.page, dashboard.HOME_PAGE)
        play.assert_not_called()
        intro.intro_frame.assert_not_called()
        intro.mark_seen.assert_not_called()

    def test_render_and_render_home_skip_writes_while_disconnected(self):
        for render in (self.dash.render, self.dash.render_home):
            with self.subTest(method=render.__name__):
                self.assertIsNone(render())
                self.dash.deck.set_buttons.assert_not_called()

    def test_signature_changes_when_same_status_gets_new_alert_version(self):
        first = Workspace("p")
        first.add("t", "codex", "done", alert_token="v1")
        second = Workspace("p")
        second.add("t", "codex", "done", alert_token="v2")

        self.assertNotEqual(dashboard.signature(StudioState(True, [first])),
                            dashboard.signature(StudioState(True, [second])))

    def test_signature_changes_when_idle_agent_identity_changes(self):
        first = Workspace("p")
        first.add("claude-term", "claude-code", "idle")
        second = Workspace("p")
        second.add("codex-term", "codex", "idle")

        self.assertNotEqual(dashboard.signature(StudioState(True, [first])),
                            dashboard.signature(StudioState(True, [second])))
