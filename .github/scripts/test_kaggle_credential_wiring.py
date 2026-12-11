#!/usr/bin/env python3
"""Static guards for the production long-form Kaggle credential pool."""
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "longform-youtube.yml"
RENDERER = ROOT / "astro-blog" / "scripts" / "longform_pipeline.py"
KAGGLE_RUNNER = ROOT / "astro-blog" / "scripts" / "musetalk_kaggle_batch.py"


class KaggleCredentialWiringTests(unittest.TestCase):
    def test_production_workflow_maps_all_twelve_token_username_pairs(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        for slot in range(1, 13):
            token = "KAGGLE_API_TOKEN" if slot == 1 else f"KAGGLE_API_TOKEN_{slot}"
            username = "KAGGLE_USERNAME" if slot == 1 else f"KAGGLE_USERNAME_{slot}"
            token_mapping = f"{token}: $" + "{{ secrets." + token + " }}"
            if slot >= 7:
                # Older account secrets were saved with USER_NAME rather than USERNAME.
                username_mapping = (
                    f"{username}: $" + "{{ secrets." + username
                    + " || secrets.KAGGLE_USER_NAME_" + str(slot) + " }}"
                )
            else:
                username_mapping = f"{username}: $" + "{{ secrets." + username + " }}"
            self.assertIn(token_mapping, workflow, f"Missing token mapping for slot {slot}")
            self.assertIn(username_mapping, workflow, f"Missing username mapping for slot {slot}")

    def test_workflow_prioritizes_owner_confirmed_verified_kaggle_username(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("KAGGLE_PREFERRED_USERNAME: tobbygee", workflow)
        self.assertNotIn("vars.KAGGLE_PREFERRED_USERNAME", workflow)
        self.assertIn("preferred_slots", workflow)
        self.assertIn("Owner-confirmed verified Kaggle account matched credential slot", workflow)
        renderer = KAGGLE_RUNNER.read_text(encoding="utf-8")
        self.assertIn('os.environ.get("KAGGLE_PREFERRED_USERNAME", "")', renderer)

    def test_workflow_preflight_counts_the_full_twelve_profile_pool(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("for slot in range(1, 13):", workflow)

    def test_kaggle_batch_runner_checks_the_full_twelve_profile_pool(self):
        runner = KAGGLE_RUNNER.read_text(encoding="utf-8")
        self.assertIn("for slot in range(1, 13):", runner)
        self.assertIn("KAGGLE_API_TOKEN_{slot}", runner)
        self.assertIn("KAGGLE_USERNAME_{slot}", runner)


if __name__ == "__main__":
    unittest.main(verbosity=2)
