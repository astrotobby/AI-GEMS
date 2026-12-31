import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from guardrail_lab.abliteration import AbliterationAPIProvider, get_abliteration_api_key
from guardrail_lab.model_router import ModelRouter


class AbliterationTests(unittest.TestCase):
    def test_ai_gems_secret_alias_is_supported(self):
        provider = AbliterationAPIProvider()
        with patch.dict(os.environ, {"ABLITERATION_API": "ablit-test-secret"}, clear=True):
            token, source = get_abliteration_api_key()
            self.assertEqual(token, "ablit-test-secret")
            self.assertEqual(source, "ABLITERATION_API")
            with patch.object(provider, "_fetch_models", return_value=[
                {"id": "arlen-1", "label": "arlen-1"},
                {"id": "abliterated-model", "label": "abliterated-model"},
            ]):
                routes = provider.routes()
            self.assertEqual(routes[0]["model"], "arlen-1")
            self.assertEqual(routes[0]["kind"], "abliteration")
            self.assertEqual(routes[0]["base_url"], "https://api.abliteration.ai")
            self.assertEqual(routes[0]["api_key"], "ablit-test-secret")

    def test_missing_key_hides_hosted_routes(self):
        provider = AbliterationAPIProvider()
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(get_abliteration_api_key(), ("", "missing"))
            self.assertEqual(provider.routes(), [])
            status = provider.status()
        self.assertFalse(status["connected"])
        self.assertEqual(status["models_available"], 0)

    def test_model_router_keeps_abliteration_key_private(self):
        class FakeAbliteration:
            def routes(self):
                return [{
                    "id": "ablit-arlen-1",
                    "label": "arlen-1 · Abliteration.ai",
                    "base_url": "https://api.abliteration.ai",
                    "model": "arlen-1",
                    "api_key": "ablit-never-public",
                    "kind": "abliteration",
                }]

        with tempfile.TemporaryDirectory() as tmp:
            router = ModelRouter(
                config_path=Path(tmp) / "providers.json",
                enable_huggingface=False,
                abliteration_provider=FakeAbliteration(),
            )
            public = router.list_public()
            hosted = next(item for item in public if item["kind"] == "abliteration")
            self.assertEqual(hosted["model"], "arlen-1")
            self.assertTrue(hosted["has_api_key"])
            self.assertNotIn("api_key", hosted)
            self.assertNotIn("ablit-never-public", str(public))
            self.assertEqual(router.resolve("ablit-arlen-1")["api_key"], "ablit-never-public")


if __name__ == "__main__":
    unittest.main()
