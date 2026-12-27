#!/usr/bin/env python3
"""Regression guards for the zero-GPU long-form production path.

Set ASTRO_BLOG_ROOT when testing against a separately checked-out renderer.
The production workflow creates that checkout at ROOT/astro-blog by default.
"""
from pathlib import Path
import json
import os
import unittest


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "longform-youtube.yml"
ASTRO_BLOG_ROOT = Path(os.environ.get("ASTRO_BLOG_ROOT", str(ROOT / "astro-blog")))
PIPELINE = ASTRO_BLOG_ROOT / "scripts" / "longform_pipeline.py"
OPENCODE_CONFIG = ROOT / "whop-clipper" / "opencode.json"


class LongformNoGpuPolicyTests(unittest.TestCase):
    def test_workflow_has_no_external_gpu_or_lipsync_credentials(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        for forbidden in (
            "KAGGLE_API_TOKEN",
            "KAGGLE_GPU_QUARANTINE",
            "MUSE_TALK_GPU_QUOTA_RESET_AT",
            "MuseTalk",
            "musetalk",
            "SYNC_LABS_API_KEY",
            "AGNES_API_KEY",
        ):
            self.assertNotIn(forbidden, workflow, f"Long-form workflow must not depend on {forbidden}")

    def test_pipeline_forces_voiceover_montage_without_external_presenter(self):
        pipeline = PIPELINE.read_text(encoding="utf-8")
        self.assertIn("def configure_reliable_longform_render(cfg):", pipeline)
        self.assertIn('influencer["enabled"] = False', pipeline)
        self.assertIn('influencer["require_lipsync"] = False', pipeline)
        self.assertIn('influencer["lipsync_backend"] = "disabled"', pipeline)
        self.assertIn('cfg.setdefault("avatar", {})["enabled"] = False', pipeline)
        self.assertIn("cfg=configure_reliable_longform_render(load_config())", pipeline)

    def test_free_opencode_runner_disables_external_web_search(self):
        config = json.loads(OPENCODE_CONFIG.read_text(encoding="utf-8"))
        self.assertIs(config.get("websearch"), False)
        self.assertIn('"websearch": false', OPENCODE_CONFIG.read_text(encoding="utf-8"))
    def test_gemini_key_is_passed_to_generation_only_after_preflight_succeeds(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn(
            "ALLOW_GEMINI_API: " + chr(36) + "{{ steps.gemini_preflight.outcome == 'success' && 'true' || 'false' }}",
            workflow,
        )
        self.assertIn(
            "GEMINI_API_KEY: " + chr(36) + "{{ steps.gemini_preflight.outcome == 'success' && secrets.GEMINI_API_KEY || '' }}",
            workflow,
        )

    def test_openrouter_generation_is_free_only_and_token_bounded(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("OPENROUTER_MODEL: 'nvidia/nemotron-3.5-lightning:free'", workflow)
        self.assertIn(
            "OPENROUTER_FALLBACK_MODELS: 'nvidia/nemotron-3.5-lightning:free,openrouter/free'",
            workflow,
        )
        self.assertIn("ALLOW_PAID_OPENROUTER_FALLBACK: 'false'", workflow)
        self.assertIn("OPENROUTER_MAX_TOKENS: '8192'", workflow)
        self.assertIn("OPENROUTER_TRUNCATION_RETRY_MAX_TOKENS: '6144'", workflow)
        self.assertIn("GATEWAY_MAX_OUTPUT_TOKENS: '8192'", workflow)
        self.assertIn("EXPLABS_FREE_MODELS:", workflow)
        self.assertIn("XKIRO_FREE_MODELS:", workflow)

    def test_additional_gateway_preflight_is_free_only(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("- name: Verify additional free gateway routes", workflow)
        self.assertIn("steps.gateway_preflight.outputs.ready != 'true'", workflow)
        self.assertIn('endswith(":free")', workflow)
        self.assertIn('access_tier', workflow)

    def test_renderer_checkout_is_independent_of_orchestrator_branch(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertEqual(workflow.count("pipeline_ref:"), 2)
        self.assertIn("ref: ${{ inputs.pipeline_ref || 'main' }}", workflow)
        self.assertNotIn("ref: ${{ github.ref_name }}", workflow)

    def test_provider_adapter_is_limited_to_dry_runs(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("PIPELINE=(python ../astro-blog/scripts/longform_pipeline.py)", workflow)
        self.assertIn('if [ "$DRY_RUN" = "true" ]; then', workflow)
        self.assertIn("PIPELINE=(python ../.github/scripts/run_longform_pipeline.py)", workflow)
        self.assertIn('"${PIPELINE[@]}" "${ARGS[@]}"', workflow)
        self.assertIn("AI_HORDE_ENABLED: 'true'", workflow)
        self.assertIn("AI_HORDE_MAX_TOKENS: '8192'", workflow)

    def test_dry_run_cannot_delete_social_handoff_releases(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        cleanup = workflow.split("- name: Remove expired social handoff releases", 1)[1]
        condition = cleanup.split("continue-on-error:", 1)[0]
        self.assertIn("steps.slot.outputs.dry_run == 'false'", condition)
        self.assertIn("steps.slot.outputs.quality_check_only == 'false'", condition)
        self.assertIn("steps.slot.outputs.repair_job_ids == ''", condition)

    def test_dry_run_enables_optional_freellmapi_fallback(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        bootstrap = workflow.split("- name: Start optional FreeLLMAPI fallback for dry runs", 1)[1]
        condition = bootstrap.split("run:", 1)[0]
        self.assertIn("steps.slot.outputs.dry_run == 'true'", condition)
        self.assertIn("steps.slot.outputs.repair_job_ids == ''", condition)
        self.assertIn("python scripts/freellmapi_sidecar.py", bootstrap)
        self.assertNotIn("      FREELLMAPI_API_KEY: ''", workflow)
        cleanup = workflow.split("- name: Stop and remove temporary FreeLLMAPI sidecar", 1)[1]
        self.assertIn("if: always()", cleanup.split("run:", 1)[0])

    def test_pipeline_does_not_raise_on_missing_kaggle_tokens(self):
        pipeline = PIPELINE.read_text(encoding="utf-8")
        self.assertNotIn("MuseTalk production requires", pipeline)
        self.assertNotIn("KAGGLE_API_TOKEN", pipeline)


if __name__ == "__main__":
    unittest.main(verbosity=2)
