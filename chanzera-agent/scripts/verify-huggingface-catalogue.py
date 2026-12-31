from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from guardrail_lab.huggingface import HuggingFaceInferenceProvider

provider = HuggingFaceInferenceProvider(timeout=25)
status = provider.status(refresh=True)

if status["token_source"] == "missing":
    print("HF_CATALOGUE_CHECK=SKIPPED (no Hugging Face credential provided)")
    raise SystemExit(0)

if not status["connected"]:
    print("HF_CATALOGUE_CHECK=FAILED")
    print("HF_CATALOGUE_ERROR=" + str(status.get("error") or "unknown error"))
    raise SystemExit(1)

print("HF_CATALOGUE_CHECK=OK")
print("HF_TOKEN_SOURCE=" + str(status["token_source"]))
print("HF_MODELS_AVAILABLE=" + str(status["models_available"]))
