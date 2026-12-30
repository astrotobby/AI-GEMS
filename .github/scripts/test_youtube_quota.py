from __future__ import annotations

import unittest

from youtube_quota import (
    DAILY_QUOTA_UNITS,
    live_upload_budget_allows_dispatch,
    per_channel_daily_upload_units,
    shared_project_daily_upload_units,
)


class YoutubeQuotaTests(unittest.TestCase):
    def test_five_longform_plus_four_shorts_exceed_one_project(self):
        self.assertEqual(shared_project_daily_upload_units(), 14_400)
        self.assertGreater(shared_project_daily_upload_units(), DAILY_QUOTA_UNITS)

    def test_per_channel_split_fits_default_quota(self):
        units = per_channel_daily_upload_units()
        self.assertEqual(units["astrotobby"], 8_000)
        self.assertEqual(units["digital_nomad"], 6_400)
        self.assertLessEqual(units["astrotobby"], DAILY_QUOTA_UNITS)
        self.assertLessEqual(units["digital_nomad"], DAILY_QUOTA_UNITS)

    def test_unset_or_shared_mode_fails_closed(self):
        allowed, reason = live_upload_budget_allows_dispatch({})
        self.assertFalse(allowed)
        self.assertIn("YOUTUBE_QUOTA_MODE is unset", reason)
        allowed, reason = live_upload_budget_allows_dispatch({"YOUTUBE_QUOTA_MODE": "shared"})
        self.assertFalse(allowed)
        self.assertIn("shared YouTube project quota cannot fit", reason)

    def test_per_channel_mode_allows_dispatch(self):
        allowed, reason = live_upload_budget_allows_dispatch({"YOUTUBE_QUOTA_MODE": "per_channel"})
        self.assertTrue(allowed)
        self.assertIn("per-channel quota mode fits", reason)


if __name__ == "__main__":
    unittest.main()
