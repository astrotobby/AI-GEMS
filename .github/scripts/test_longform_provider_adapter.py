#!/usr/bin/env python3
"""Offline regression tests for the dry-run renderer provider adapter."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_longform_pipeline as adapter


class FakeRequestException(Exception):
    def __init__(self, message="request failed", response=None):
        super().__init__(message)
        self.response = response


class FakeResponse:
    def __init__(self, payload, status=200, finish_reason="stop", content='{"ok": true}'):
        self.status_code = status
        self.payload = payload or {
            "model": "test/free:free",
            "choices": [{
                "finish_reason": finish_reason,
                "message": {"content": content},
            }],
        }
        self.headers = {}
        self.text = str(self.payload)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise FakeRequestException(f"HTTP {self.status_code}", self)

    def json(self):
        return self.payload


class FakeRequests:
    RequestException = FakeRequestException

    def __init__(self, responses, get_responses=None):
        self.responses = list(responses)
        self.get_responses = list(get_responses or [])
        self.calls = []
        self.get_calls = []

    def get(self, url, **kwargs):
        self.get_calls.append((url, kwargs))
        if not self.get_responses:
            raise AssertionError("unexpected provider catalogue request")
        return self.get_responses.pop(0)

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if not self.responses:
            raise AssertionError("unexpected provider request")
        return self.responses.pop(0)


class FakeModule:
    def __init__(self, values, responses, get_responses=None):
        self.values = values
        self.requests = FakeRequests(responses, get_responses)
        self.logs = []
        self.OPENROUTER_REQUEST_TIMEOUT = (1, 1)
        self.MIN_LONGFORM_WORDS = 1500
        self.MAX_LONGFORM_WORDS = 2200

    def env(self, name, default=""):
        return self.values.get(name, default)

    def log(self, message):
        self.logs.append(message)

    def _generate_with_openrouter(self, prompt, system=""):
        return "original openrouter"

    def _generate_text(self, prompt, system, model):
        raise RuntimeError("renderer providers exhausted")


class LongformProviderAdapterTests(unittest.TestCase):
    def test_openrouter_filters_paid_routes_and_disables_reasoning(self):
        module = FakeModule(
            {
                "OPENROUTER_API_KEY": "test-key",
                "OPENROUTER_FALLBACK_MODELS": "paid/model,explicit/free:free",
                "ALLOW_PAID_OPENROUTER_FALLBACK": "false",
            },
            [FakeResponse({})],
        )
        adapter._install_openrouter_adapter(module)
        output = module._generate_with_openrouter("prompt", "system")
        self.assertEqual(output, '{"ok": true}')
        self.assertEqual(len(module.requests.calls), 1)
        body = module.requests.calls[0][1]["json"]
        self.assertEqual(body["model"], "explicit/free:free")
        self.assertEqual(body["reasoning"], {"effort": "none"})

    def test_openrouter_truncation_does_not_lower_the_token_cap(self):
        module = FakeModule(
            {
                "OPENROUTER_API_KEY": "test-key",
                "OPENROUTER_FALLBACK_MODELS": "one/free:free,two/free:free",
                "OPENROUTER_MAX_TOKENS": "8192",
            },
            [FakeResponse({}, finish_reason="length", content=""), FakeResponse({})],
        )
        adapter._install_openrouter_adapter(module)
        self.assertEqual(module._generate_with_openrouter("prompt"), '{"ok": true}')
        self.assertEqual(len(module.requests.calls), 2)
        for _, kwargs in module.requests.calls:
            self.assertEqual(kwargs["json"]["max_tokens"], 8192)
            self.assertEqual(kwargs["json"]["reasoning"], {"effort": "none"})

    def test_freellmapi_is_reached_after_renderer_chain_fails(self):
        module = FakeModule(
            {
                "FREELLMAPI_API_KEY": "test-client-key",
                "FREELLMAPI_BASE_URL": "http://127.0.0.1:3001/v1",
                "FREELLMAPI_MODEL": "auto:smart",
            },
            [FakeResponse({})],
        )
        adapter._install_freellmapi_adapter(module)
        self.assertEqual(module._generate_text("prompt", "system", "model"), '{"ok": true}')
        self.assertEqual(len(module.requests.calls), 1)
        self.assertEqual(module.requests.calls[0][0], "http://127.0.0.1:3001/v1/chat/completions")

    def test_freellmapi_rate_limit_tries_the_next_explicit_model(self):
        module = FakeModule(
            {
                "FREELLMAPI_API_KEY": "test-client-key",
                "FREELLMAPI_MODEL": "one",
                "FREELLMAPI_FALLBACK_MODELS": "two,three",
            },
            [
                FakeResponse({"error": {"message": "rate limited"}}, status=429),
                FakeResponse({}),
            ],
        )
        adapter._install_freellmapi_adapter(module)
        self.assertEqual(module._generate_text("prompt", "system", "model"), '{"ok": true}')
        self.assertEqual(
            [call[1]["json"]["model"] for call in module.requests.calls],
            ["one", "two"],
        )

    def test_freellmapi_truncated_completion_is_not_returned(self):
        module = FakeModule(
            {"FREELLMAPI_API_KEY": "test-client-key"},
            [FakeResponse({}, finish_reason="length", content='{"narration":')],
        )
        adapter._install_freellmapi_adapter(module)
        with self.assertRaisesRegex(RuntimeError, "truncated"):
            module._generate_text("prompt", "system", "model")
        self.assertEqual(len(module.requests.calls), 1)

    def test_ready_freellmapi_skips_exhausted_opencode(self):
        module = FakeModule({"FREELLMAPI_API_KEY": "test-client-key"}, [])
        module._generate_with_free_opencode = lambda *args: self.fail("OpenCode should not be called")
        adapter._install_freellmapi_adapter(module)
        self.assertEqual(module._generate_with_free_opencode("prompt"), "")

    def test_aihorde_uses_online_models_and_tries_the_next_worker_model(self):
        catalog = {
            "data": [
                {"id": "offline/model", "x_horde": {"workers": 0}},
                {"id": "variant:free", "x_horde": {"workers": 4}},
                {
                    "id": "small/model",
                    "x_horde": {"workers": 9},
                    "context_length": 4096,
                    "top_provider": {"max_completion_tokens": 128},
                },
                {
                    "id": "worker/one",
                    "x_horde": {"workers": 2},
                    "context_length": 8192,
                    "top_provider": {"max_completion_tokens": 8192},
                },
                {
                    "id": "worker/two",
                    "x_horde": {"workers": 1},
                    "context_length": 8192,
                    "top_provider": {"max_completion_tokens": 8192},
                },
            ]
        }
        module = FakeModule(
            {"AI_HORDE_ENABLED": "true", "AI_HORDE_MAX_TOKENS": "8192"},
            [FakeResponse({"error": {"message": "rate limited"}}, status=429), FakeResponse({}, content="ready")],
            [FakeResponse(catalog)],
        )
        adapter._install_freellmapi_adapter(module)
        self.assertEqual(module._generate_text("prompt", "system", "model"), "ready")
        self.assertEqual(len(module.requests.get_calls), 1)
        self.assertEqual(
            [call[1]["json"]["model"] for call in module.requests.calls],
            ["worker/one", "worker/two"],
        )
        for _, kwargs in module.requests.calls:
            self.assertEqual(kwargs["json"]["max_tokens"], 4096)

    def test_aihorde_rejects_truncated_completion(self):
        catalog = {
            "data": [{
                "id": "worker/one",
                "x_horde": {"workers": 1},
                "top_provider": {"max_completion_tokens": 8192},
            }]
        }
        module = FakeModule(
            {"AI_HORDE_ENABLED": "true"},
            [FakeResponse({}, finish_reason="length", content="incomplete")],
            [FakeResponse(catalog)],
        )
        with self.assertRaisesRegex(RuntimeError, "truncated"):
            adapter._generate_aihorde(module, "prompt", "system")
        self.assertEqual(len(module.requests.calls), 1)

    def test_aihorde_enforces_json_object_contract(self):
        catalog = {
            "data": [{
                "id": "worker/json",
                "x_horde": {"workers": 1},
                "top_provider": {"max_completion_tokens": 8192},
                "supported_parameters": ["response_format"],
            }]
        }
        content = '```json\n{"title":"T","description":"D","tags":[],"narration":"N"}\n```'
        module = FakeModule(
            {"AI_HORDE_ENABLED": "true"},
            [FakeResponse({}, content=content)],
            [FakeResponse(catalog)],
        )
        output = adapter._generate_aihorde(
            module, "Return ONLY valid JSON: title, description, tags, narration", "system"
        )
        self.assertEqual(json.loads(output)["title"], "T")
        body = module.requests.calls[0][1]["json"]
        self.assertNotIn("response_format", body)
        self.assertNotIn("reasoning_effort", body)
        self.assertIn("OUTPUT CONTRACT", body["messages"][0]["content"])

    def test_aihorde_does_not_turn_prose_into_json(self):
        catalog = {"data": [{"id": "worker/prose", "x_horde": {"workers": 1}}]}
        module = FakeModule(
            {"AI_HORDE_ENABLED": "true"},
            [FakeResponse({}, content="I cannot provide the requested object")],
            [FakeResponse(catalog)],
        )
        with self.assertRaisesRegex(RuntimeError, "prose"):
            adapter._generate_aihorde(module, "Return ONLY valid JSON: title", "system")

    def test_short_revision_requests_a_bounded_continuation(self):
        initial = " ".join(["initial"] * 900)
        continuation = " ".join(["continuation"] * 600)
        module = FakeModule(
            {"FREELLMAPI_API_KEY": "test-client-key"},
            [FakeResponse({}, content=initial), FakeResponse({}, content=continuation)],
        )
        adapter._install_freellmapi_adapter(module)
        prompt = "Rewrite the story. Return the complete revised narration only. SOURCE BUNDLE: evidence"
        result = module._generate_text(prompt, "system", "model")
        self.assertEqual(len(result.split()), 1500)
        self.assertEqual(len(module.requests.calls), 2)
        continuation_prompt = module.requests.calls[1][1]["json"]["messages"][1]["content"]
        self.assertIn("at least 600 additional spoken words", continuation_prompt)
        self.assertIn("evidence", continuation_prompt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
