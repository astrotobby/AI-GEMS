# Heretic Model Lab integration

## Architecture

Chanzera provides a launcher and configuration workflow for the community-maintained [Heretic project](https://github.com/Vinay-Umrethe/heretic). The package is installed and run in a separate Google Colab GPU runtime, not inside the local Chanzera chat server.

Heretic modifies compatible open-weight Transformer checkpoints. It cannot rewrite a model running behind a hosted inference API such as Abliteration.ai or Hugging Face Inference Providers.

The original [p-e-w/heretic](https://github.com/p-e-w/heretic) repository is archived. The runner pins the community-maintained fork at commit `2432afb6bc5c2313b842d81e400af93ab6a1de42` and installs upstream code at runtime instead of copying it into this repository. Heretic is licensed AGPL-3.0-or-later; review the upstream license before redistribution.

## Launch

Open **More → Heretic Model Lab** in Chanzera and launch `notebooks/heretic-cloud-runner.ipynb` in Google Colab.

The notebook preflights CUDA and GPU memory, reads a Hugging Face token from Colab Secrets, creates a private output repository under the authenticated Hub username by default, loads separate refusal-reduction and general-capability prompt datasets, and generates a reproducible TOML config. It does not require a minimum number of benign false refusals before optimization. Default pilot settings:
- Qwen3-4B-Instruct-2507
- 4-bit quantization
- ARA modifier (MPOA is an optional switch)
- Semantic BERT refusal classifier plus KL-divergence preservation scorer
- 30 Optuna trials, with smaller prompt samples
- Private Hugging Face upload, adapter export

Increase trials and model size only after checking the available accelerator's memory.

## Hardware

The local workstation (Intel i3-6100U, Intel HD 520, 7.91 GB RAM) is a controller, not a suitable Heretic compute host. Do not install Heretic's PyTorch/Transformers stack into the local gateway. GPU availability in Colab varies by account and runtime and is measured inside the notebook.

## Scoring and quality

Heretic directly optimizes the refusal-classifier score over its broader refusal-evaluation prompt set and uses that same domain as ARA's undesirable-response (bad_prompts) input. A separate harmless/general prompt set supplies ARA's good_prompts, while KL divergence measures drift from the base model on general prompts. No additional Chanzera refusal policy or custom guardrail layer is inserted into the modified checkpoint. This is actual model-weight modification through ARA/abliteration parameter optimization, not conventional from-scratch training. A lower refusal score does not guarantee preserved reasoning or coding ability; benchmark the exact adapter for helpfulness, reasoning, coding, factuality, multilingual behaviour and tool-call validity before deployment.

## Inference

The default output is a LoRA adapter, not a standalone model. It must be paired with its exact base model and revision. Heretic's private Hub upload does not automatically create an inference endpoint or add the model to Chanzera's provider catalog.

To use the artifact in Chanzera, deploy the base model plus adapter on a compatible GPU host with an OpenAI-compatible endpoint, then add it under **Customize → Multi-Brain Router**. Existing local Qwen, Hugging Face and Abliteration.ai routes remain unchanged.

## Shared primary brain integration

Chanzera now exposes one persistent **Shared Primary Brain** route across chat and the autonomous browser agent. Choose the underlying route in **Customize → Multi-Brain Router → Shared primary brain**. The selection is stored with the provider-route configuration; chat and browser tasks resolve the chanzera-primary alias to that concrete route. Newly added hosted GPU endpoints can become the primary brain without changing the local model.

OpenCode is integrated per coding session. Select **Use Chanzera Primary Brain for this coding session** in the Coding Agent panel to route that session through the Chanzera OpenAI-compatible gateway at http://127.0.0.1:9940/v1. Chanzera registers a chanzera-shared OpenCode provider and adds a narrowly scoped provider.use allow rule when the active OpenCode profile uses a default-deny provider policy. The existing OpenCode default model and other providers are preserved. With the checkbox unchecked, coding prompts restore that session to the model configured as OpenCode's default.

The primary selector changes routing, not model quality. Until the Heretic notebook has completed on a GPU, the local Qwen3-0.6B abliterated model remains the available local primary route and is only a small pilot. The trained adapter must first be uploaded, deployed with its exact base model, and added as an OpenAI-compatible route. Evaluate actual tool execution and verified task completion before relying on it for complex autonomous work.

## Credentials

Create a Colab Secret named `HF_TOKEN` with read permission for the base model and write permission for your Hub account. The token is never written into the notebook's generated TOML config or printed. GitHub Actions secrets do not automatically become Colab secrets or local Windows environment variables.
