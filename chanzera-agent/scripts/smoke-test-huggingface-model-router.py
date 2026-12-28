from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from guardrail_lab.model_router import ModelRouter

router = ModelRouter()
status = router.huggingface.status(refresh=True)
print("HF_CONNECTED=" + str(status["connected"]))
print("HF_MODELS_AVAILABLE=" + str(status["models_available"]))
print("HF_TOKEN_SOURCE=" + str(status["token_source"]))
print("HF_ERROR=" + str(status["error"]))
routes = router.list_public()
hf = [item for item in routes if item["kind"] == "huggingface"]
print("ROUTER_HF_ROUTES=" + str(len(hf)))
for route in hf[:12]:
    print(
        route["id"] + "|" + route["model"] +
        "|providers=" + str(route.get("provider_count", 0)) +
        "|reasoning=" + ",".join(route.get("reasoning_efforts", []))
    )
for wanted in (
    "deepseek-ai/DeepSeek-V4.1-Flash",
    "Qwen/Qwen4-35B-A3B",
    "Qwen/Qwen3.8-27B",
    "Qwen/Qwen3.5-9B",
):
    match = next((item for item in hf if item["model"] == wanted), None)
    print("FOUND_" + wanted + "=" + str(match is not None))
    if match:
        resolved = router.resolve(match["id"])
        print("RESOLVED_" + wanted + "=" + str(resolved["base_url"] == "https://router.huggingface.co"))
        print("CREDENTIAL_PRIVATE_" + wanted + "=" + str(bool(resolved.get("api_key"))))
