# Security policy

## Reporting a vulnerability

Please **do not open a public issue** for a security problem.

Report it privately through GitHub: open the **Security** tab of
`astrotobby/AI-GEMS` → **Report a vulnerability** (GitHub private advisory).
If private advisories are unavailable, contact the repository owner directly
through their GitHub profile.

Please include:

- what you can do with the issue (impact),
- the affected file or endpoint,
- reproduction steps or a proof of concept,
- whether any credential may already be exposed.

You can expect an acknowledgement within a few days and an update once the issue
is triaged. Please give a reasonable window to ship a fix before publishing.

## Supported versions

This repository is deployed continuously from `main`; there are no versioned
releases. Only the current `main` is supported.

## Scope

In scope:

- The Cloudflare Worker (`src/`, `config.js`, `wrangler.toml`) and its endpoints
  `/mz/*`, `/video/*`, `/analytics/dashboard`.
- GitHub Actions workflows in `.github/workflows/` — especially anything that can
  reach a YouTube channel, publish content, or write to the repository.
- The Python automation in `.github/scripts/`, `scripts/` and `whop-clipper/`,
  including the OAuth handling in `.github/scripts/youtube_oauth_secret_storage.py`.
- Chanzera.ai agent source, local API, model routing and MCP connector manager in
  `chanzera-agent/`, plus `.github/workflows/chanzera-agent-ci.yml`.

Out of scope:

- The `astrotobby/astro-blog` renderer (report it there).
- Findings that require a compromised GitHub account, Cloudflare account, or
  repository secret.
- Spam/abuse-of-quota reports that need no credentials, unless they lead to data
  exposure or cost beyond normal traffic.

## What this project already assumes

- **Secrets live in the platform, not in git.** The Worker reads
  `env.DASHBOARD_TOKEN` / `env.INGEST_TOKEN` and refuses to serve protected
  endpoints while the committed placeholder is still in place. Workflow secrets
  come from GitHub. See `docs/secrets.md`.
- Chanzera's Hugging Face token is read from the local user's standard HF CLI
  cache or environment and is never placed in this repository. The local agent's
  OAuth and MCP credentials are held in OpenCode user state, not this repo.
- **Public endpoints are treated as hostile.** Visitor cookies, tracking beacons
  and query strings are validated before they reach KV or HTML; see
  `src/lib/session.js`, `src/lib/kv.js` and `src/handlers/videoPage.js`.
- **Live publishing is gated** by the `LONGFORM_LIVE_ENABLED` repository variable
  and by the trigger logic in `.github/workflows/longform-youtube.yml` and
  `.github/workflows/source-shorts.yml`.
