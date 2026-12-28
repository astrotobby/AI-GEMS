import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from guardrail_lab import mouse_control
from guardrail_lab.browser_agent import compact_snapshot, parse_agent_action
from guardrail_lab.model_router import ModelRouter


class ModelRouterTests(unittest.TestCase):
    def test_primary_route_alias_persists_and_resolves_for_agents(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "providers.json"
            router = ModelRouter(config_path=config_path, enable_huggingface=False)
            saved = router.save_route({
                "label": "Shared Qwen",
                "base_url": "http://127.0.0.1:9940",
                "model": "chanzera-primary",
            })
            selected = router.set_primary_route(saved["id"])
            self.assertEqual(selected["id"], saved["id"])
            self.assertEqual(router.get_primary_route_id(), saved["id"])
            self.assertEqual(router.resolve("chanzera-primary")["id"], saved["id"])
            self.assertEqual(router.resolve(None)["id"], saved["id"])

            router.save_route({
                "label": "Another model",
                "base_url": "https://example.com/v1",
                "model": "another-model",
            })
            persisted = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(persisted["primary_route_id"], saved["id"])
            self.assertEqual(len(persisted["routes"]), 2)

            self.assertTrue(router.delete_route(saved["id"]))
            self.assertEqual(router.get_primary_route_id(), "local-qwen")
            self.assertEqual(router.resolve("chanzera-primary")["id"], "local-qwen")

    def test_save_resolve_mask_and_delete_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            router = ModelRouter(config_path=Path(tmp) / "providers.json", enable_huggingface=False)
            saved = router.save_route({
                "label": "DeepSeek V3",
                "base_url": "https://api.deepseek.com/v1",
                "model": "deepseek-chat",
                "api_key": "sk-test-secret",
            })
            self.assertEqual(saved["kind"], "remote")
            self.assertTrue(saved["has_api_key"])
            self.assertNotIn("api_key", saved)
            self.assertEqual(saved["base_url"], "https://api.deepseek.com")

            public = router.list_public()
            self.assertEqual(len(public), 2)
            self.assertEqual(public[0]["id"], "local-qwen")
            self.assertEqual(public[1]["has_api_key"], True)
            self.assertNotIn("api_key", public[1])

            resolved = router.resolve(saved["id"])
            self.assertEqual(resolved["api_key"], "sk-test-secret")

            updated = router.save_route({
                "id": saved["id"],
                "label": "DeepSeek Chat",
                "base_url": "https://api.deepseek.com",
                "model": "deepseek-chat",
                "api_key": "",
            })
            self.assertTrue(updated["has_api_key"])
            self.assertEqual(router.resolve(saved["id"])["api_key"], "sk-test-secret")

            self.assertTrue(router.delete_route(saved["id"]))
            self.assertEqual(len(router.list_public()), 1)


class BrowserAgentTests(unittest.TestCase):
    def test_compact_snapshot_keeps_interactive_elements_only(self):
        raw = (
            "URL: https://example.com\n"
            "Title: Example\n"
            "Static decorative wrapper text that goes on without any role or ref\n"
            "button \"Sign in\" [ref=12]\n"
            "paragraph \"Footer copyright notice 2026\"\n"
            "textbox \"Search\" [ref=7]\n"
            "link \"Docs\" [ref=19]\n"
        )
        result = compact_snapshot(raw)
        self.assertIn("URL: https://example.com", result["text"])
        self.assertIn("[ref=12]", result["text"])
        self.assertIn("[ref=7]", result["text"])
        self.assertIn("[ref=19]", result["text"])
        self.assertNotIn("Footer copyright notice", result["text"])
        self.assertEqual(result["kept_elements"], 3)

    def test_parse_agent_action_handles_fenced_json_and_validates(self):
        action = parse_agent_action(
            "```json\n{\"action\":\"click\",\"ref\":\"12\",\"reason\":\"open menu\"}\n```"
        )
        self.assertEqual(action["action"], "click")
        self.assertEqual(action["ref"], "12")

        with self.assertRaises(ValueError):
            parse_agent_action('{"action":"click","ref":"not-a-number"}')

        with self.assertRaises(ValueError):
            parse_agent_action('{"action":"delete_everything"}')

    def test_mouse_easing_and_failsafe_detection(self):
        self.assertEqual(mouse_control._ease_in_out_cubic(0.0), 0.0)
        self.assertEqual(mouse_control._ease_in_out_cubic(1.0), 1.0)
        with patch.object(mouse_control, "IS_WINDOWS", True), \
             patch.object(mouse_control, "get_cursor_pos", return_value=(0, 0)):
            self.assertTrue(mouse_control.is_failsafe_triggered())
        with patch.object(mouse_control, "IS_WINDOWS", True), \
             patch.object(mouse_control, "get_cursor_pos", return_value=(500, 400)):
            self.assertFalse(mouse_control.is_failsafe_triggered())


if __name__ == "__main__":
    unittest.main()
