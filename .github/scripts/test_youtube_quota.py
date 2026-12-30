from __future__ import annotations

import unittest
from datetime import datetime, timezone

from youtube_quota import (
    DAILY_QUOTA_UNITS,
    SHARED_UPLOAD_CAP,
    live_upload_budget_allows_dispatch,
    per_channel_daily_upload_units,
    planned_keys_for_today,
    quota_mode,
    shared_project_daily_upload_units,
    slot_allowed,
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
            "status": "scheduled",
        }
    return {"jobs": jobs}


class YoutubeQuotaTests(unittest.TestCase):
    def test_five_longform_plus_four_shorts_exceed_one_project(self):
        self.assertEqual(shared_project_daily_upload_units(), 14_400)
        self.assertGreater(shared_project_daily_upload_units(), DAILY_QUOTA_UNITS)
        self.assertEqual(SHARED_UPLOAD_CAP, 6)

    def test_unset_mode_defaults_to_shared(self):
        self.assertEqual(quota_mode({}), "shared")
        allowed, reason = live_upload_budget_allows_dispatch({})
        self.assertTrue(allowed)
        self.assertIn("shared quota mode", reason)

    def test_unset_mode_auto_detects_two_distinct_google_projects(self):
        import json
        env = {
            "YOUTUBE_OAUTH_ASTRO_TOBBY_JSON": json.dumps({
                "client_id": "100000000001-astro-client.apps.googleusercontent.com"
            }),
            "YOUTUBE_OAUTH_DIJITOL_NOMAD_JSON": json.dumps({
                "client_id": "200000000002-nomad-client.apps.googleusercontent.com"
            }),
        }
        self.assertEqual(quota_mode(env), "per_channel")
        allowed, reason = live_upload_budget_allows_dispatch(env)
        self.assertTrue(allowed)
        self.assertIn("per-channel", reason)

    def test_unset_mode_keeps_shared_for_distinct_clients_in_same_project(self):
        import json
        env = {
            "YOUTUBE_OAUTH_ASTRO_TOBBY_JSON": json.dumps({
                "client_id": "100000000001-astro-client.apps.googleusercontent.com"
            }),
            "YOUTUBE_OAUTH_DIJITOL_NOMAD_JSON": json.dumps({
                "client_id": "100000000001-nomad-client.apps.googleusercontent.com"
            }),
        }
        self.assertEqual(quota_mode(env), "shared")

    def test_unset_mode_keeps_shared_when_oauth_project_identity_is_unparseable(self):
        import json
        env = {
            "YOUTUBE_OAUTH_ASTRO_TOBBY_JSON": json.dumps({"client_id": "unparseable-client"}),
            "YOUTUBE_OAUTH_DIJITOL_NOMAD_JSON": json.dumps({"client_id": "another-client"}),
        }
        self.assertEqual(quota_mode(env), "shared")

    def test_explicit_quota_mode_overrides_auto_detection(self):
        import json
        env = {
            "YOUTUBE_QUOTA_MODE": "shared",
            "YOUTUBE_OAUTH_ASTRO_TOBBY_JSON": json.dumps({
                "client_id": "100000000001-astro-client.apps.googleusercontent.com"
            }),
            "YOUTUBE_OAUTH_DIJITOL_NOMAD_JSON": json.dumps({
                "client_id": "200000000002-nomad-client.apps.googleusercontent.com"
            }),
        }
        self.assertEqual(quota_mode(env), "shared")

    def test_explicit_per_channel_mode_is_rejected_for_same_google_project(self):
        import json
        env = {
            "YOUTUBE_QUOTA_MODE": "per_channel",
            "YOUTUBE_OAUTH_ASTRO_TOBBY_JSON": json.dumps({
                "client_id": "100000000001-astro-client.apps.googleusercontent.com"
            }),
            "YOUTUBE_OAUTH_DIJITOL_NOMAD_JSON": json.dumps({
                "client_id": "100000000001-nomad-client.apps.googleusercontent.com"
            }),
        }
        self.assertEqual(quota_mode(env), "shared")

    def test_shared_mode_keeps_existing_longform_slots_first(self):
        planned = planned_keys_for_today({}, {"jobs": {}}, {"slots": {}}, NOW)
        self.assertEqual(
            planned,
            [
                "longform:astrotobby:10:00",
                "longform:digital_nomad:12:00",
                "longform:astrotobby:15:00",
                "longform:digital_nomad:18:00",
                "shorts:astrotobby:first",
                "shorts:digital_nomad:first",
            ],
        )
        for channel, slot in (
            ("astrotobby", "10:00"),
            ("digital_nomad", "12:00"),
            ("astrotobby", "15:00"),
            ("digital_nomad", "18:00"),
        ):
            allowed, reason = slot_allowed(
                "longform", channel, slot, {}, {"jobs": {}}, {"slots": {}}, NOW
            )
            self.assertTrue(allowed, reason)

    def test_shared_mode_defers_fifth_longform_to_protect_one_short_per_channel(self):
        allowed, reason = slot_allowed(
            "longform", "astrotobby", "20:00", {}, {"jobs": {}}, {"slots": {}}, NOW
        )
        self.assertFalse(allowed)
        self.assertIn("skipped for quota", reason)

    def test_shared_mode_counts_uploads_already_made_today(self):
        ledger = longform_uploads(
            ("astrotobby", "10:00"),
            ("digital_nomad", "12:00"),
            ("astrotobby", "15:00"),
            ("digital_nomad", "18:00"),
        )
        allowed, _ = slot_allowed(
            "shorts", "astrotobby", "first", {}, ledger, {"slots": {}}, NOW
        )
        self.assertTrue(allowed)
        allowed, reason = slot_allowed(
            "longform", "astrotobby", "20:00", {}, ledger, {"slots": {}}, NOW
        )
        self.assertFalse(allowed)
        self.assertIn("skipped for quota", reason)

    def test_per_channel_mode_unlocks_fifth_longform_and_second_shorts(self):
        env = {"YOUTUBE_QUOTA_MODE": "per_channel"}
        allowed, reason = slot_allowed(
            "longform", "astrotobby", "20:00", env, {"jobs": {}}, {"slots": {}}, NOW
        )
        self.assertTrue(allowed, reason)
        allowed, reason = slot_allowed(
            "shorts", "digital_nomad", "second", env, {"jobs": {}}, {"slots": {}}, NOW
        )
        self.assertTrue(allowed, reason)
        units = per_channel_daily_upload_units()
        self.assertLessEqual(units["astrotobby"], DAILY_QUOTA_UNITS)
        self.assertLessEqual(units["digital_nomad"], DAILY_QUOTA_UNITS)

    def test_custom_priority_is_honored(self):
        env = {"YOUTUBE_QUOTA_PRIORITY": "longform:astrotobby:20:00,shorts:astrotobby:first"}
        planned = planned_keys_for_today(env, {"jobs": {}}, {"slots": {}}, NOW)
        self.assertEqual(planned[0], "longform:astrotobby:20:00")


if __name__ == "__main__":
    unittest.main()
