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
  YouTube narration uses the committed F5-TTS `F5TTS_v1_Base` master voice
  (`assets/voice_reference/ref_66.70_76.95.wav`) after `bash scripts/setup_f5_tts.sh`.
  Tests that inspect the renderer read `ASTRO_BLOG_ROOT` and skip when the
  checkout is absent.
- **Shorts**: `.github/scripts/publish_source_shorts.py` derives two Shorts per
  day per channel from the latest published long-form source, with an
  idempotency marker in the upload (tags *and* description) and a durable ledger
  at `whop-clipper/state/shorts/ledger.json`. Source clips reuse the long-form
  master-voice audio.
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

## In-flight work

`arena/9be28758-ai-gems` holds unmerged work that makes long-form **dry runs**
work on free text providers (free-only OpenRouter, a FreeLLMAPI sidecar, and
anonymous AI Horde), plus a `pipeline_ref` input that decouples the renderer ref
from the orchestrator branch. It is not in `main`; treat it as a proposal and
review the trigger-handling changes in it before merging.
