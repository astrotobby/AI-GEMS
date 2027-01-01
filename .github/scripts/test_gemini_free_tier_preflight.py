#!/usr/bin/env python3
"""Regression tests for Gemini Free Tier preflight retries and alias logging."""
from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

import gemini_free_tier_preflight as preflight


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "longform-youtube.yml"
STANDALONE_WORKFLOW = ROOT / ".github" / "workflows" / "gemini-api-preflight.yml"
SECRET_PRIMARY = "primary-gemini-secret-value"
SECRET_LEGACY = "legacy-gemini-secret-value"
SECRET_POOL_A = "pool-gemini-secret-aaa"
SECRET_POOL_B = "pool-gemini-secret-bbb"
SECRET_POOL_C = "pool-gemini-secret-ccc"


class FakeResponse:
    def __init__(self, status_code, payload=None, headers=None, json_error=False):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.headers = headers or {}
        self._json_error = json_error
        self.ok = 200 <= status_code < 300

    def json(self):
        if self._json_error:
            raise ValueError("not json")
        return self._payload


def ready_payload(text="READY"):
    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


def diagnostic_output(text):
    return "\n".join(line for line in text.splitlines() if not line.startswith("::add-mask::"))


def env_for(*aliases):
    mapping = {
        "GEMINI_API": ("GEMINI_API_KEY_GEMINI_API", SECRET_PRIMARY),
        "GEMINI_API_KEY": ("GEMINI_API_KEY_PRIMARY", SECRET_LEGACY),
    }
    environ = {"GEMINI_MODEL": "gemini-3.5-flash-lite"}
    for alias in aliases:
        env_name, value = mapping[alias]
        environ[env_name] = value
    return environ


class GeminiFreeTierPreflightTests(unittest.TestCase):
    def test_max_output_tokens_is_at_least_32(self):
        self.assertGreaterEqual(preflight.MAX_OUTPUT_TOKENS, 32)

    def test_success_logs_alias_status_and_text_without_secret(self):
        calls = []

        def post(url, headers=None, json=None, timeout=None):
            calls.append(json)
            self.assertEqual(json["generationConfig"]["maxOutputTokens"], preflight.MAX_OUTPUT_TOKENS)
            self.assertNotIn(SECRET_PRIMARY, url)
            return FakeResponse(200, ready_payload())

        stdout = io.StringIO()
        with patch("sys.stdout", stdout):
            code = preflight.run_preflight(environ=env_for("GEMINI_API"), post=post, sleeper=lambda _: None)
        output = diagnostic_output(stdout.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertIn("GEMINI_API: attempt 1/3 HTTP 200", output)
        self.assertIn("text_returned=yes", output)
        self.assertIn("passed using GEMINI_API", output)
        self.assertNotIn(SECRET_PRIMARY, output)

    def test_retries_429_then_succeeds_and_still_validates_remaining_keys(self):
        responses = [
            FakeResponse(429, {"error": {"message": "rate limited"}}, headers={"Retry-After": "1"}),
            FakeResponse(200, ready_payload()),
            FakeResponse(200, ready_payload()),
        ]
        sleeps = []

        def post(*_args, **_kwargs):
            return responses.pop(0)

        stdout = io.StringIO()
        with patch("sys.stdout", stdout):
            code = preflight.run_preflight(
                environ=env_for("GEMINI_API", "GEMINI_API_KEY"),
                post=post,
                sleeper=sleeps.append,
            )
        output = diagnostic_output(stdout.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(sleeps, [1.0])
        self.assertIn("GEMINI_API: attempt 1/3 HTTP 429", output)
        self.assertIn("retrying_in=1.0s", output)
        self.assertIn("passed using GEMINI_API, GEMINI_API_KEY", output)
        self.assertIn("GEMINI_API_KEY: attempt 1/3 HTTP 200", output)
        self.assertNotIn(SECRET_PRIMARY, output)
        self.assertNotIn(SECRET_LEGACY, output)

    def test_retry_after_is_capped(self):
        self.assertEqual(preflight.backoff_seconds(1, 60), preflight.RETRY_AFTER_CAP_SECONDS)
        self.assertEqual(preflight.parse_retry_after("3"), 3.0)

    def test_empty_text_is_retried(self):
        responses = [
            FakeResponse(200, {"candidates": [{"content": {"parts": [{"text": ""}]}}]}),
            FakeResponse(200, ready_payload()),
        ]

        def post(*_args, **_kwargs):
            return responses.pop(0)

        stdout = io.StringIO()
        with patch("sys.stdout", stdout):
            code = preflight.run_preflight(
                environ=env_for("GEMINI_API"),
                post=post,
                sleeper=lambda _: None,
            )
        output = diagnostic_output(stdout.getvalue())
        self.assertEqual(code, 0)
        self.assertIn("empty_text", output)
        self.assertIn("text_returned=no", output)
        self.assertIn("passed using GEMINI_API", output)
        self.assertNotIn(SECRET_PRIMARY, output)

    def test_timeout_is_retried(self):
        attempts = {"count": 0}

        def post(*_args, **_kwargs):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise requests.Timeout("slow")
            return FakeResponse(200, ready_payload())

        stdout = io.StringIO()
        with patch("sys.stdout", stdout):
            code = preflight.run_preflight(
                environ=env_for("GEMINI_API"),
                post=post,
                sleeper=lambda _: None,
            )
        output = diagnostic_output(stdout.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(attempts["count"], 2)
        self.assertIn("Timeout", output)
        self.assertNotIn(SECRET_PRIMARY, output)

    def test_primary_429_does_not_disable_gemini_when_legacy_alias_returns_401(self):
        def post(url, headers=None, json=None, timeout=None):
            key = headers["x-goog-api-key"]
            if key == SECRET_PRIMARY:
                return FakeResponse(429, {"error": {"message": "quota"}})
            return FakeResponse(401, {"error": {"message": "invalid"}})

        github_env = tempfile.NamedTemporaryFile("w+", delete=False)
        github_env.close()
        environ = env_for("GEMINI_API", "GEMINI_API_KEY")
        environ["GITHUB_ENV"] = github_env.name
        stdout = io.StringIO()
        with patch("sys.stdout", stdout):
            code = preflight.run_preflight(environ=environ, post=post, sleeper=lambda _: None)
        output = diagnostic_output(stdout.getvalue())
        exported = Path(github_env.name).read_text(encoding="utf-8")
        Path(github_env.name).unlink()

        self.assertEqual(code, 0)
        self.assertIn("GEMINI_API: attempt 1/3 HTTP 429", output)
        self.assertIn("GEMINI_API: attempt 3/3 HTTP 429", output)
        self.assertIn("GEMINI_API_KEY: attempt 1/3 HTTP 401", output)
        self.assertIn("auth_failure", output)
        self.assertIn("keeping those keys in the pool", output)
        self.assertIn("kept GEMINI_API enabled", output)
        self.assertEqual(
            exported,
            "GEMINI_API_KEY=" + SECRET_PRIMARY + "\n"
            "GEMINI_API_KEYS=" + SECRET_PRIMARY + "\n"
            "GEMINI_KEY_POOL_SIZE=1\n",
        )
        self.assertNotIn(SECRET_PRIMARY, output)
        self.assertNotIn(SECRET_LEGACY, output)

    def test_hard_auth_failure_on_every_alias_disables_gemini(self):
        def post(*_args, **_kwargs):
            return FakeResponse(401, {"error": {"message": "invalid"}})

        stdout = io.StringIO()
        with patch("sys.stdout", stdout):
            code = preflight.run_preflight(
                environ=env_for("GEMINI_API", "GEMINI_API_KEY"),
                post=post,
                sleeper=lambda _: None,
            )
        output = diagnostic_output(stdout.getvalue())
        self.assertEqual(code, 1)
        self.assertIn("GEMINI_API: attempt 1/3 HTTP 401", output)
        self.assertIn("GEMINI_API_KEY: attempt 1/3 HTTP 401", output)
        self.assertIn("All configured Gemini keys failed live preflight", output)
        self.assertNotIn("kept GEMINI_API enabled", output)
        self.assertNotIn(SECRET_PRIMARY, output)
        self.assertNotIn(SECRET_LEGACY, output)

    def test_5xx_is_retried_then_falls_through_to_working_alias(self):
        def post(url, headers=None, json=None, timeout=None):
            if headers["x-goog-api-key"] == SECRET_PRIMARY:
                return FakeResponse(503, {"error": {"message": "unavailable"}})
            return FakeResponse(200, ready_payload())

        stdout = io.StringIO()
        with patch("sys.stdout", stdout):
            code = preflight.run_preflight(
                environ=env_for("GEMINI_API", "GEMINI_API_KEY"),
                post=post,
                sleeper=lambda _: None,
            )
        output = diagnostic_output(stdout.getvalue())
        self.assertEqual(code, 0)
        self.assertIn("GEMINI_API: attempt 3/3 HTTP 503", output)
        self.assertIn("passed using GEMINI_API_KEY", output)
        self.assertNotIn(SECRET_PRIMARY, output)
        self.assertNotIn(SECRET_LEGACY, output)

    def test_pool_parses_commas_and_newlines_and_exports_every_healthy_key(self):
        probed = []

        def post(url, headers=None, json=None, timeout=None):
            probed.append(headers["x-goog-api-key"])
            if headers["x-goog-api-key"] == SECRET_POOL_B:
                return FakeResponse(401, {"error": {"message": "invalid"}})
            return FakeResponse(200, ready_payload())

        github_env = tempfile.NamedTemporaryFile("w+", delete=False)
        github_env.close()
        environ = {
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_API_KEYS": f"{SECRET_POOL_A},\n{SECRET_POOL_B}\n{SECRET_POOL_C}",
            "GEMINI_API_KEY_GEMINI_API": SECRET_PRIMARY,
            "GITHUB_ENV": github_env.name,
        }
        stdout = io.StringIO()
        with patch("sys.stdout", stdout):
            code = preflight.run_preflight(environ=environ, post=post, sleeper=lambda _: None)
        output = diagnostic_output(stdout.getvalue())
        exported = Path(github_env.name).read_text(encoding="utf-8")
        Path(github_env.name).unlink()

        self.assertEqual(code, 0)
        self.assertEqual(probed, [SECRET_POOL_A, SECRET_POOL_B, SECRET_POOL_C, SECRET_PRIMARY])
        self.assertIn("GEMINI_API_KEYS[1]: attempt 1/3 HTTP 200", output)
        self.assertIn("GEMINI_API_KEYS[2]: attempt 1/3 HTTP 401", output)
        self.assertIn("GEMINI_API_KEYS[3]: attempt 1/3 HTTP 200", output)
        self.assertIn("GEMINI_API: attempt 1/3 HTTP 200", output)
        self.assertIn("usable pool size=3", output)
        self.assertEqual(
            exported,
            "GEMINI_API_KEY=" + SECRET_POOL_A + "\n"
            "GEMINI_API_KEYS=" + ",".join([SECRET_POOL_A, SECRET_POOL_C, SECRET_PRIMARY]) + "\n"
            "GEMINI_KEY_POOL_SIZE=3\n",
        )
        for secret in (SECRET_POOL_A, SECRET_POOL_B, SECRET_POOL_C, SECRET_PRIMARY):
            self.assertNotIn(secret, output)

    def test_workflow_calls_helper_and_keeps_generation_gated_on_preflight(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        start = workflow.index("      - name: Probe explicitly enabled Gemini Free Tier route")
        end = workflow.index("      - name: Verify OpenRouter free inference route", start)
        step = workflow[start:end]
        self.assertIn("python .github/scripts/gemini_free_tier_preflight.py", step)
        self.assertIn("GEMINI_API_KEYS: " + chr(36) + "{{ secrets.GEMINI_API_KEYS }}", step)
        self.assertNotIn("maxOutputTokens\": 8", step)
        self.assertNotIn("last_failure", step)
        self.assertIn(
            "ALLOW_GEMINI_API: " + chr(36) + "{{ steps.gemini_preflight.outcome == 'success' && 'true' || 'false' }}",
            workflow,
        )

    def test_standalone_workflow_tests_gemini_api_keys_pool_with_safe_helper(self):
        workflow = STANDALONE_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("GEMINI_API_KEYS: " + chr(36) + "{{ secrets.GEMINI_API_KEYS }}", workflow)
        self.assertIn("python .github/scripts/gemini_free_tier_preflight.py", workflow)
        self.assertIn("GEMINI_PREFLIGHT_REQUIRE_PASSED: \"true\"", workflow)
        self.assertIn("GEMINI_API_KEY_GEMINI_API: " + chr(36) + "{{ secrets.GEMINI_API }}", workflow)
        self.assertIn("GEMINI_API_KEY_PRIMARY: " + chr(36) + "{{ secrets.GEMINI_API_KEY }}", workflow)
        self.assertNotIn("print(key)", workflow)
        self.assertNotIn("print(secret", workflow)

    def test_pool_http_200_succeeds_when_legacy_aliases_fail(self):
        def post(url, headers=None, json=None, timeout=None):
            key = headers["x-goog-api-key"]
            if key == SECRET_POOL_A:
                return FakeResponse(200, ready_payload())
            if key == SECRET_PRIMARY:
                return FakeResponse(429, {"error": {"message": "rate limited"}})
            return FakeResponse(401, {"error": {"message": "invalid"}})

        environ = {
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_API_KEYS": SECRET_POOL_A,
            "GEMINI_API_KEY_GEMINI_API": SECRET_PRIMARY,
            "GEMINI_API_KEY_PRIMARY": SECRET_LEGACY,
            "GEMINI_PREFLIGHT_REQUIRE_PASSED": "true",
        }
        stdout = io.StringIO()
        with patch("sys.stdout", stdout):
            code = preflight.run_preflight(environ=environ, post=post, sleeper=lambda _: None)
        output = diagnostic_output(stdout.getvalue())
        self.assertEqual(code, 0)
        self.assertIn("GEMINI_API_KEYS[1]: attempt 1/3 HTTP 200", output)
        self.assertIn("passed using GEMINI_API_KEYS[1]", output)
        for secret in (SECRET_POOL_A, SECRET_PRIMARY, SECRET_LEGACY):
            self.assertNotIn(secret, output)

    def test_standalone_require_passed_fails_when_no_key_returns_http_200(self):
        def post(*_args, **_kwargs):
            return FakeResponse(429, {"error": {"message": "quota"}})

        environ = env_for("GEMINI_API")
        environ["GEMINI_PREFLIGHT_REQUIRE_PASSED"] = "true"
        stdout = io.StringIO()
        with patch("sys.stdout", stdout):
            code = preflight.run_preflight(environ=environ, post=post, sleeper=lambda _: None)
        output = diagnostic_output(stdout.getvalue())
        self.assertEqual(code, 1)
        self.assertIn("requires at least one live key to return HTTP 200", output)
        self.assertNotIn(SECRET_PRIMARY, output)


if __name__ == "__main__":
    unittest.main(verbosity=2)
