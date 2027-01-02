from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "workflows" / "inspect-existing-longform-upload.yml"
SCRIPT = ROOT / "scripts" / "inspect_existing_longform_upload.py"


class ExistingLongformInspectorWorkflowTests(unittest.TestCase):
    def test_encrypted_channel_secrets_override_legacy_cache_before_inspection(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        cache_step = workflow.index("Restore existing channel-specific YouTube OAuth credentials")
        secret_step = workflow.index("Restore permanent encrypted YouTube OAuth secrets when configured")
        inspect_step = workflow.index("Read existing video status (no changes)")
        self.assertLess(cache_step, secret_step)
        self.assertLess(secret_step, inspect_step)
        self.assertIn("YOUTUBE_OAUTH_ASTRO_TOBBY_JSON: ${{ secrets.YOUTUBE_OAUTH_ASTRO_TOBBY_JSON }}", workflow)
        self.assertIn("YOUTUBE_OAUTH_DIJITOL_NOMAD_JSON: ${{ secrets.YOUTUBE_OAUTH_DIJITOL_NOMAD_JSON }}", workflow)
        self.assertIn("youtube_oauth_secret_storage.py --restore", workflow)
        self.assertNotIn("longform-global-visual-history", workflow)
        self.assertIn("group: youtube-longform-inspect-existing", workflow)

    def test_inspector_reports_metadata_processing_and_duplicate_state(self):
        script = SCRIPT.read_text(encoding="utf-8")
        for field in (
            "duplicate_job_ids",
            "description_present",
            "description_preview",
            "thumbnail_urls",
            "processing_complete",
            "title_matches_ledger",
        ):
            with self.subTest(field=field):
                self.assertIn(field, script)


if __name__ == "__main__":
    unittest.main(verbosity=2)
