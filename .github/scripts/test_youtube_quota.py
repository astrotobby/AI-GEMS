from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from youtube_quota import (
    DAILY_QUOTA_UNITS,
    DEFAULT_PRIORITY,
    SEARCH_LIST_CALLS_PER_PROJECT_PER_DAY,
    SHARED_UPLOAD_CAP,
    VIDEO_UPLOADS_PER_PROJECT_PER_DAY,
    VIDEO_UPLOADS_PER_PROJECT_PER_MINUTE,
    live_upload_budget_allows_dispatch,
    per_channel_daily_upload_units,
    planned_keys_for_today,
    quota_mode,
    shared_project_daily_upload_units,
    slot_allowed,
    upload_units,
    uploads_today_count,
)


NOW = datetime(2026, 12, 30, 18, 0, tzinfo=timezone.utc)


def longform_uploads(*pairs):
    jobs = {}
    for channel, slot in pairs:
        jobs[f"20261230_{channel}_{slot.replace(':', '')}"] = {
            "channel": channel,
            "slot": slot,
            "video_id": f"{channel}-{slot}",
            "upload_started_at": "2026-12-30T16:00:00+00:00",
            "upload_response_received_at": "2026-12-30T16:00:02+00:00",
            "status": "scheduled",
        }
    return {"jobs": jobs}


def upload_ledger(count: int):
    """Build an accepted-upload ledger with distinct video IDs for quota tests."""
    jobs = {}
    for index in range(count):
        channel = "astrotobby" if index % 2 == 0 else "digital_nomad"
        jobs[f"20261230_upload_{index:03d}"] = {
            "channel": channel,
            "slot": f"previous-{index:03d}",
            "video_id": f"youtube-video-{index:03d}",
            "upload_started_at": "2026-12-30T16:00:00+00:00",
            "upload_response_received_at": "2026-12-30T16:00:02+00:00",
            "status": "scheduled",
        }
    return {"jobs": jobs}


class YoutubeQuotaTests(unittest.TestCase):
    def test_five_longform_plus_four_shorts_fit_one_shared_project(self):
        self.assertEqual(upload_units(9), 9)
        self.assertEqual(shared_project_daily_upload_units(), 9)
        self.assertLess(shared_project_daily_upload_units(), VIDEO_UPLOADS_PER_PROJECT_PER_DAY)
        self.assertEqual(VIDEO_UPLOADS_PER_PROJECT_PER_DAY, 100)
        self.assertEqual(VIDEO_UPLOADS_PER_PROJECT_PER_MINUTE, 100)
        self.assertEqual(SHARED_UPLOAD_CAP, 100)
        self.assertEqual(len(DEFAULT_PRIORITY), 9)

    def test_general_and_search_buckets_are_separate_from_video_upload_bucket(self):
        self.assertEqual(DAILY_QUOTA_UNITS, 10_000)
        self.assertEqual(SEARCH_LIST_CALLS_PER_PROJECT_PER_DAY, 100)
        self.assertEqual(upload_units(1), 1)
        self.assertEqual(SHARED_UPLOAD_CAP, VIDEO_UPLOADS_PER_PROJECT_PER_DAY)

    def test_unset_mode_defaults_to_shared_and_exposes_full_daily_upload_allowance(self):
        self.assertEqual(quota_mode({}), "shared")
        # Isolate the helper from the repository's live publication ledgers.
        with patch("youtube_quota.remaining_upload_slots", return_value=100):
            allowed, reason = live_upload_budget_allows_dispatch({})
        self.assertTrue(allowed)
        self.assertIn("100 uploads/day", reason)
        self.assertIn("100 daily upload(s) remain", reason)

    def test_shared_mode_plans_all_nine_daily_slots_in_priority_order(self):
        planned = planned_keys_for_today({}, {"jobs": {}}, {"slots": {}}, NOW)
        self.assertEqual(planned, list(DEFAULT_PRIORITY))
        self.assertEqual(len(planned), 9)

        slot_specs = [
            ("longform", "astrotobby", "10:00"),
            ("longform", "digital_nomad", "12:00"),
            ("longform", "astrotobby", "15:00"),
            ("longform", "digital_nomad", "18:00"),
            ("shorts", "astrotobby", "first"),
            ("shorts", "digital_nomad", "first"),
            ("longform", "astrotobby", "20:00"),
            ("shorts", "astrotobby", "second"),
            ("shorts", "digital_nomad", "second"),
        ]
        for kind, channel, slot in slot_specs:
            allowed, reason = slot_allowed(
                kind, channel, slot, {}, {"jobs": {}}, {"slots": {}}, NOW
            )
            self.assertTrue(allowed, reason)

    def test_shared_mode_counts_successful_uploads_and_allows_remaining_daily_slots(self):
        ledger = longform_uploads(
            ("astrotobby", "10:00"),
            ("digital_nomad", "12:00"),
            ("astrotobby", "15:00"),
            ("digital_nomad", "18:00"),
        )
        self.assertEqual(uploads_today_count(None, ledger, {"slots": {}}, NOW), 4)
        allowed, reason = slot_allowed(
            "shorts", "astrotobby", "first", {}, ledger, {"slots": {}}, NOW
        )
        self.assertTrue(allowed, reason)
        allowed, reason = slot_allowed(
            "longform", "astrotobby", "20:00", {}, ledger, {"slots": {}}, NOW
        )
        self.assertTrue(allowed, reason)

    def test_duplicate_ledger_references_to_same_video_id_only_consume_one_upload(self):
        longform = {
            "jobs": {
                "longform-slot": {
                    "channel": "astrotobby",
                    "slot": "10:00",
                    "video_id": "same-video-id",
                    "upload_response_received_at": "2026-12-30T16:00:02+00:00",
                }
            }
        }
        shorts = {
            "slots": {
                "astrotobby:first": {
                    "short_video_id": "same-video-id",
                    "uploaded_at": "2026-12-30T16:00:02+00:00",
                }
            }
        }
        self.assertEqual(uploads_today_count(None, longform, shorts, NOW), 1)
        self.assertEqual(uploads_today_count("astrotobby", longform, shorts, NOW), 1)

    def test_100th_upload_fits_and_101st_upload_is_blocked(self):
        ledger_99 = upload_ledger(99)
        self.assertEqual(uploads_today_count(None, ledger_99, {"slots": {}}, NOW), 99)
        allowed, reason = slot_allowed(
            "shorts", "digital_nomad", "second", {}, ledger_99, {"slots": {}}, NOW
        )
        self.assertTrue(allowed, reason)

        ledger_100 = upload_ledger(100)
        self.assertEqual(uploads_today_count(None, ledger_100, {"slots": {}}, NOW), 100)
        self.assertEqual(
            0,
            # At the dedicated project daily cap, no additional insert is dispatched.
            100 - uploads_today_count(None, ledger_100, {"slots": {}}, NOW),
        )
        allowed, reason = slot_allowed(
            "shorts", "digital_nomad", "second", {}, ledger_100, {"slots": {}}, NOW
        )
        self.assertFalse(allowed)
        self.assertIn("daily upload budget is exhausted", reason)

    def test_per_channel_mode_preserves_channel_daily_targets(self):
        env = {"YOUTUBE_QUOTA_MODE": "per_channel"}
        allowed, reason = slot_allowed(
            "longform", "astrotobby", "20:00", env, {"jobs": {}}, {"slots": {}}, NOW
        )
        self.assertTrue(allowed, reason)
        allowed, reason = slot_allowed(
            "shorts", "digital_nomad", "second", env, {"jobs": {}}, {"slots": {}}, NOW
        )
        self.assertTrue(allowed, reason)
        targets = per_channel_daily_upload_units()
        self.assertEqual(targets, {"astrotobby": 5, "digital_nomad": 4})
        self.assertEqual(sum(targets.values()), 9)

    def test_custom_priority_is_honored(self):
        env = {"YOUTUBE_QUOTA_PRIORITY": "longform:astrotobby:20:00,shorts:astrotobby:first"}
        planned = planned_keys_for_today(env, {"jobs": {}}, {"slots": {}}, NOW)
        self.assertEqual(
            planned,
            ["longform:astrotobby:20:00", "shorts:astrotobby:first"],
        )

    def test_pacific_midnight_remains_the_quota_reset_boundary(self):
        before_reset = datetime(2026, 12, 31, 7, 59, tzinfo=timezone.utc)
        after_reset = datetime(2026, 12, 31, 8, 1, tzinfo=timezone.utc)
        from youtube_quota import quota_day

        self.assertNotEqual(quota_day(before_reset), quota_day(after_reset))


if __name__ == "__main__":
    unittest.main()
