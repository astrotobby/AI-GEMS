# Model Catalogue and Selection

## Hosted model catalogue

Chanzera calls the Hugging Face OpenAI-compatible models endpoint:
https://router.huggingface.co/v1/models

Current model options are discovered at runtime. The preferred reasoning choices
are sorted to the top of the selector:
- deepseek-ai/DeepSeek-V4.1-Flash
- Qwen/Qwen4-35B-A3B
- Qwen/Qwen3.8-27B
- Qwen/Qwen3.5-9B
- zai-org/GLM-5.4
- moonshotai/Kimi-K3.1-Pro

The list is not an allowlist of all Hugging Face repositories. It reflects the
models served by Inference Providers, and is cached for five minutes. The
selector shows the number of live providers and reasoning-effort metadata.
Provider routing is performed by Hugging Face and may change as provider
availability changes.

The account's catalogue query succeeded, but its first real inference request
returned HTTP 402: Hugging Face requires a verified payment card with 3-D Secure
or prepaid Inference Providers credits. A catalogue listing is not proof that
paid inference is enabled. CI performs only the non-inference catalogue check.

## Community abliterated candidates

The community model repositories below are not listed by the current
serverless model endpoint. They need a dedicated inference endpoint or local
GGUF runtime:

- https://huggingface.co/0bserverx/Qwen3.8-27B-Heretic-Abliterated-Uncensored-GGUF
- https://huggingface.co/SC117/Qwen4-35B-A3B-abliterated-UD-GGUF
- https://huggingface.co/richardyoung/Qwen3.5-4B-MPOA-heretic-GGUF

Do not infer quantized behavior from BF16/full-precision measurements. Re-test
the exact quant, template, context setting and runtime before making a selection.

## Authentication

The provider uses the existing local Hugging Face CLI token or an injected
credential. It discovers HF_TOKEN, HUGGINGFACE_HUB_TOKEN, HUGGING_FACE_API,
huggingface_hub.get_token(), or the standard Hugging Face token file. AI-GEMS
stores the secret under HUGGING_FACE_API; GitHub Actions maps it to HF_TOKEN
only for the catalogue verification step. The token value must never be exposed
to the web UI, logged, or committed.
