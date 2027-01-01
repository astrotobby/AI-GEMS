#!/usr/bin/env python3
"""Regression guards for the zero-GPU long-form production path."""
from pathlib import Path
import json
import os
import unittest


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "longform-youtube.yml"
# The renderer lives in astrotobby/astro-blog. CI checks it out as ./astro-blog;
# set ASTRO_BLOG_ROOT to point at a local checkout when running these tests.
ASTRO_BLOG_ROOT = Path(os.environ.get("ASTRO_BLOG_ROOT", str(ROOT / "astro-blog")))
PIPELINE = ASTRO_BLOG_ROOT / "scripts" / "longform_pipeline.py"
OPENCODE_CONFIG = ROOT / "whop-clipper" / "opencode.json"

# Tests that inspect the renderer skip (instead of crashing) when the sibling
# checkout is absent, so `python -m unittest` is usable without cloning it.
RENDERER_AVAILABLE = PIPELINE.is_file()
RENDERER_HINT = f"renderer checkout not found at {PIPELINE}; set ASTRO_BLOG_ROOT"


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

    @unittest.skipUnless(RENDERER_AVAILABLE, RENDERER_HINT)
    def test_pipeline_forces_voiceover_montage_without_external_presenter(self):
        pipeline = PIPELINE.read_text(encoding="utf-8")
        self.assertTrue(
            "def configure_reliable_longform_render(cfg):" in pipeline
            or "def configure_reliable_longform_render(cfg, channel=None):" in pipeline,
            "configure_reliable_longform_render must keep the long-form render contract",
        )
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
        for secret_name, env_name in (
            ("GEMINI_API_KEY", "GEMINI_API_KEY_PRIMARY"),
            ("GOOGLE_API_KEY", "GEMINI_API_KEY_GOOGLE"),
            ("GOOGLE_GENERATIVE_AI_API_KEY", "GEMINI_API_KEY_GOOGLE_GENAI"),
            ("GOOGLE_AI_API_KEY", "GEMINI_API_KEY_GOOGLE_AI"),
        ):
            self.assertIn(f"{env_name}: " + chr(36) + "{{ secrets." + secret_name + " }}", workflow)
        helper = (ROOT / ".github" / "scripts" / "gemini_free_tier_preflight.py").read_text(encoding="utf-8")
        self.assertIn("python .github/scripts/gemini_free_tier_preflight.py", workflow)
        self.assertIn("GEMINI_API_KEYS: " + chr(36) + "{{ secrets.GEMINI_API_KEYS }}", workflow)
        self.assertIn('stream.write("GEMINI_API_KEY=" + healthy[0] + "\\n")', helper)
        self.assertIn('stream.write("GEMINI_API_KEYS=" + ",".join(healthy) + "\\n")', helper)
        self.assertIn('print("::add-mask::" + key)', helper)
        self.assertIn("MAX_OUTPUT_TOKENS = 32", helper)
        self.assertNotIn("maxOutputTokens\": 8", workflow)
        self.assertNotIn(
            "GEMINI_API_KEY: " + chr(36) + "{{ steps.gemini_preflight.outcome == 'success' && secrets.GEMINI_API_KEY || '' }}",
            workflow,
        )
        start = workflow.index("      - name: Run end-to-end long-form pipeline")
        end = workflow.index("      - name: Repair existing video", start)
        generation_step = workflow[start:end]
        self.assertNotIn("GEMINI_API_KEY:", generation_step)

    def test_groq_and_contentstudio_support_alternate_script_provider_secrets(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        groq_expression = "GROQ_API_KEY: " + chr(36) + "{{ secrets.GROQ_API_KEY || secrets.GROQ_API || secrets.GROQ_KEY }}"
        contentstudio_expression = (
            "CONTENTSTUDIO_API_KEY: " + chr(36)
            + "{{ secrets.CONTENTSTUDIO_API_KEY || secrets.CONTENTSTUDIO_MCP_API_KEY }}"
        )
        self.assertGreaterEqual(workflow.count(groq_expression), 3)
        self.assertGreaterEqual(workflow.count(contentstudio_expression), 4)
        self.assertIn("ALLOW_GROQ_API: " + chr(36) + "{{ vars.ALLOW_GROQ_API || 'true' }}", workflow)
        self.assertIn(
            "GROQ_API_KEY: " + chr(36)
            + "{{ steps.groq_preflight.outputs.ready == 'true' && (secrets.GROQ_API_KEY || secrets.GROQ_API || secrets.GROQ_KEY) || '' }}",
            workflow,
        )

    def test_groq_is_available_as_a_budget_capped_script_fallback_when_configured(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn(
            "GROQ_API_KEY: " + chr(36)
            + "{{ secrets.GROQ_API_KEY || secrets.GROQ_API || secrets.GROQ_KEY }}",
            workflow,
        )
        self.assertIn(
            "ALLOW_GROQ_API: " + chr(36) + "{{ vars.ALLOW_GROQ_API || 'true' }}",
            workflow,
        )
        self.assertIn(
            "GROQ_MAX_RUN_USD: " + chr(36) + "{{ vars.GROQ_MAX_RUN_USD || '0.25' }}",
            workflow,
        )
        self.assertIn("GROQ_READY: " + chr(36) + "{{ steps.groq_preflight.outputs.ready == 'true' && 'true' || 'false' }}", workflow)

    def test_anthropic_and_claude_script_routes_are_enabled_with_budgets(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("ANTHROPIC_API_KEY: " + chr(36) + "{{ secrets.ANTHROPIC_API_KEY }}", workflow)
        self.assertIn(
            "ANTHROPIC_FALLBACK_MODEL: " + chr(36) + "{{ vars.ANTHROPIC_FALLBACK_MODEL || 'claude-sonnet-5-6' }}",
            workflow,
        )
        self.assertIn(
            "ANTHROPIC_MAX_RUN_USD: " + chr(36) + "{{ vars.ANTHROPIC_MAX_RUN_USD || '0.50' }}",
            workflow,
        )
        self.assertIn(
            "ANTHROPIC_INPUT_PRICE_PER_MILLION_USD: "
            + chr(36) + "{{ vars.ANTHROPIC_INPUT_PRICE_PER_MILLION_USD || '2.0' }}",
            workflow,
        )
        self.assertIn(
            "ANTHROPIC_OUTPUT_PRICE_PER_MILLION_USD: "
            + chr(36) + "{{ vars.ANTHROPIC_OUTPUT_PRICE_PER_MILLION_USD || '10.0' }}",
            workflow,
        )
        self.assertIn(
            "ALLOW_PAID_ANTHROPIC_FALLBACK: "
            + chr(36) + "{{ vars.ALLOW_PAID_ANTHROPIC_FALLBACK || 'true' }}",
            workflow,
        )
        self.assertIn(
            "CLAUDE_CODE_OAUTH_TOKEN: "
            + chr(36) + "{{ secrets.CLAUDE_CODE_OAUTH_TOKEN || secrets.CLAUDE_OAUTH_TOKEN }}",
            workflow,
        )
        self.assertIn(
            "ALLOW_CLAUDE_SUBSCRIPTION_FALLBACK: "
            + chr(36) + "{{ vars.ALLOW_CLAUDE_SUBSCRIPTION_FALLBACK || 'true' }}",
            workflow,
        )
        self.assertIn("ANTHROPIC_READY:", workflow)
        self.assertIn("CLAUDE_OAUTH_READY:", workflow)

    def test_openrouter_generation_is_free_only_and_token_bounded(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("OPENROUTER_MODEL: 'openrouter/free'", workflow)
        self.assertIn("OPENROUTER_FALLBACK_MODELS: 'openrouter/free'", workflow)
        self.assertIn("ALLOW_PAID_OPENROUTER_FALLBACK: 'false'", workflow)
        self.assertIn("OPENROUTER_MAX_TOKENS: '4096'", workflow)
        self.assertIn("OPENROUTER_TRUNCATION_RETRY_MAX_TOKENS: '3072'", workflow)

    def test_openrouter_readiness_requires_a_live_free_inference_request(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        start = workflow.index("      - name: Verify OpenRouter free inference route")
        end = workflow.index("      - name: Verify xKiro free inference route", start)
        step = workflow[start:end]
        self.assertIn("https://openrouter.ai/api/v1/chat/completions", step)
        self.assertIn('"model": "openrouter/free"', step)
        self.assertIn("choices", step)
        self.assertIn('output.write(f"ready=', step)

    def test_opencode_probe_exports_readiness_without_aborting_the_fallback_chain(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        start = workflow.index("      - name: Probe and select a responding free OpenCode model")
        end = workflow.index("      - name: Verify Groq script-generation fallback", start)
        step = workflow[start:end]
        self.assertIn("id: opencode_preflight", step)
        self.assertIn("continue-on-error: true", step)
        self.assertIn('"ready=false"', step)
        self.assertIn("ready=true", step)
        self.assertIn("OPENCODE_PRODUCTION_MODEL=", step)

    def test_opencode_preflight_discovers_models_without_spending_inference_quota(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        start = workflow.index("      - name: Probe and select a responding free OpenCode model")
        end = workflow.index("      - name: Verify Groq script-generation fallback", start)
        step = workflow[start:end]
        self.assertIn("https://opencode.ai/inference/v1/models", step)
        self.assertIn('"Authorization": "Bearer "', step)
        self.assertIn("payload.get(\"data\")", step)
        self.assertIn("model.removeprefix(\"opencode/\")", step)
        self.assertIn("OPENCODE_PRODUCTION_MODEL=", step)
        self.assertNotIn("opencode run --standalone", step)
        self.assertNotIn("chat/completions", step)

    def test_provider_gate_requires_live_provider_and_blocks_research(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("id: provider_gate", workflow)
        for provider in ("manus_preflight", "gemini_preflight", "openrouter_preflight", "explabs_preflight", "xkiro_preflight", "opencode_preflight", "groq_preflight"):
            self.assertIn(f"steps.{provider}", workflow)
        self.assertIn("No configured text-generation provider is available after credential", workflow)
        self.assertIn("GROQ_MAX_RUN_USD", workflow)
        self.assertIn("ALLOW_GROQ_API", workflow)
        self.assertIn("ANTHROPIC_READY:", workflow)
        self.assertIn("CLAUDE_OAUTH_READY:", workflow)
        self.assertIn("ANTHROPIC_MAX_RUN_USD", workflow)
        self.assertIn("steps.provider_gate.outputs.provider_ready == 'true'", workflow)

    def test_generation_receives_only_live_preflighted_provider_credentials(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        start = workflow.index("      - name: Run end-to-end long-form pipeline")
        end = workflow.index("      - name: Repair existing video", start)
        step = workflow[start:end]
        for provider, credential in (
            ("manus_preflight", "MANUS_API_KEY_1"),
            ("manus_preflight", "MANUS_API_KEY_2"),
            ("manus_preflight", "MANUS_API_KEY_3"),
            ("manus_preflight", "MANUS_API_KEY_4"),
            ("openrouter_preflight", "OPENROUTER_API_KEY"),
            ("explabs_preflight", "EXPLABS_API_KEY"),
            ("opencode_preflight", "OPENCODE_API_KEY"),
        ):
            self.assertIn(f"steps.{provider}.outputs.ready == 'true'", step)
            self.assertIn(credential + ":", step)
        self.assertIn("steps.xkiro_preflight.outputs.ready == 'true'", step)
        self.assertIn("ALLOW_GEMINI_API:", step)
        self.assertNotIn("ALLOW_GEMINI_API: 'false'", step)

    def test_gemini_outage_does_not_disable_other_script_providers(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        start = workflow.index("      - name: Run end-to-end long-form pipeline")
        end = workflow.index("      - name: Repair existing video", start)
        step = workflow[start:end]
        self.assertIn("steps.manus_preflight.outputs.ready == 'true'", step)
        self.assertIn("steps.openrouter_preflight.outputs.ready == 'true'", step)
        self.assertIn("steps.opencode_preflight.outputs.ready == 'true'", step)
        self.assertIn("steps.groq_preflight.outputs.ready == 'true'", step)
        self.assertNotIn("steps.gemini_preflight.outcome == 'success' && secrets.MANUS_API_KEY_1", step)
        self.assertNotIn("steps.gemini_preflight.outcome == 'success' && secrets.OPENCODE_API_KEY", step)

    def test_private_qa_push_trigger_is_path_scoped_and_never_publishes(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        trigger_path = ROOT / ".github" / "triggers" / "longform-private-qa.json"
        trigger = json.loads(trigger_path.read_text(encoding="utf-8"))
        self.assertIn('".github/triggers/longform-private-qa.json"', workflow)
        self.assertIn('QUALITY_CHECK_ONLY="${trigger_values[5]}"', workflow)
        self.assertIn('PUSH_BEFORE: ${{ github.event.before || \'\' }}', workflow)
        self.assertIn('PUSH_AFTER: ${{ github.sha }}', workflow)
        self.assertIn('git diff --name-only "$PUSH_BEFORE" "$PUSH_AFTER"', workflow)
        self.assertIn('git diff-tree --root --no-commit-id --name-only -r "$PUSH_AFTER"', workflow)
        self.assertNotIn('e.get("head_commit") or {}', workflow)
        self.assertEqual(trigger["channel"], "astrotobby")
        self.assertEqual(trigger["slot"], "10:00")
        self.assertEqual(trigger["dry_run"], False)
        self.assertEqual(trigger["publish_now"], False)
        self.assertEqual(trigger["quality_check_only"], True)

    @unittest.skipUnless(RENDERER_AVAILABLE, RENDERER_HINT)
    def test_pipeline_does_not_raise_on_missing_kaggle_tokens(self):
        pipeline = PIPELINE.read_text(encoding="utf-8")
        self.assertNotIn("MuseTalk production requires", pipeline)
        self.assertNotIn("KAGGLE_API_TOKEN", pipeline)


    def test_experiential_labs_preflight_only_selects_free_models_and_passes_key_after_success(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        start = workflow.index("      - name: Verify Experiential Labs free inference route")
        end = workflow.index("      - name: Probe and select a responding free OpenCode model", start)
        step = workflow[start:end]
        self.assertIn("https://api.experientiallabs.ai/v1/models", step)
        self.assertIn("https://api.experientiallabs.ai/v1/chat/completions", step)
        self.assertIn('endswith(":free")', step)
        self.assertIn("ready={'true' if selected else 'false'}", step)
        generation_start = workflow.index("      - name: Run end-to-end long-form pipeline")
        generation_end = workflow.index("      - name: Repair existing video", generation_start)
        generation = workflow[generation_start:generation_end]
        self.assertIn("steps.explabs_preflight.outputs.ready == 'true'", generation)
        self.assertIn("steps.explabs_preflight.outputs.explabs_model", generation)



    def test_all_optional_generation_providers_are_preflighted_independently(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        for step_name in (
            "Verify Experiential Labs free inference route",
            "Probe and select a responding free OpenCode model",
        ):
            start = workflow.index(f"      - name: {step_name}")
            next_step = workflow.find("\n      - name:", start + 1)
            step = workflow[start: next_step if next_step >= 0 else len(workflow)]
            self.assertIn("if: steps.slot.outputs.qa_package_path == ''", step)
            self.assertNotIn("steps.manus_preflight.outputs.ready", step.splitlines()[2])
            self.assertNotIn("steps.gemini_preflight.outcome", step.splitlines()[2])
            self.assertNotIn("steps.openrouter_preflight.outputs.ready", step.splitlines()[2])
            self.assertNotIn("steps.xkiro_preflight.outputs.ready", step.splitlines()[2])

        groq_start = workflow.index("      - name: Verify Groq script-generation fallback")
        groq_end = workflow.find("\n      - name:", groq_start + 1)
        groq_step = workflow[groq_start: groq_end if groq_end >= 0 else len(workflow)]
        self.assertIn("env.ALLOW_GROQ_API == 'true'", groq_step)
        self.assertNotIn("steps.manus_preflight.outputs.ready", groq_step.splitlines()[2])
        self.assertNotIn("steps.opencode_preflight.outputs.ready", groq_step.splitlines()[2])



if __name__ == "__main__":
    unittest.main(verbosity=2)
