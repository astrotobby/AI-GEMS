# Secrets and variables

Everything the automation needs, grouped by what it unlocks. Nothing here is
stored in the repository: the Worker reads `env` first (see
`src/lib/secrets.js`) and the workflows read `secrets.*` / `vars.*`.

> Rule: if a name appears in this file it must never appear as a value in a
> committed file. `config.js`, `whop-clipper/config.toml` and
> `whop-clipper/state/*` are public.

## Worker (Cloudflare, not GitHub)

| Name | Where | Required | Purpose |
|---|---|---|---|
| `DASHBOARD_TOKEN` | `wrangler secret put` | yes for analytics | Bearer/`?token=` for `/analytics/dashboard`. Fails closed (503) while unset or a `REPLACE_…` placeholder. |
| `INGEST_TOKEN` | `wrangler secret put` | yes for video pages + purchase webhooks | `/mz/video-upsert` and `/mz/purchased`. |

## YouTube publication

| Secret | Required | Notes |
|---|---|---|
| `YOUTUBE_OAUTH_ASTRO_TOBBY_JSON` / `YOUTUBE_OAUTH_DIJITOL_NOMAD_JSON` | **yes** | Durable, encrypted per-channel OAuth blobs; restored by `.github/scripts/youtube_oauth_secret_storage.py --restore`. |
| `YOUTUBE_CLIENT_ID` / `YOUTUBE_CLIENT_SECRET` | **yes** | Default OAuth app used for refresh. Each durable `YOUTUBE_OAUTH_<CHANNEL>_JSON` blob also stores the issuing `client_id` / `client_secret`, so Astro Tobby and DIJITOL NOMAD can use different OAuth clients. |
| `YOUTUBE_REFRESH_TOKEN_ASTRO_TOBBY` / `_DIJITOL_NOMAD` | recommended | Direct refresh tokens; the pipeline also accepts the alias names below. |
| `REFRESHTOKEN_DIJITOLNOMAD`, `YOUTUBE_REFRESH_TOKEN`, `CLIENT_ID`, `CLIENT_SECRET`, `YOUTUBECLIENT_ID`, `YOUTUBECLIENT_SECRET`, `YOUTUBECLIENT_SECTRET` | optional | **Legacy aliases** still read by `whop-clipper/clipper/publish.py`. Keep them only while a workflow references them; the misspelt `YOUTUBECLIENT_SECTRET` is historical, not a typo you should introduce. |
| `YOUTUBE_COOKIES_B64` / `YOUTUBE_COOKIES` | optional | Only for the yt-dlp fallback in `source-shorts.yml` when no permanent source release exists. |
| `YOUTUBE_SECRETS_MIGRATION_TOKEN` | recommended | Fine-grained token with Secrets: write. Used by `migrate-youtube-oauth-secrets.yml`, re-auth flows, and automated refresh paths to write `YOUTUBE_OAUTH_<CHANNEL>_JSON` back when Google rotates a refresh token. |

## Long-form text / research / visuals

| Secret | Required | Notes |
|---|---|---|
| `MANUS_API_KEY_1..4` | one of the text providers | Four-account Manus Lite ensemble for source audit, outline, draft, review. |
| `OPENROUTER_API_KEY` (alias `OPENROUTER_API`) | one of the text providers | Free routes only; paid routes require `ALLOW_PAID_OPENROUTER_FALLBACK`. |
| `OPENCODE_API_KEY` | one of the text providers | Zero-cost fallback CLI. |
| `GEMINI_API_KEY` | optional | Passed to generation only after `gemini-api-preflight` succeeds. |
| `EXPLABS_API_KEY` / `EXPERIENTIAL_API(_KEY)`, `XKIRO_API(_KEY)` | optional | Extra free gateways; verified by `provider-gateway-smoke.yml`. |
| `COVERR_API_KEY` (+ `_2`/`2` alias), `PEXELS_API_KEY` (alias `PEXELS_API`), `PIXABAY_API_KEY` (alias `PIXABAY_API`) | optional | Stock footage/image sources. |
| `FIRECRAWL_API_KEY` | optional | Research adapter; inert unless `FIRECRAWL_ENABLED=true`. |
| `HIGGSFILED_API` | optional | `higgsfield-api-preflight.yml` only. |
| `RUNWARE_API_KEY` / `RUNWARE_API` | optional | `provider-api-eligibility-readonly.yml` only. |
| `KLING_API_KEYS` | optional | Comma-separated Kling key pool for the influencer pipeline. |
| `ELEVENLABS_API_KEY` / `ELEVENLABS_VOICE_ID` | **not used** | Paid TTS is disabled (`ALLOW_PAID_ELEVENLABS_TTS=false`); kept for the repair workflow only. |
| `NVIDIA_API_KEY` | **deliberately empty** | Paid NVIDIA TTS disabled. |

## Shorts

| Secret | Required | Notes |
|---|---|---|
| `YOUTUBE_OAUTH_*_JSON` | **yes** | Same durable credentials as long-form. |
| `YOUTUBE_COOKIES_B64` / `YOUTUBE_COOKIES` | optional | yt-dlp fallback only. |

## Whop clipper

| Secret | Required | Notes |
|---|---|---|
| `COMPOSIO_API_KEY` / `COMPOSIO_USER_ID` | yes for Instagram/TikTok | Composio connections. |
| `WHOP_TOKEN` | optional | Direct API mode; the connector route (`whop_via = "connector"`) is the supported path — see `whop-clipper/CONNECTOR_TASK.md`. |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | recommended | Run reports and review handoff. |
| `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN` | optional | Script writing and clip selection; falls back to a free transcript heuristic. |
| `TIKTOK_CLIENT_KEY` / `TIKTOK_CLIENT_SECRET`, `UGC_AFRICA_API_KEY`, `YTDLP_COOKIES_TXT` | optional | Additional platforms/sources. |
| `ASTRO_BLOG_DISPATCH_TOKEN` | optional | Social relay in `dispatch-published-longform-social.yml`. |

## Chanzera.ai Agent (local user credentials)

Chanzera is packaged in `chanzera-agent/`, but its runtime authentication is
intentionally separate from this public repository:

| Credential | Where it lives | Required |
|---|---|---|
| `HUGGING_FACE_API` | GitHub Actions secret; mapped to `HF_TOKEN` in Chanzera CI. Local Chanzera uses HF CLI cache or `HF_TOKEN` / `HUGGINGFACE_HUB_TOKEN` / `HUGGING_FACE_API` environment variable | Required for hosted Hugging Face model discovery/inference; local Qwen works without it |
| OpenCode MCP OAuth grants | OpenCode user-level configuration and state on the workstation | Required separately for each connected provider |
| OpenCode local API password | `%LOCALAPPDATA%\Chanzera.ai\opencode-server.json` | Generated and stored locally by the Chanzera launcher |
| Custom model API keys | Local Chanzera user config under `%LOCALAPPDATA%\Chanzera.ai\providers.json` | Optional for custom OpenAI-compatible providers |

The AI-GEMS repository already has a GitHub Actions secret named
`HUGGING_FACE_API` (verified by secret name on 2026-12-28; its value was not read).
The Chanzera provider accepts this exact environment-variable name. The dedicated
CI workflow maps `secrets.HUGGING_FACE_API` to `HF_TOKEN` for a read-only model
catalogue check and reports only whether the connection worked and how many
models are available. The local Chanzera process still uses the workstation's
Hugging Face CLI token unless the same environment variable is explicitly set.
GitHub Actions secrets are not automatically exposed to a separate local process;
do not copy the secret value into the repository or a local source file.

Never copy the local Hugging Face token, OpenCode config, OAuth blobs, model
provider keys, local databases or model weights into `chanzera-agent/`.

## Repository variables (`vars.*`)

| Variable | Default | Effect |
|---|---|---|
| `LONGFORM_LIVE_ENABLED` | `false` | **Master live-publish switch** for both long-form and Shorts. Every upload job checks it; leave it `false` unless you intend to publish. |
| `CLIPPER_MODE` | `auto` | `review` stops before publishing. |
| `LONGFORM_MODEL`, `GEMINI_MODEL`, `GEMINI_FALLBACK_MODELS` | model ids | Text model selection. |
| `OPENROUTER_MODEL`, `OPENROUTER_FALLBACK_MODELS` | `openrouter/free` | Must stay `:free`-shaped for zero-cost runs. |
| `OPENCODE_FALLBACK_MODELS` | list | Zero-cost CLI fallback order. |
| `EXPLABS_FREE_MODELS`, `XKIRO_FREE_MODELS` | list | Gateway allow-lists. |
| `NVIDIA_TTS_FUNCTION_ID`, `NVIDIA_TTS_VOICE` | Magpie ids | Voice used by the free TTS function (credits, not the paid NVIDIA API). |
| `WHISPERX_ENABLED` | `false` | Optional word-level alignment. |
| `SEARXNG_BASE_URL`, `FIRECRAWL_ENABLED`, `FIRECRAWL_BASE_URL` | empty/false | Optional research adapters. |

## Conventions

- One canonical name per credential. New workflows should reference
  `YOUTUBE_OAUTH_<CHANNEL>_JSON` (durable) rather than inventing another alias.
- Prefer **step-level** `env:` over job-level `env:` when a secret is used by one
  step. A job-level secret is visible to every `pip install`, `npm install` and
  container in that job.
- Rotating a token: run `reauthorize-youtube-channel.yml`, then
  `youtube_oauth_secret_storage.py --persist-all` or
  `--persist-channel "Astro Tobby"` / `--persist-channel "DIJITOL NOMAD"`,
  then confirm with `validate-youtube-channels.yml`.
- One-time durability: in Google Auth Platform set publishing status to
  **Production** at https://console.cloud.google.com/auth/audience, then
  re-authorize each channel once with `generate-youtube-auth-links.yml` and
  `reauthorize-youtube-channel.yml`. Testing-mode refresh tokens expire after
  7 days. After that, workflows restore `YOUTUBE_OAUTH_*_JSON`, refresh without
  forcing consent, and write back any rotated refresh token when
  `YOUTUBE_SECRETS_MIGRATION_TOKEN` is configured. Daily
  `validate-youtube-channels.yml` opens or updates one `youtube-oauth` issue if
  a token is revoked, a scope is missing, or channel identity does not match.
- Per-channel clients: the durable JSON for each channel stores the OAuth
  client that issued that channel's refresh token. Refresh uses that stored
  client first.
