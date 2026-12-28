import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from guardrail_lab.huggingface import HuggingFaceInferenceProvider
from guardrail_lab.model_router import ModelRouter


class FakeHuggingFace:
    def routes(self):
        return [{
            "id": "hf-deepseek-ai-deepseek-v4-1-flash",
            "label": "deepseek-ai/DeepSeek-V4.1-Flash · Hugging Face",
            "base_url": "https://router.huggingface.co",
            "model": "deepseek-ai/DeepSeek-V4.1-Flash",
            "api_key": "hf-test-secret",
            "kind": "huggingface",
            "provider_count": 2,
            "reasoning_efforts": ["max", "high", "low", "none"],
            "context_length": 1048576,
        }]

    def status(self, refresh=False):
        return {"connected": True, "models_available": 1, "error": ""}


class HuggingFaceModelTests(unittest.TestCase):
    def test_provider_route_is_openai_compatible_and_keeps_token_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            router = ModelRouter(
                config_path=Path(tmp) / "providers.json",
                huggingface_provider=FakeHuggingFace(),
            )
            public = router.list_public()
            hf = next(item for item in public if item["kind"] == "huggingface")
            self.assertEqual(hf["model"], "deepseek-ai/DeepSeek-V4.1-Flash")
            self.assertEqual(hf["base_url"], "https://router.huggingface.co")
            self.assertEqual(hf["provider_count"], 2)
            self.assertEqual(hf["reasoning_efforts"], ["max", "high", "low", "none"])
            self.assertNotIn("api_key", hf)
            self.assertNotIn("hf-test-secret", str(public))
            resolved = router.resolve(hf["id"])
            self.assertEqual(resolved["api_key"], "hf-test-secret")

    def test_huggingface_model_order_prioritizes_reasoning_recommendations(self):
        provider = HuggingFaceInferenceProvider()
        source = [
            {"id": "zai-org/GLM-5.4", "providers": []},
            {"id": "deepseek-ai/DeepSeek-V4.1-Flash", "providers": []},
            {"id": "other/Model", "providers": []},
        ]
        priority = {model_id: index for index, model_id in enumerate(provider.PREFERRED_MODELS)} if hasattr(provider, "PREFERRED_MODELS") else None
        with patch("guardrail_lab.huggingface.get_huggingface_token", return_value=("hf-fake", "test")):
            with patch.object(provider, "_fetch_models", return_value=source):
                ordered = provider.list_models(force_refresh=True)
        self.assertEqual(ordered[0]["id"], "deepseek-ai/DeepSeek-V4.1-Flash")
        self.assertEqual(len(ordered), 3)

    def test_ai_gems_hugging_face_api_environment_secret_is_supported(self):
        provider = HuggingFaceInferenceProvider()
        with patch.dict("os.environ", {"HUGGING_FACE_API": "hf-from-ai-gems"}, clear=True):
            from guardrail_lab.huggingface import get_huggingface_token
            token, source = get_huggingface_token()
        self.assertEqual(token, "hf-from-ai-gems")
        self.assertEqual(source, "environment")

    def test_missing_token_produces_no_provider_routes(self):
        provider = HuggingFaceInferenceProvider()
        with patch("guardrail_lab.huggingface.get_huggingface_token", return_value=("", "missing")):
            self.assertEqual(provider.routes(), [])
            status = provider.status()
        self.assertFalse(status["connected"])
        self.assertEqual(status["models_available"], 0)

    def test_model_metadata_carries_live_providers_and_reasoning_effort(self):
        provider = HuggingFaceInferenceProvider()
        with patch("guardrail_lab.huggingface.get_huggingface_token", return_value=("hf-fake", "test")):
            with patch.object(provider, "_fetch_models", return_value=[{
                "id": "deepseek-ai/DeepSeek-V4.1-Flash",
                "providers": ["together"],
                "provider_count": 1,
                "reasoning_efforts": ["max", "high", "low", "none"],
                "context_length": 1048576,
            }]):
                routes = provider.routes()
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0]["reasoning_efforts"], ["max", "high", "low", "none"])
        self.assertEqual(routes[0]["api_key"], "hf-fake")


if __name__ == "__main__":
    unittest.main()
