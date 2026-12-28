from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from guardrail_lab.abliteration import AbliterationAPIProvider, get_abliteration_api_key

key, source = get_abliteration_api_key()
if not key:
    print("ABLITERATION_CATALOGUE=SKIPPED (no credential)")
    raise SystemExit(0)

provider = AbliterationAPIProvider(timeout=20)
models = provider.list_models(force_refresh=True)
if not models:
    print("ABLITERATION_CATALOGUE=FAILED")
    print("ABLITERATION_ERROR=" + (provider._last_error or "model catalogue returned no models")[:500])
    raise SystemExit(1)

print("ABLITERATION_CATALOGUE=OK")
print("ABLITERATION_KEY_SOURCE=" + source)
print("ABLITERATION_MODELS_AVAILABLE=" + str(len(models)))
print("ABLITERATION_MODEL_IDS=" + ",".join(item["id"] for item in models[:20]))
