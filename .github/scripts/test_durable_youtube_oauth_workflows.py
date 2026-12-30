#!/usr/bin/env python3
"""Workflows that refresh YouTube tokens restore durable OAuth secrets."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / "workflows"
RESTORE = "Restore permanent encrypted YouTube OAuth secrets when configured"
SECRET_ASTRO = "YOUTUBE_OAUTH_ASTRO_TOBBY_JSON: ${{ secrets.YOUTUBE_OAUTH_ASTRO_TOBBY_JSON }}"
SECRET_NOMAD = "YOUTUBE_OAUTH_DIJITOL_NOMAD_JSON: ${{ secrets.YOUTUBE_OAUTH_DIJITOL_NOMAD_JSON }}"
RESTORE_CMD = "youtube_oauth_secret_storage.py --restore"

REQUIRED = (
    "whop-clipper.yml",
    "clean-youtube-descriptions.yml",
    "publish-quality-check-now.yml",
    "reconcile-existing-longform-upload.yml",
    "recover-dijitol-nomad-upload.yml",
    "repair-astro-tobby-thumbnail.yml",
    "validate-youtube-channels.yml",
)


class DurableYoutubeOAuthWorkflowTests(unittest.TestCase):
    def test_listed_workflows_restore_encrypted_channel_secrets(self):
        for name in REQUIRED:
            with self.subTest(workflow=name):
                text = (WORKFLOWS / name).read_text(encoding="utf-8")
                self.assertIn(RESTORE, text)
                self.assertIn(SECRET_ASTRO, text)
                self.assertIn(SECRET_NOMAD, text)
                self.assertIn(RESTORE_CMD, text)

    def test_quality_pair_publisher_reuses_longform_restore(self):
        caller = (WORKFLOWS / "publish-two-quality-videos-now.yml").read_text(encoding="utf-8")
        callee = (WORKFLOWS / "longform-youtube.yml").read_text(encoding="utf-8")
        self.assertIn("./.github/workflows/longform-youtube.yml", caller)
        self.assertIn("secrets: inherit", caller)
        self.assertIn(RESTORE, caller)
        self.assertIn(RESTORE, callee)
        self.assertIn(RESTORE_CMD, callee)
        self.assertIn(SECRET_ASTRO, callee)
        self.assertIn(SECRET_NOMAD, callee)

    def test_validate_workflow_alerts_on_oauth_health(self):
        text = (WORKFLOWS / "validate-youtube-channels.yml").read_text(encoding="utf-8")
        self.assertIn("issues: write", text)
        self.assertIn("report_youtube_oauth_health.py", text)
        self.assertIn("YOUTUBE_SECRETS_MIGRATION_TOKEN: ${{ secrets.YOUTUBE_SECRETS_MIGRATION_TOKEN }}", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
