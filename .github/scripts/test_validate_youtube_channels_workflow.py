from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "workflows" / "validate-youtube-channels.yml"


class ValidateYouTubeChannelsWorkflowTests(unittest.TestCase):
    def test_durable_encrypted_secrets_override_legacy_cache_before_validation(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        cache_step = workflow.index("Restore YouTube OAuth token/client cache")
        secret_step = workflow.index("Restore permanent encrypted YouTube OAuth secrets when configured")
        validate_step = workflow.index("Verify both channel credentials (read-only)")
        self.assertLess(cache_step, secret_step)
        self.assertLess(secret_step, validate_step)
        self.assertIn("YOUTUBE_OAUTH_ASTRO_TOBBY_JSON: ${{ secrets.YOUTUBE_OAUTH_ASTRO_TOBBY_JSON }}", workflow)
        self.assertIn("YOUTUBE_OAUTH_DIJITOL_NOMAD_JSON: ${{ secrets.YOUTUBE_OAUTH_DIJITOL_NOMAD_JSON }}", workflow)
        self.assertIn("youtube_oauth_secret_storage.py --restore", workflow)
        source = (ROOT.parent / "whop-clipper" / "validate_youtube_channels.py").read_text(encoding="utf-8")
        self.assertIn("publish._yt_working_creds(target)", source)
        self.assertIn("issues: write", workflow)
        self.assertIn("report_youtube_oauth_health.py", workflow)


if __name__ == "__main__":
    unittest.main(verbosity=2)
