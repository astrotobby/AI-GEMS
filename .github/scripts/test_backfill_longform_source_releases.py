#!/usr/bin/env python3
"""Offline tests for migrating retained long-form originals into source releases."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import backfill_longform_source_releases as backfill


class BackfillLongformSourceReleaseTests(unittest.TestCase):
    def test_large_source_is_split_below_the_github_release_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "video_16x9.mp4"
            original = bytes(range(256)) * 8
            video.write_bytes(original)
            assets = backfill.prepare_source_assets(video, root / "chunks", chunk_bytes=400)
            self.assertGreater(len(assets), 1)
            self.assertEqual(b"".join(item.read_bytes() for item in assets), original)
            self.assertTrue(all(item.stat().st_size <= 400 for item in assets))

    def test_existing_source_release_is_left_unchanged(self):
        jobs = {
            "20261222_astrotobby_1600": {
                "status": "scheduled",
                "channel": "astrotobby",
                "video_id": "fUff6vBZf2A",
            }
        }
        with patch.object(backfill, "load_jobs", return_value=jobs), \
             patch.object(backfill, "release_exists", return_value=True) as exists, \
             patch.object(backfill, "download_social_video") as social, \
             patch.object(backfill, "create_source_release") as create:
            self.assertEqual(backfill.main(), 0)
        exists.assert_called_once_with("longform-source-20261222_astrotobby_1600")
        social.assert_not_called()
        create.assert_not_called()

    def test_social_handoff_original_is_promoted_to_a_permanent_source_release(self):
        jobs = {
            "20261222_astrotobby_1600": {
                "status": "scheduled",
                "channel": "astrotobby",
                "video_id": "fUff6vBZf2A",
            }
        }
        created = []

        def fake_download(job_id, destination):
            destination.mkdir(parents=True, exist_ok=True)
            video = destination / "video_16x9.mp4"
            video.write_bytes(b"x" * 1_000_001)
            return video

        def fake_create(job_id, job, video_path):
            created.append((job_id, job["video_id"], video_path.stat().st_size))

        with patch.object(backfill, "load_jobs", return_value=jobs), \
             patch.object(backfill, "release_exists", return_value=False), \
             patch.object(backfill, "download_social_video", side_effect=fake_download), \
             patch.object(backfill, "download_artifact_video", return_value=None), \
             patch.object(backfill, "create_source_release", side_effect=fake_create):
            self.assertEqual(backfill.main(), 0)
        self.assertEqual(created, [("20261222_astrotobby_1600", "fUff6vBZf2A", 1_000_001)])

    def test_missing_originals_are_reported_without_inventing_media(self):
        jobs = {
            "20261202_astrotobby_1500": {
                "status": "published",
                "channel": "astrotobby",
                "video_id": "y0iDxn04VVE",
            }
        }
        with patch.object(backfill, "load_jobs", return_value=jobs), \
             patch.object(backfill, "release_exists", return_value=False), \
             patch.object(backfill, "download_social_video", return_value=None), \
             patch.object(backfill, "download_artifact_video", return_value=None), \
             patch.object(backfill, "create_source_release") as create:
            self.assertEqual(backfill.main(), 0)
        create.assert_not_called()

    def test_failed_jobs_are_ignored(self):
        jobs = {
            "failed-job": {
                "status": "failed",
                "channel": "digital_nomad",
                "video_id": "abc",
            }
        }
        with patch.object(backfill, "load_jobs", return_value=jobs), \
             patch.object(backfill, "release_exists") as exists:
            self.assertEqual(backfill.main(), 0)
        exists.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
