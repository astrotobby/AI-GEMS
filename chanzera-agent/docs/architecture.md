# Chanzera.ai Agent Architecture

The Chanzera API (9940) serves the web workspace, local OpenAI-compatible model
gateway, browser routes, coding-agent session APIs and connector APIs.

- ModelRouter selects the local Qwen model, user-configured OpenAI-compatible
  remote models, or Hugging Face Inference Provider models. It recognises the
  workstation Hugging Face CLI token and the AI-GEMS `HUGGING_FACE_API` secret
  when injected as an environment variable.
- HuggingFaceInferenceProvider reads the user's existing HF CLI token and
  discovers models from router.huggingface.co/v1/models. It caches model metadata
  for five minutes and keeps credentials out of the route catalogue returned to
  the browser.
- OpenCodeAgent controls the local OpenCode Build Agent on port 28894.
- ConnectorManager reads OpenCode MCP status and manages user-level MCP
  configuration for GitHub, Google Workspace and custom HTTPS services.
- ChromeBrowserBridge uses the user's existing Chrome profile via Ui.Vision.

AI-GEMS contains this source code under chanzera-agent/. User tokens, OAuth
credentials, local state and model weights remain in the user's profile, outside
the repository. The repository is public, so no private data should be committed.
