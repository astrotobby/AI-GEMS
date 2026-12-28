import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from guardrail_lab.local_api import (
    build_upstream_url,
    forward_headers,
    health_payload,
    rewrite_model_request_body,
)


class LocalApiTests(unittest.TestCase):
    def test_chat_completion_routes_to_local_model_server(self):
        self.assertEqual(
            build_upstream_url("/v1/chat/completions"),
            "http://127.0.0.1:9932/v1/chat/completions",
        )

    def test_models_endpoint_is_forwarded(self):
        self.assertEqual(
            build_upstream_url("/v1/models"),
            "http://127.0.0.1:9932/v1/models",
        )

    def test_non_api_path_is_not_forwarded(self):
        with self.assertRaises(ValueError):
            build_upstream_url("/health")

    def test_only_transport_headers_are_forwarded(self):
        incoming = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "Authorization": "Bearer local-test",
            "Host": "127.0.0.1:9940",
            "Content-Length": "123",
            "Cookie": "not-forwarded",
        }
        result = forward_headers(incoming)
        self.assertEqual(result["Content-Type"], "application/json")
        self.assertEqual(result["Accept"], "text/event-stream")
        self.assertEqual(result["Authorization"], "Bearer local-test")
        self.assertNotIn("Host", result)
        self.assertNotIn("Cookie", result)

    def test_local_route_key_is_rewritten_to_actual_llama_alias(self):
        import json
        body = {"model": "local-qwen", "messages": [{"role": "user", "content": "hello"}]}
        selected = {
            "id": "local-qwen",
            "kind": "local",
            "model": "qwen3-0.6b-heretic-abliterated",
        }
        rewritten = json.loads(rewrite_model_request_body(body, selected))
        self.assertEqual(rewritten["model"], "qwen3-0.6b-heretic-abliterated")
        self.assertEqual(rewritten["messages"], body["messages"])

    def test_huggingface_route_applies_only_advertised_reasoning_effort(self):
        import json
        body = {"model": "hf-deepseek", "reasoning_effort": "xhigh", "messages": []}
        selected = {
            "id": "hf-deepseek",
            "kind": "huggingface",
            "model": "deepseek-ai/DeepSeek-V4.1-Flash",
            "reasoning_efforts": ["max", "high", "low", "none"],
            "reasoning_default": "high",
        }
        rewritten = json.loads(rewrite_model_request_body(body, selected))
        self.assertEqual(rewritten["model"], "deepseek-ai/DeepSeek-V4.1-Flash")
        self.assertEqual(rewritten["reasoning_effort"], "high")

    def test_health_reports_no_external_classifier(self):
        result = health_payload(True)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["moderation"], "disabled")
        self.assertFalse(result["classifier_backend"])
        self.assertTrue(result["upstream_backend"])


if __name__ == "__main__":
    unittest.main()
