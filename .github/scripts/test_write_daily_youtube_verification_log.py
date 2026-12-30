from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import write_daily_youtube_verification_log as daily


class DailyYoutubeVerificationLogTests(unittest.TestCase):
    def test_scheduled_ledger_status_is_not_published_without_api_public(self):
        jobs = {
            "20261230_astrotobby_1500": {
                "status": "scheduled",
                "video_id": "3gbqJawsB1o",
                "media": {"duration_seconds": 695.52},
            }
        }
        with patch.object(daily, "load_json", side_effect=lambda path: {"jobs": jobs} if "longform" in str(path) else {"slots": {}}):
            payload = daily.build_log("2026-12-30", api_rows={})
        row = next(item for item in payload["slots"] if item["job_id"] == "20261230_astrotobby_1500")
        self.assertEqual(row["publication_state"], "uploaded_unverified")
        self.assertFalse(row["published"])
        self.assertEqual(row["duration_seconds"], 695.52)

    def test_public_api_row_marks_slot_published(self):
        jobs = {
            "20261230_astrotobby_1000": {
                "status": "scheduled",
                "video_id": "INdJ54jfius",
                "media": {"duration_seconds": 651.42},
            }
        }
        api_rows = {
            "INdJ54jfius": {
                "privacy": "public",
                "duration_seconds": 651.42,
                "channel_id": daily.CHANNELS["astrotobby"]["channel_id"],
            }
        }
        with patch.object(daily, "load_json", side_effect=lambda path: {"jobs": jobs} if "longform" in str(path) else {"slots": {}}):
            payload = daily.build_log("2026-12-30", api_rows=api_rows)
        row = next(item for item in payload["slots"] if item["job_id"] == "20261230_astrotobby_1000")
        self.assertTrue(row["published"])
        self.assertEqual(row["visibility"], "public")

    def test_quota_deferred_slot_is_reported_as_skipped_quota(self):
        jobs = {
            "20261230_astrotobby_2000": {
                "status": "quota_deferred",
                "quota_deferred": True,
                "quota_reason": "skipped for quota",
            }
        }
        with patch.object(daily, "load_json", side_effect=lambda path: {"jobs": jobs} if "longform" in str(path) else {"slots": {}}):
            payload = daily.build_log("2026-12-30", api_rows={})
        row = next(item for item in payload["slots"] if item["job_id"] == "20261230_astrotobby_2000")
        self.assertEqual(row["publication_state"], "skipped_quota")
        self.assertFalse(row["published"])

    def test_write_outputs_creates_json_and_markdown(self):
        payload = {
            "date": "2026-12-30",
            "slots": [{
                "slot": "10:00",
                "channel": "astrotobby",
                "video_id": "abc",
                "duration_seconds": 540,
                "visibility": "public",
                "publication_state": "published",
                "shorts_ids": ["s1", "s2"],
            }],
        }
        with tempfile.TemporaryDirectory() as directory:
            json_path, md_path = daily.write_outputs(payload, Path(directory))
            self.assertTrue(json_path.is_file())
            self.assertIn("Scheduler recovery success is not publication.", md_path.read_text(encoding="utf-8"))
            self.assertEqual(json.loads(json_path.read_text(encoding="utf-8"))["date"], "2026-12-30")


if __name__ == "__main__":
    unittest.main()
