# Chanzera.ai Agent

Chanzera.ai is a local-first AI workspace with a coding agent, browser automation,
MCP tool connections, and a multi-model selector backed by Hugging Face Inference
Providers.

This directory contains the versioned application source. Runtime credentials,
model weights, local SQLite data, logs, caches and user configuration stay outside
the repository.

## Capabilities

- **Chat and model selection:** local Qwen plus the live Hugging Face Inference
  Providers catalogue. The currently authenticated account returns 108 models,
  including DeepSeek V4.1 Flash, Qwen4-35B-A3B, Qwen3.8-27B, Qwen3.5-9B,
  GLM-5.4 and Kimi K3.1 Pro.
- **Reasoning control:** High, Max, Low and Off options. Chanzera checks each
  hosted model's advertised reasoning options and only forwards supported values.
- **Coding Agent:** OpenCode Build sessions with project-scoped workspaces,
  file editing, shell execution, tests, and the user's installed OpenCode tools.
- **Connectors:** OpenCode MCP catalog for GitHub, Gmail, Drive, Docs, Sheets,
  Calendar, Tasks, Slides, Chat, People and custom HTTPS MCP servers. Connection
  state comes from the running OpenCode service, not from config-file presence.
- **Browser:** Bing/Brave search, page reading, and visible control of the existing
  Chrome profile through the installed browser bridge.
- **Workspace:** local conversations, Library, Notebooks, schedules, Customize,
  voice dictation, and a dedicated Connectors workspace.
- **Images:** image generation remains paused.

## Runtime topology

| Service | Address | Role |
|---|---|---|
| Chanzera API/UI | http://127.0.0.1:9940 | Local application and model gateway |
| Local Qwen inference | http://127.0.0.1:9932 | Default local model |
| OpenCode | http://127.0.0.1:28894 | Coding agent and MCP host |

All three services bind to loopback by default. The AI-GEMS repository is the
versioned source of truth; it is not the inference runtime.

## Hugging Face model routing

The model catalogue is fetched from
https://router.huggingface.co/v1/models. Chat completions use
https://router.huggingface.co/v1/chat/completions.

The application obtains the token from the current Windows user's Hugging Face
CLI login (HF_TOKEN, HUGGINGFACE_HUB_TOKEN, HUGGING_FACE_API, huggingface_hub.get_token(),
or the standard %USERPROFILE%\.cache\huggingface\token file). The AI-GEMS GitHub
Actions secret is named HUGGING_FACE_API and is mapped to HF_TOKEN in CI.
GitHub Actions injects it into the optional, read-only catalogue verification
step. The secret is used only in memory for outbound requests. It is never
serialized into providers.json, returned by the API, written to browser storage,
or logged.

Run hf auth login once for the Windows account that runs Chanzera if no token is
already cached. Use a fine-grained token with the Inference Providers permission.
Hosted requests may consume Hugging Face credits or incur provider billing. The
catalogue is cached for five minutes and can be refreshed from Customize. A
successful catalogue request proves authentication and model discovery only; it
does not prove hosted inference billing is active. Hugging Face returned HTTP 402
for the first DeepSeek V4.1 Flash inference request on this account. Model serving
requires a verified payment card (3-D Secure) or prepaid Inference Providers
credits at https://huggingface.co/settings/billing/payment. CI checks catalogue
access only and never sends paid inference requests.

The selector lists only models actually served by the Inference Providers router.
A community GGUF repo tagged abliterated, heretic or uncensored does not
automatically become available there. A custom community model needs a dedicated
Hugging Face Inference Endpoint or a compatible local server; add that
OpenAI-compatible endpoint through Customize → Multi-Brain Router.

### Research shortlist for community abliterated models

| Model | Intended role | Constraint |
|---|---|---|
| [Qwen3.8-27B RVN Heretic](https://huggingface.co/0bserverx/Qwen3.8-27B-Heretic-Abliterated-Uncensored-GGUF) | Leading high-capability abliterated candidate for a dedicated GPU endpoint | 27B model; too large for this 8 GB workstation |
| [Qwen4-35B-A3B Abliterated](https://huggingface.co/SC117/Qwen4-35B-A3B-abliterated-UD-GGUF) | Newer MoE reasoning candidate | Recommended UD-Q4_K_M download is about 35.18 GB |
| [Qwen3.5-4B MPOA Heretic](https://huggingface.co/richardyoung/Qwen3.5-4B-MPOA-heretic-GGUF) | Smaller local experiment | Several GB of model memory required; not loaded while free RAM is around 1 GB |

The Qwen3.8 RVN model card reports 0–1 refusals in its own 100-prompt
evaluation. The Qwen3.5-4B Heretic study reports full-precision measurements;
those are not equivalent to quantized GGUF behavior. These are research
measurements, not guarantees. No hosted model in the current 108-model
Inference Providers catalogue is explicitly tagged abliterated/Heretic.

## Abliteration.ai model routing

Chanzera supports the OpenAI-compatible Abliteration.ai API. It discovers the
model IDs enabled for the API key through the authenticated /v1/models endpoint
and routes chat completions through /v1/chat/completions.

Set ABLITERATION_API, ABLITERATION_API_KEY, or ABLIT_KEY in the environment of
the Chanzera process. The application keeps the key server-side, does not return
it in /models/routes, and does not write it into browser storage or the public
repository. The AI-GEMS Actions secret is named ABLITERATION_API; CI maps it to
the same runtime variable and performs a read-only model-catalogue check. GitHub
Actions secrets are not automatically available to a local Windows process, so
local Chanzera must receive the key in its own process environment. The
catalogue check does not submit chat completions or consume inference tokens.

The provider currently documents models such as arlen-1 and abliterated-model.
Chanzera uses exact model IDs returned by the account's model catalogue. Review
the provider pricing page before sending generation requests.

## Tool connectors and OAuth

OpenCode owns MCP transport and OAuth. Chanzera reads live connection status
from the OpenCode API and exposes add/connect/disconnect/remove actions. OAuth
credentials and provider tokens remain in the user's OpenCode/Hugging Face
configuration, never in this directory.

GitHub and Google Workspace services are registered through the OpenCode MCP
configuration. Some providers may require the user to finish OAuth consent in
OpenCode and enable the relevant API in the provider's console.

## Local development

Requirements: Python 3.11+, Node.js (for the browser bundle syntax check), the
existing local Qwen server on port 9932, and OpenCode 2.4.2+ on port 28894.

From PowerShell:

    cd chanzera-agent
    python -m unittest discover -s tests -q
    python .\scripts\validate-chanzera-build.py
    .\run-local.ps1

Open http://127.0.0.1:9940/ in the existing Chrome profile.

## Security boundary

This repository is public. Commit source code, tests, UI assets and non-secret
configuration only. Do not commit access tokens, OAuth blobs, local databases,
conversation history, logs, model weights or Hugging Face caches. Review
.gitignore before adding new files. Rotate a credential if it is ever committed.
