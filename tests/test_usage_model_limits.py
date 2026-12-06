"""Provider-specific upper-model quota parsing."""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import usage
from usage import parse_claude_limits, parse_codex_limits


RESET = datetime(2030, 1, 7, tzinfo=timezone.utc)


class ClaudeModelLimitTests(unittest.TestCase):
    def test_parses_scoped_model_limit_from_current_response(self):
        result = parse_claude_limits({
            "five_hour": {"utilization": 12.5, "resets_at": "2030-01-01T05:00:00Z"},
            "seven_day": {"utilization": 25.3, "resets_at": "2030-01-07T00:00:00Z"},
            "limits": [{
                "kind": "weekly_scoped",
                "scope": {"model": {"id": "claude-fable", "display_name": "Fable"}},
                "percent": 49,
                "percent_precise": 48.8,
                "resets_at": "2030-01-07T00:00:00Z",
            }],
        })

        self.assertEqual(result.five_hour.used_percent, 12.5)
        self.assertEqual(result.seven_day.used_percent, 25.3)
        self.assertEqual(len(result.model_limits), 1)
        model = result.model_limits[0]
        self.assertEqual((model.name, model.window.used_percent, model.window.resets_at, model.window_minutes),
                         ("Fable", 48.8, RESET, 10080))

    def test_uses_legacy_top_level_limit_without_duplicating_scoped_model(self):
        result = parse_claude_limits({
            "limits": [{
                "kind": "weekly_scoped",
                "scope": {"model": {"display_name": "Opus"}},
                "percent": 42,
                "resets_at": "2030-01-07T00:00:00Z",
            }],
            "seven_day_opus": {"utilization": 99, "resets_at": "2030-01-07T00:00:00Z"},
            "seven_day_sonnet": {"utilization": 17, "resets_at": "2030-01-07T00:00:00Z"},
        })

        self.assertEqual([(m.name, m.window.used_percent) for m in result.model_limits],
                         [("Opus", 42), ("Sonnet", 17)])

    def test_recent_disk_snapshot_avoids_repeated_oauth_request(self):
        snapshot = Path(tempfile.mkdtemp()) / "claude_oauth_usage.json"
        snapshot.write_text(json.dumps({
            "limits": [{
                "kind": "weekly_scoped",
                "scope": {"model": {"display_name": "Fable"}},
                "percent": 48.8,
                "resets_at": "2030-01-07T00:00:00Z",
            }],
        }), encoding="utf-8")
        usage._claude_live_cache = None
        usage._claude_live_retry_at = 0
        self.addCleanup(setattr, usage, "_claude_live_cache", None)
        self.addCleanup(setattr, usage, "_claude_live_retry_at", 0)

        with patch.object(usage, "CLAUDE_LIVE_STATUS", str(snapshot)), \
             patch("urllib.request.urlopen") as request:
            result = usage.claude_live()

        request.assert_not_called()
        self.assertEqual([(m.name, m.window.used_percent) for m in result.model_limits], [("Fable", 48.8)])


class CodexModelLimitTests(unittest.TestCase):
    def test_parses_additional_rate_limit_and_selects_tightest_window(self):
        result = parse_codex_limits({
            "rate_limit": {
                "primary_window": {
                    "used_percent": 4,
                    "reset_at": RESET.timestamp(),
                    "limit_window_seconds": 604800,
                },
                "secondary_window": {
                    "used_percent": 3,
                    "reset_at": RESET.timestamp(),
                    "limit_window_seconds": 18000,
                },
            },
            "additional_rate_limits": [{
                "limit_name": "Codex Spark",
                "metered_feature": "codex_other",
                "normal_model_slug": "gpt-5.3-codex-spark",
                "rate_limit": {
                    "primary_window": {
                        "used_percent": 25,
                        "reset_at": RESET.timestamp(),
                        "limit_window_seconds": 18000,
                    },
                    "secondary_window": {
                        "used_percent": 70,
                        "reset_at": RESET.timestamp(),
                        "limit_window_seconds": 604800,
                    },
                },
            }],
            "credits": {"has_credits": True, "unlimited": False, "balance": "12.50"},
        })

        self.assertEqual(result.primary.used_percent, 4)
        self.assertEqual(result.secondary.used_percent, 3)
        self.assertEqual(len(result.model_limits), 1)
        model = result.model_limits[0]
        self.assertEqual((model.name, model.window.used_percent, model.window.resets_at, model.window_minutes),
                         ("gpt-5.3-codex-spark", 70, RESET, 10080))
        self.assertEqual(result.credits, "12.50")


if __name__ == "__main__":
    unittest.main()
