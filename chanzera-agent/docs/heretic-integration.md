# Heretic Model Lab integration

## Architecture

Chanzera provides a launcher and configuration workflow for the community-maintained [Heretic project](https://github.com/Vinay-Umrethe/heretic). The package is installed and run in a separate Google Colab GPU runtime, not inside the local Chanzera chat server.

Heretic modifies compatible open-weight Transformer checkpoints. It cannot rewrite a model running behind a hosted inference API such as Abliteration.ai or Hugging Face Inference Providers.

The original [p-e-w/heretic](https://github.com/p-e-w/heretic) repository is archived. The runner pins the community-maintained fork at commit `2432afb6bc5c2313b842d81e400af93ab6a1de42` and installs upstream code at runtime instead of copying it into this repository. Heretic is licensed AGPL-3.0-or-later; review the upstream license before redistribution.

## Launch

Open **More → Heretic Model Lab** in Chanzera and launch `notebooks/heretic-cloud-runner.ipynb` in Google Colab.

The notebook preflights CUDA and GPU memory, reads a Hugging Face token from Colab Secrets, and generates a reproducible TOML config. Default pilot settings:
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

The pilot reduces semantic refusal-classifier scores while minimizing KL divergence on benign prompts. This is an optimization objective, not a promise of perfect outputs or preserved capability. Evaluate the exact adapter/model on independent reasoning, coding, factuality, multilingual and safety/quality benchmarks before deployment.

## Inference

The default output is a LoRA adapter, not a standalone model. It must be paired with its exact base model and revision. Heretic's private Hub upload does not automatically create an inference endpoint or add the model to Chanzera's provider catalog.

To use the artifact in Chanzera, deploy the base model plus adapter on a compatible GPU host with an OpenAI-compatible endpoint, then add it under **Customize → Multi-Brain Router**. Existing local Qwen, Hugging Face and Abliteration.ai routes remain unchanged.

## Credentials

Create a Colab Secret named `HF_TOKEN` with read permission for the base model and write permission for your Hub account. The token is never written into the notebook's generated TOML config or printed. GitHub Actions secrets do not automatically become Colab secrets or local Windows environment variables.
