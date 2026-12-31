from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from guardrail_lab.coding_agent import OpenCodeAgent


class CodingAgentValidationTests(unittest.TestCase):
    def test_shared_provider_preserves_opencode_default_and_existing_providers(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "opencode.json"
            original = {
                "model": "amazon-bedrock/anthropic.claude-opus-4-6-v1",
                "providers": {"amazon-bedrock": {"name": "Amazon Bedrock"}},
                "default_agent": "build",
            }
            config_path.write_text(__import__("json").dumps(original), encoding="utf-8")
            agent = OpenCodeAgent(directory)
            with patch.object(OpenCodeAgent, "shared_provider_config_path", return_value=config_path), \
                 patch.object(agent, "ensure_started", return_value={}), \
                 patch.object(agent, "_request", return_value={"data": [{"id": "chanzera-shared"}]}):
                result = agent.configure_shared_brain_provider()
            updated = __import__("json").loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(updated["model"], original["model"])
            self.assertIn("amazon-bedrock", updated["providers"])
            self.assertEqual(updated["providers"]["chanzera-shared"]["settings"]["baseURL"], "http://127.0.0.1:9940/v1")
            self.assertIn({
                "action": "provider.use",
                "resource": "chanzera-shared",
                "effect": "allow",
            }, updated["policies"])
            self.assertEqual(result["model_ref"], "chanzera-shared/primary")

    def test_shared_session_switch_uses_nested_opencode_model_selection(self):
        agent = OpenCodeAgent(Path(tempfile.gettempdir()))
        calls = []
        def fake_request(method, path, payload=None, **kwargs):
            calls.append((method, path, payload))
            return None
        shared = {
            "provider_id": "chanzera-shared",
            "model_id": "primary",
            "model_ref": "chanzera-shared/primary",
        }
        with patch.object(agent, "configure_shared_brain_provider", return_value=shared), \
             patch.object(agent, "_request", side_effect=fake_request):
            result = agent.switch_session_to_shared_brain("ses_123")
        self.assertEqual(result["model_ref"], "chanzera-shared/primary")
        self.assertEqual(calls[0][0:2], ("POST", "/api/session/ses_123/model"))
        self.assertEqual(calls[0][2], {
            "model": {"providerID": "chanzera-shared", "id": "primary"},
        })

    def test_default_model_switch_uses_configured_global_default(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "opencode.json"
            config_path.write_text(
                '{"model":"amazon-bedrock/anthropic.claude-opus-4-6-v1"}',
                encoding="utf-8",
            )
            agent = OpenCodeAgent(directory)
            calls = []
            def fake_request(method, path, payload=None, **kwargs):
                calls.append((method, path, payload))
                return None
            with patch.object(OpenCodeAgent, "shared_provider_config_path", return_value=config_path), \
                 patch.object(agent, "_request", side_effect=fake_request):
                result = agent.switch_session_to_default_model("ses_123")
            self.assertEqual(result["model_ref"], "amazon-bedrock/anthropic.claude-opus-4-6-v1")
            self.assertEqual(calls[0][0:2], ("POST", "/api/session/ses_123/model"))
            self.assertEqual(calls[0][2], {
                "model": {
                    "providerID": "amazon-bedrock",
                    "id": "anthropic.claude-opus-4-6-v1",
                },
            })

    def test_workspace_accepts_existing_absolute_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            result = OpenCodeAgent.validate_workspace(directory)
            self.assertEqual(result, Path(directory).resolve())

    def test_workspace_rejects_relative_path(self):
        with self.assertRaises(ValueError):
            OpenCodeAgent.validate_workspace("relative/project")

    def test_workspace_rejects_missing_path(self):
        with self.assertRaises(ValueError):
            OpenCodeAgent.validate_workspace(str(Path(tempfile.gettempdir()) / "chanzera-missing-workspace"))

    def test_workspace_rejects_file_path(self):
        with tempfile.NamedTemporaryFile() as handle:
            with self.assertRaises(ValueError):
                OpenCodeAgent.validate_workspace(handle.name)

    def test_session_id_accepts_opencode_ids(self):
        self.assertEqual(
            OpenCodeAgent._validate_session_id("ses_d4281be23ffefuXbb904Rk3GnZ"),
            "ses_d4281be23ffefuXbb904Rk3GnZ",
        )

    def test_session_id_rejects_path_characters(self):
        with self.assertRaises(ValueError):
            OpenCodeAgent._validate_session_id("../../other-session")

    def test_session_id_rejects_empty_id(self):
        with self.assertRaises(ValueError):
            OpenCodeAgent._validate_session_id("")

    def test_data_unwraps_v2_response(self):
        payload = {"data": [{"type": "assistant", "content": []}]}
        self.assertEqual(OpenCodeAgent._data(payload), payload["data"])


if __name__ == "__main__":
    unittest.main()
