"""Offline tests for the explicitly gated anonymous FreeLLMAPI wrapper."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_longform_pipeline as wrapper


class RunLongformPipelineTests(unittest.TestCase):
    def make_pipeline(self, values, response=None, original_error=None):
        calls = []

        def env(name, default=None):
            return values.get(name, default)

        def post(*args, **kwargs):
            calls.append((args, kwargs))
            if response is None:
                raise AssertionError("FreeLLMAPI should not be called")
            return response

        pipeline = SimpleNamespace(
            env=env,
            requests=SimpleNamespace(post=post),
            FREELLMAPI_REQUEST_TIMEOUT=(10, 75),
            log=Mock(),
        )
        if original_error is None:
            pipeline._generate_text = lambda prompt, system, model: "normal output"
        else:
            pipeline._generate_text = Mock(side_effect=original_error)
        return pipeline, calls

    def test_normal_generation_does_not_call_anonymous_route(self):
        pipeline, calls = self.make_pipeline({"ALLOW_ANONYMOUS_FREELLMAPI": "true"})
        wrapper.install_authorized_freellmapi_fallback(pipeline)
        self.assertEqual(pipeline._generate_text("prompt", "system", "model"), "normal output")
        self.assertEqual(calls, [])

    def test_anonymous_route_requires_explicit_opt_in(self):
        pipeline, calls = self.make_pipeline(
            {"ALLOW_ANONYMOUS_FREELLMAPI": "false", "FREELLMAPI_API_KEY": "test-key"},
            original_error=RuntimeError("normal providers failed"),
        )
        wrapper.install_authorized_freellmapi_fallback(pipeline)
        with self.assertRaisesRegex(RuntimeError, "normal providers failed"):
            pipeline._generate_text("prompt", "system", "model")
        self.assertEqual(calls, [])

    def test_failed_normal_chain_uses_authorized_anonymous_route_once(self):
        response = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"choices": [{"message": {"content": "anonymous output"}}]},
            headers={"X-Routed-Via": "ovh/test-model"},
        )
        values = {
            "ALLOW_ANONYMOUS_FREELLMAPI": "true",
            "FREELLMAPI_API_KEY": "test-key",
            "FREELLMAPI_BASE_URL": "http://127.0.0.1:3001/v1",
            "FREELLMAPI_MODEL": "auto:smart",
        }
        pipeline, calls = self.make_pipeline(values, response=response, original_error=RuntimeError("normal providers failed"))
        wrapper.install_authorized_freellmapi_fallback(pipeline)
        self.assertEqual(pipeline._generate_text("prompt", "system", "model"), "anonymous output")
        self.assertEqual(len(calls), 1)
        args, kwargs = calls[0]
        self.assertEqual(args[0], "http://127.0.0.1:3001/v1/chat/completions")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-key")
        self.assertEqual(kwargs["json"]["model"], "auto:smart")

    def test_failed_smart_route_tries_reliable_profile(self):
        response = SimpleNamespace(
            raise_for_status=Mock(side_effect=[RuntimeError("smart route failed"), None]),
            json=lambda: {"choices": [{"message": {"content": "reliable output"}}]},
            headers={},
        )
        values = {
            "ALLOW_ANONYMOUS_FREELLMAPI": "true",
            "FREELLMAPI_API_KEY": "test-key",
            "FREELLMAPI_MODEL": "auto:smart",
        }
        pipeline, calls = self.make_pipeline(values, response=response, original_error=RuntimeError("normal providers failed"))
        wrapper.install_authorized_freellmapi_fallback(pipeline)
        self.assertEqual(pipeline._generate_text("prompt", "system", "model"), "reliable output")
        self.assertEqual([call[1]["json"]["model"] for call in calls], ["auto:smart", "auto:reliable"])

    def test_engagement_length_error_retries_with_complete_narration_instruction(self):
        pipeline, calls = self.make_pipeline(
            {"ALLOW_ANONYMOUS_FREELLMAPI": "false"},
            original_error=RuntimeError("normal providers failed"),
        )
        revision_systems = []

        def improve(narration, story_title, sources, weaknesses, model, system, review=None, revision=1):
            revision_systems.append(system)
            if len(revision_systems) == 1:
                raise RuntimeError("Engagement revision produced 1008 words; expected 1,500-2,200")
            return "complete revised narration", 1750

        pipeline.improve_narrative_engagement = improve
        wrapper.install_authorized_freellmapi_fallback(pipeline)
        result = pipeline.improve_narrative_engagement(
            "draft", "story", [], [], "model", "editor system"
        )
        self.assertEqual(result, ("complete revised narration", 1750))
        self.assertEqual(len(revision_systems), 2)
        self.assertIn("FORMAT ENFORCEMENT", revision_systems[1])
        self.assertIn("1,500", revision_systems[1])
        self.assertEqual(calls, [])

    def test_non_length_engagement_error_is_not_retried(self):
        pipeline, calls = self.make_pipeline(
            {"ALLOW_ANONYMOUS_FREELLMAPI": "false"},
            original_error=RuntimeError("normal providers failed"),
        )
        attempts = []

        def improve(*args, **kwargs):
            attempts.append(args)
            raise RuntimeError("provider unavailable")

        pipeline.improve_narrative_engagement = improve
        wrapper.install_authorized_freellmapi_fallback(pipeline)
        with self.assertRaisesRegex(RuntimeError, "provider unavailable"):
            pipeline.improve_narrative_engagement("draft", "story", [], [], "model", "system")
        self.assertEqual(len(attempts), 1)
        self.assertEqual(calls, [])

    def test_failed_anonymous_attempt_preserves_original_error(self):
        response = SimpleNamespace(
            raise_for_status=lambda: (_ for _ in ()).throw(RuntimeError("anonymous failed")),
            json=lambda: {},
            headers={},
        )
        values = {
            "ALLOW_ANONYMOUS_FREELLMAPI": "true",
            "FREELLMAPI_API_KEY": "test-key",
            "FREELLMAPI_MODEL": "test-model",
        }
        pipeline, calls = self.make_pipeline(values, response=response, original_error=RuntimeError("original failure"))
        wrapper.install_authorized_freellmapi_fallback(pipeline)
        with self.assertRaisesRegex(RuntimeError, "original failure"):
            pipeline._generate_text("prompt", "system", "model")
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
