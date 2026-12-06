"""Device-free integration checks; install requirements.txt to enable these."""
import importlib.util
import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import unittest
from unittest.mock import patch

import remote_agy

HAS_DEPS = all(importlib.util.find_spec(name) is not None
               for name in ("hid", "PIL", "certifi", "websockets"))


@unittest.skipUnless(HAS_DEPS, "dashboard checks require requirements.txt")
class DashboardQuotaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import dashboard
        import pages
        from usage import ClaudeUsage, CodexUsage, ModelWindow, Window
        cls.dashboard = dashboard
        cls.pages = pages
        cls.claude_type = ClaudeUsage
        cls.codex_type = CodexUsage
        cls.model_window_type = ModelWindow
        cls.window_type = Window

    def collect(self, buckets, claude_live=None, codex_live=None):
        # 설정과 상관없이 Claude·Codex·AGY 세 열이 다 나오게 (AGY 호스트 지정, ~/.codex 있음)
        with patch.object(self.dashboard, "AGY_HOST", "test-host"), \
             patch.object(self.dashboard.Path, "exists", return_value=True), \
             patch.object(self.dashboard, "agy_quota", return_value=buckets), \
             patch.object(self.dashboard, "claude_usage", return_value=self.claude_type()), \
             patch.object(self.dashboard, "claude_live", return_value=claude_live), \
             patch.object(self.dashboard, "codex_live", return_value=codex_live or self.codex_type()), \
             ThreadPoolExecutor(max_workers=3) as pool:
            return self.dashboard.collect_llms(pool)

    def test_model_specific_limits_reach_summary_and_week_grid(self):
        reset = datetime(2030, 1, 7, tzinfo=timezone.utc)
        claude = self.claude_type(
            five_hour=self.window_type(10, reset),
            seven_day=self.window_type(25, reset),
            model_limits=[self.model_window_type("Fable", self.window_type(48.8, reset), 10080)],
        )
        codex = self.codex_type(
            primary=self.window_type(4, reset),
            secondary=self.window_type(3, reset),
            model_limits=[self.model_window_type(
                "gpt-5.3-codex-spark", self.window_type(70, reset), 300)],
        )

        llms = self.collect([], claude_live=claude, codex_live=codex)

        self.assertEqual([bar[0] for bar in self.pages.llm_tile(llms[0]).bars], ["5H", "주간", "FBL"])
        self.assertEqual([bar[0] for bar in self.pages.llm_tile(llms[1]).bars], ["5H", "주간", "SPRK"])
        self.assertEqual((self.pages.llm_tile(llms[0]).title, self.pages.llm_tile(llms[1]).title),
                         ("51%", "30%"))
        grid = self.pages.page_grid(llms, datetime(2030, 1, 1, tzinfo=timezone.utc))
        self.assertEqual((grid[1].title, grid[5].header, grid[5].title),
                         ("75%", "CLAUDE FBL", "51%"))
        self.assertEqual((grid[3].title, grid[7].header, grid[7].title),
                         ("96%", "CODEX SPRK", "30%"))
        self.assertEqual((grid[6].header, grid[6].title, grid[6].sub),
                         ("CLAUDE API 크레딧", "-", "연결 필요"))
        self.assertEqual((grid[8].header, grid[8].title, grid[8].sub),
                         ("CODEX API 크레딧", "-", "연결 필요"))
        self.assertTrue(grid[5].sub.startswith("리셋 "))
        self.assertTrue(grid[7].sub.startswith("리셋 "))

    def test_fixture_reaches_dashboard_showing_tightest_group(self):
        payload = json.loads((Path(__file__).parent / "fixtures/agy_quota.json").read_text())
        llms = self.collect(remote_agy.parse_quota(payload))
        agy = llms[2]
        self.assertEqual(agy.name, "AGY")
        # 모델 그룹이 여럿이면 창마다 가장 빠듯한 그룹(여기서는 A 의 5h = 0)을 보여준다
        self.assertEqual(agy.five.remaining, 0.0)
        self.assertEqual(agy.week.remaining, .75)
        self.assertEqual(agy.week.reset.isoformat(), "2030-01-07T12:00:00+00:00")
        grid = self.pages.page_grid(llms, datetime(2030, 1, 1, tzinfo=timezone.utc), page=1)
        self.assertEqual((grid[0].title, grid[1].title), ("0%", "75%"))
        self.assertEqual((grid[4].title, grid[9].title), ("◀", "▶"))

    def test_exhausted_quota_remains_zero_in_summary_and_grid(self):
        payload = {"status": "SUCCESS", "command": {"data": {"groups": [
            {"name": "Synthetic", "buckets": [
                {"window": "5h", "remaining_fraction": 0},
                {"window": "weekly", "remaining_fraction": .75}]}]}}}
        llms = self.collect(remote_agy.parse_quota(payload))
        grid = self.pages.page_grid(llms, datetime.now(timezone.utc), page=1)
        self.assertEqual(grid[0].title, "0%")
        self.assertEqual(grid[0].ratio, 0)
        self.assertEqual(self.pages.llm_tile(llms[2]).title, "0%")

    def test_unavailable_quota_displays_placeholder_instead_of_zero(self):
        llms = self.collect(None)
        self.assertIsNone(llms[2].five)
        self.assertIsNone(llms[2].week)
        grid = self.pages.page_grid(llms, datetime.now(timezone.utc), page=1)
        for index in (0, 1):
            self.assertEqual(grid[index].title, "-")
            self.assertIsNone(grid[index].ratio)
        self.assertEqual(self.pages.llm_tile(llms[2]).title, "-")

    def test_login_needed_shows_login_tiles(self):
        with patch.object(self.dashboard.remote_agy, "login_needed", True):
            llms = self.collect(None)
        self.assertTrue(llms[2].login)
        now = datetime(2029, 12, 31, tzinfo=timezone.utc)
        self.assertEqual(self.pages.llm_tile(llms[2]).title, "로그인")
        grid = self.pages.page_grid(llms, now, page=1)
        self.assertEqual((grid[0].title, grid[6].sub), ("로그인", "길게: 로그인"))
        with patch.object(self.dashboard.remote_agy, "login_needed", False):
            self.assertFalse(self.collect(None)[2].login)

    def test_two_weekly_groups_show_separate_bars_and_recommend_primary(self):
        from io import BytesIO

        from PIL import Image

        from d200 import ICON, render_icon
        from remote_herdr import StudioState

        payload = {"status": "SUCCESS", "command": {"data": {"groups": [
            {"name": "Gemini Models", "buckets": [
                {"window": "5h", "remaining_fraction": .86},
                {"window": "weekly", "remaining_fraction": .83}]},
            {"name": "Claude and GPT models", "buckets": [
                {"window": "5h", "remaining_fraction": 0, "disabled": True},
                {"window": "weekly", "remaining_fraction": 0}]},
        ]}}}
        now = datetime(2030, 1, 1, tzinfo=timezone.utc)
        llms = self.collect(remote_agy.parse_quota(payload))
        agy = llms[2]
        self.assertEqual((agy.week.remaining, agy.five.remaining), (.83, .86))
        self.assertEqual(agy.bars, [
            ("5H", .86, self.pages.GREEN, "86%"),
            ("GEM", .83, self.pages.GREEN, "83%"),
            ("3P", 0, self.pages.RED, "0%"),
        ])
        tile = self.pages.llm_tile(agy, now)
        self.assertEqual((tile.title, tile.bars), ("", agy.bars))
        with Image.open(BytesIO(render_icon(tile))) as icon:
            self.assertEqual((icon.format, icon.size), ("PNG", (ICON, ICON)))
            icon.verify()

        detail = self.pages.page_grid(llms, now, page=1)
        week, other_week = detail[1], detail[6]
        self.assertEqual((week.header, week.title), ("AGY GEM 주간", "83%"))
        self.assertEqual((other_week.header, other_week.title), ("AGY 3P 주간", "0%"))
        recommendation = self.pages.page_summary(llms, StudioState(False, []), now)[3]
        self.assertEqual((recommendation.header, recommendation.title, recommendation.sub),
                         ("지금 쓰기 좋은", "AGY", "여유 83%"))

    def test_gemini_wins_tie_and_uses_tightest_fallbacks(self):
        buckets = [
            remote_agy.Bucket("Other Models", "weekly", .83, None),
            remote_agy.Bucket("Other Models", "5h", .4, None),
            remote_agy.Bucket("Gemini Models", "weekly", .83, None),
            remote_agy.Bucket("GPT Models", "weekly", .2, None),
            remote_agy.Bucket("GPT Models", "5h", .3, None),
        ]
        agy = self.collect(buckets)[2]
        self.assertEqual((agy.week.remaining, agy.five.remaining), (.83, .3))
        self.assertEqual([bar[0] for bar in agy.bars], ["5H", "GEM", "3P"])
        self.assertEqual(agy.week_note, "3P 20%")
