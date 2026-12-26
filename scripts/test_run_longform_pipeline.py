"""Offline tests for the explicitly gated anonymous FreeLLMAPI wrapper."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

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
            if isinstance(response, list):
                if not response:
                    raise AssertionError("No mocked FreeLLMAPI response remains")
                result = response.pop(0)
                if isinstance(result, Exception):
                    raise result
                return result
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

    @staticmethod
    def completion(content):
        return SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"choices": [{"message": {"content": content}}]},
            headers={"X-Routed-Via": "ovh/test-model"},
        )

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

    def test_short_rate_limit_waits_and_retries_same_model(self):
        error = RuntimeError("rate limited")
        response = SimpleNamespace(
            status_code=429,
            headers={"Retry-After": "1"},
            raise_for_status=Mock(side_effect=[error, None]),
            json=lambda: {"choices": [{"message": {"content": "after cooldown"}}]},
        )
        error.response = response
        values = {
            "ALLOW_ANONYMOUS_FREELLMAPI": "true",
            "FREELLMAPI_API_KEY": "test-key",
            "FREELLMAPI_MODEL": "model-a",
        }
        pipeline, calls = self.make_pipeline(
            values, response=response, original_error=RuntimeError("normal providers failed")
        )
        wrapper.install_authorized_freellmapi_fallback(pipeline)
        with patch.object(wrapper.time, "sleep") as sleep:
            self.assertEqual(pipeline._generate_text("prompt", "system", "model"), "after cooldown")
        self.assertEqual(len(calls), 2)
        sleep.assert_called_once_with(1)

    def test_short_engagement_revision_rotates_to_capable_model(self):
        long_output = " ".join(["supported"] * 1600)
        responses = [self.completion("short draft"), self.completion(long_output)]
        values = {
            "ALLOW_ANONYMOUS_FREELLMAPI": "true",
            "FREELLMAPI_API_KEY": "test-key",
            "FREELLMAPI_MODEL": "model-a",
            "FREELLMAPI_FALLBACK_MODELS": "model-b",
        }
        pipeline, calls = self.make_pipeline(values, response=responses)
        pipeline._generate_text = lambda prompt, system, model: "short draft"
        wrapper.install_authorized_freellmapi_fallback(pipeline)
        prompt = (
            "EDITORIAL SCORECARD FROM THE LAST REVIEW\n"
            "Return the complete revised narration only"
        )
        result = pipeline._generate_text(prompt, "editor system", "model")
        self.assertEqual(result, long_output)
        self.assertEqual(
            [call[1]["json"]["model"] for call in calls], ["model-a", "model-b"]
        )
        self.assertIn("LENGTH REPAIR REQUIRED", calls[0][1]["json"]["messages"][1]["content"])
        self.assertIn("FORMAT ENFORCEMENT", calls[0][1]["json"]["messages"][0]["content"])

    def test_valid_engagement_revision_does_not_call_anonymous_route(self):
        long_output = " ".join(["supported"] * 1600)
        values = {
            "ALLOW_ANONYMOUS_FREELLMAPI": "true",
            "FREELLMAPI_API_KEY": "test-key",
        }
        pipeline, calls = self.make_pipeline(values)
        pipeline._generate_text = lambda prompt, system, model: long_output
        wrapper.install_authorized_freellmapi_fallback(pipeline)
        prompt = (
            "EDITORIAL SCORECARD FROM THE LAST REVIEW\n"
            "Return the complete revised narration only"
        )
        self.assertEqual(pipeline._generate_text(prompt, "system", "model"), long_output)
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
