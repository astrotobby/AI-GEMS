#!/usr/bin/env python3
"""Offline tests for safe per-project YouTube upload quota detection."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import detect_youtube_quota_mode as detector


ASTRO = "123456789012-astroclient.apps.googleusercontent.com"
NOMAD = "987654321098-nomadclient.apps.googleusercontent.com"


class DetectYoutubeQuotaModeTests(unittest.TestCase):
    def test_distinct_google_project_numbers_unlock_per_channel_mode(self):
        self.assertEqual(
            detector.select_quota_mode(ASTRO, NOMAD),
            ("per_channel", "two distinct Google Cloud project numbers verified"),
        )

    def test_same_google_project_stays_on_shared_quota(self):
        another_client_same_project = "123456789012-another.apps.googleusercontent.com"
        mode, reason = detector.select_quota_mode(ASTRO, another_client_same_project)
        self.assertEqual(mode, "shared")
        self.assertIn("same Google Cloud project", reason)

    def test_unrecognised_or_missing_project_ids_stay_shared(self):
        self.assertEqual(detector.select_quota_mode("legacy.apps.googleusercontent.com", NOMAD)[0], "shared")
        self.assertEqual(detector.select_quota_mode(ASTRO, None)[0], "shared")

    def test_explicit_shared_mode_is_respected_even_for_distinct_projects(self):
        self.assertEqual(detector.select_quota_mode(ASTRO, NOMAD, "shared")[0], "shared")

    def test_explicit_per_channel_does_not_bypass_project_verification(self):
        self.assertEqual(detector.select_quota_mode(ASTRO, ASTRO, "per_channel")[0], "shared")

    def test_reads_restored_oauth_files_without_logging_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            token_dir = Path(directory)
            (token_dir / "ASTRO_TOBBY.json").write_text(json.dumps({"client_id": ASTRO}), encoding="utf-8")
            (token_dir / "DIJITOL_NOMAD.json").write_text(json.dumps({"client_id": NOMAD}), encoding="utf-8")
            self.assertEqual(
                detector.detect_from_token_files(token_dir),
                ("per_channel", "two distinct Google Cloud project numbers verified"),
            )

    def test_workflows_do_not_override_detected_quota_mode(self):
        root = Path(__file__).resolve().parents[2]
        source_shorts = (root / ".github" / "workflows" / "source-shorts.yml").read_text(encoding="utf-8")
        recovery = (root / ".github" / "workflows" / "longform-scheduler-recovery.yml").read_text(encoding="utf-8")
        explicit_override = "YOUTUBE_QUOTA_MODE: ${{ vars.YOUTUBE_QUOTA_MODE }}"
        self.assertNotIn(explicit_override, source_shorts)
        self.assertNotIn(explicit_override, recovery)
        self.assertLess(source_shorts.index("Select quota mode from verified Google Cloud OAuth projects"),
                        source_shorts.index("Run source selection, transcript-based clip extraction, rendering and upload"))
        self.assertLess(recovery.index("Select upload quota mode from verified Google Cloud OAuth projects"),
                        recovery.index("Recover one missing publication slot"))

    def test_longform_workflow_does_not_override_detected_quota_mode(self):
        root = Path(__file__).resolve().parents[2]
        longform = (root / ".github" / "workflows" / "longform-youtube.yml").read_text(encoding="utf-8")
        explicit_override = "YOUTUBE_QUOTA_MODE: ${{ vars.YOUTUBE_QUOTA_MODE }}"
        self.assertNotIn(explicit_override, longform)

    def test_github_env_output_contains_only_selected_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            token_dir = Path(directory)
            (token_dir / "ASTRO_TOBBY.json").write_text(json.dumps({"client_id": ASTRO}), encoding="utf-8")
            (token_dir / "DIJITOL_NOMAD.json").write_text(json.dumps({"client_id": NOMAD}), encoding="utf-8")
            env_file = token_dir / "github-env"
            with patch.object(detector, "TOKEN_DIR", token_dir), patch.dict(
                "os.environ", {"GITHUB_ENV": str(env_file), "YOUTUBE_QUOTA_MODE": ""}, clear=False
            ):
                self.assertEqual(detector.main(["--write-github-env"]), 0)
            self.assertEqual(env_file.read_text(encoding="utf-8"), "YOUTUBE_QUOTA_MODE=per_channel\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
