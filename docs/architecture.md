# Architecture

AI-GEMS is two systems that share one repository. Knowing which is which is the
fastest way to work on it.

```
                        ┌──────────────────────────────┐
   browser ────────────▶│  Cloudflare Worker (src/)     │──▶ astro-autoblog.pages.dev
                        │  ads · products · popup ·     │    (unmodified Pages origin)
                        │  video pages · analytics ·    │
                        │  cart recovery                │
                        └──────────────┬───────────────┘
                                       │ KV (5 namespaces)
                                       ▼
                        ┌──────────────────────────────┐
                        │  make.com webhooks (optional) │
                        └──────────────────────────────┘
```

```
   GitHub Actions (46+ workflows in .github/workflows/)
   ├─ longform-youtube.yml ──▶ astrotobby/astro-blog  (renderer: research,
   │                           script, voice, visuals, FFmpeg, YouTube upload)
   ├─ source-shorts.yml ─────▶ .github/scripts/publish_source_shorts.py
   │                           (download source → transcribe → clip → Shorts)
   ├─ whop-clipper.yml ──────▶ whop-clipper/clipper/*  (campaign → clip → post →
   │                           track views → submit)
   └─ scheduled side jobs ───▶ scripts/*  (social dispatch, Kling, preflights)
```

## 1. The Cloudflare Worker (`src/`, `config.js`, `wrangler.toml`)

A single Worker that fronts the Cloudflare Pages blog. See the README for the
deployment checklist and `test/` for its tests (`npm test`).

| Path | Responsibility |
|---|---|
| `src/index.js` | routing, proxy + `HTMLRewriter` injection, cron entrypoint |
| `src/lib/` | `secrets.js` (env-first secret lookup, fail closed), `session.js` (cookie identity), `kv.js` (counters), `geo.js` |
| `src/handlers/` | `products`, `ads`, `popup`, `videoPage`, `analytics`, `cart` |

Rules of thumb for changes here:

- Secrets come from `env` (`wrangler secret put`), never from a committed file.
  Placeholders such as `REPLACE_…` are treated as "not configured" so the
  endpoint fails closed.
- Anything a visitor can send (cookie, beacon body, query string) is untrusted:
  it must be validated before it becomes a KV key or HTML.
- Every user-controlled value rendered into HTML goes through `escapeHtml`, and
  JSON embedded in `<script>` goes through `jsonForScript`.

## 2. The automation (`.github/`, `scripts/`, `whop-clipper/`)

- **Long-form**: the heavy lifting lives in the **`astrotobby/astro-blog`**
  repository (`scripts/longform_pipeline.py` and friends). `longform-youtube.yml`
  checks that repository out at `pipeline_ref` (default `main`) and calls it.
  Tests that inspect the renderer read `ASTRO_BLOG_ROOT` and skip when the
  checkout is absent.
- **Shorts**: `.github/scripts/publish_source_shorts.py` derives two Shorts per
  day per channel from the latest published long-form source, with an
  idempotency marker in the upload (tags *and* description) and a durable ledger
  at `whop-clipper/state/shorts/ledger.json`.
- **Whop clipper**: `whop-clipper/clipper/` is a standalone pipeline driven by
  `whop-clipper/config.toml`; `whop-clipper/state/` is its durable state.

### State files are committed on purpose

Fresh GitHub runners have no disk state, so resumes depend on committed JSON:

| File | Size today | Notes |
|---|---|---|
| `whop-clipper/state/longform/ledger.json` | ~3 MB | one entry per rendered/published job |
| `whop-clipper/state/longform/visual_registry.json.gz` | ~3.5 MB | gzip-compressed cross-channel "never reuse this asset" registry; workflows materialize JSON for the renderer |
| `whop-clipper/state/longform/manus_tasks.json` | ~3 MB | also restored from the Actions cache |
| `whop-clipper/state/ledger.json` | ~150 KB | clipper jobs |
| `whop-clipper/state/campaigns.json` | ~200 KB | Whop campaign snapshot |

Every write is atomic (`os.replace`), and the clipper ledger keeps a `.bak`.
CI fails if any of these grows past 8 MB; the durable fix is one file per job
(`state/longform/jobs/<id>.json`) so two runs never rewrite the same blob.

## 3. Publication gates

Live publishing is gated twice, deliberately:

1. Repository variable `LONGFORM_LIVE_ENABLED` must be `true` (checked inside the
   jobs, so a manual dispatch cannot bypass it).
2. The slot/channel is derived from the cron expression or the workflow inputs —
   a push to a trigger file can only produce a dry run unless the trigger logic
   explicitly says otherwise.

If you change trigger handling, add a test that asserts every file in
`.github/triggers/` maps to exactly one (channel, slot, dry_run) outcome.

## 3. Chanzera.ai Agent (`chanzera-agent/`)

Chanzera.ai is a local-first workspace packaged separately from the Worker and
YouTube pipeline. Its versioned source lives in `chanzera-agent/`; the browser
UI, Python API, coding agent, MCP connector manager and model router are all
tested by the dedicated `.github/workflows/chanzera-agent-ci.yml` workflow.

```
Existing Chrome
    │
    ▼
Chanzera UI + API (127.0.0.1:9940)
    ├─ Local Qwen API (127.0.0.1:9932)
    ├─ OpenCode Build Agent + MCP (127.0.0.1:28894)
    │    ├─ GitHub MCP (OAuth)
    │    └─ Google Workspace MCP (Gmail, Drive, Docs, Sheets, Calendar, Tasks)
    ├─ Browser bridge (existing Chrome profile)
    └─ Hugging Face Inference Providers router (hosted model catalogue)
```

- `chanzera-agent/src/guardrail_lab/model_router.py` chooses the local Qwen
  default, configured OpenAI-compatible providers, or live Hugging Face-hosted
  models. `huggingface.py` discovers the current Inference Providers catalogue
  and reads the token from the local user's HF CLI login.
- `connectors.py` manages user-level OpenCode MCP services and reads live
  connection health from the OpenCode server API. OAuth credentials stay in
  OpenCode's user state and are not committed.
- `coding_agent.py` provides project-scoped OpenCode Build sessions; the
  browser automation remains a separate capability.
- The application and model services bind to loopback by default. GitHub stores
  the versioned source and runs CI; it does not host the local inference model.

See [chanzera-agent/README.md](../chanzera-agent/README.md),
[chanzera-agent/docs/architecture.md](../chanzera-agent/docs/architecture.md),
and [chanzera-agent/docs/model-catalogue.md](../chanzera-agent/docs/model-catalogue.md).

## In-flight work

`arena/9be28758-ai-gems` holds unmerged work that makes long-form **dry runs**
work on free text providers (free-only OpenRouter, a FreeLLMAPI sidecar, and
anonymous AI Horde), plus a `pipeline_ref` input that decouples the renderer ref
from the orchestrator branch. It is not in `main`; treat it as a proposal and
review the trigger-handling changes in it before merging.
