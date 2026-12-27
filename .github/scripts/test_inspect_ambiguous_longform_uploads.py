"""Unit tests for the read-only ambiguous YouTube upload inspector."""

from __future__ import annotations

import unittest

try:
    from inspect_ambiguous_longform_uploads import (
        ROOT, configure_token_directory, parse_job_ids, summarize_private_video
    )
except ModuleNotFoundError as exc:  # optional dev dependency
    raise unittest.SkipTest(
        f"google-api-python-client not installed ({exc}); pip install -r requirements-dev.txt"
    ) from exc


class AmbiguousUploadInspectorTests(unittest.TestCase):
    def setUp(self):
        self.video = {
            "id": "AbCdEfGhI12",
            "snippet": {
                "title": "A verified long-form title",
                "channelId": "CHANNEL12345",
                "publishedAt": "2026-11-23T11:56:30Z",
                "thumbnails": {"high": {"url": "https://example.invalid/thumb.jpg"}},
            },
            "status": {
                "privacyStatus": "private",
                "uploadStatus": "processed",
            },
            "processingDetails": {"processingStatus": "succeeded"},
            "contentDetails": {"duration": "PT12M34S"},
        }

    def test_configures_production_token_directory_from_repository_root(self):
        from clipper import publish
        previous = publish.TOKEN_DIR
        try:
            configured = configure_token_directory()
            self.assertEqual(configured, ROOT / "whop-clipper" / "work" / "yt_tokens")
            self.assertEqual(publish.TOKEN_DIR, configured)
        finally:
            publish.TOKEN_DIR = previous

    def test_returns_only_verified_private_video_metadata(self):
        result = summarize_private_video(
            "20261124_astrotobby_1000",
            "astrotobby",
            "A verified long-form title",
            "CHANNEL12345",
            "AbCdEfGhI12",
            self.video,
        )
        self.assertEqual(result["video_id"], "AbCdEfGhI12")
        self.assertEqual(result["channel"], "Astro Tobby")
        self.assertEqual(result["privacy_status"], "private")
        self.assertEqual(result["upload_status"], "processed")
        self.assertEqual(result["processing_status"], "succeeded")
        self.assertEqual(result["duration"], "PT12M34S")
        self.assertEqual(result["inspection"], "read_only_private_candidate")

    def test_rejects_wrong_channel(self):
        video = {**self.video, "snippet": {**self.video["snippet"], "channelId": "OTHER123456"}}
        with self.assertRaisesRegex(RuntimeError, "different YouTube channel"):
            summarize_private_video(
                "job", "astrotobby", "A verified long-form title",
                "CHANNEL12345", "AbCdEfGhI12", video
            )

    def test_rejects_wrong_title(self):
        video = {**self.video, "snippet": {**self.video["snippet"], "title": "Different title"}}
        with self.assertRaisesRegex(RuntimeError, "does not match the ledger title"):
            summarize_private_video(
                "job", "astrotobby", "A verified long-form title",
                "CHANNEL12345", "AbCdEfGhI12", video
            )

    def test_rejects_non_private_video(self):
        video = {**self.video, "status": {**self.video["status"], "privacyStatus": "public"}}
        with self.assertRaisesRegex(RuntimeError, "accepts private candidates only"):
            summarize_private_video(
                "job", "astrotobby", "A verified long-form title",
                "CHANNEL12345", "AbCdEfGhI12", video
            )

    def test_rejects_video_id_mismatch(self):
        with self.assertRaisesRegex(RuntimeError, "different video ID"):
            summarize_private_video(
                "job", "astrotobby", "A verified long-form title",
                "CHANNEL12345", "DifferentID12", self.video
            )

    def test_parses_exact_job_ids_and_rejects_duplicates_or_invalid_input(self):
        self.assertEqual(
            parse_job_ids("20261124_astrotobby_1000,20261124_digital_nomad_1200"),
            ["20261124_astrotobby_1000", "20261124_digital_nomad_1200"],
        )
        for raw in ("", "bad-id", "20261124_astrotobby_1000,20261124_astrotobby_1000"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_job_ids(raw)


if __name__ == "__main__":
    unittest.main()
