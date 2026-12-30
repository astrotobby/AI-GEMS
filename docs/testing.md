# Testing

Everything below runs without credentials, network access, GPU or the sibling
renderer repository.

## Quick start

```bash
# Cloudflare Worker (no install needed, Node 20+)
npm test                      # node --test test/*.test.mjs

# Python automation
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
python -m unittest discover -s .github/scripts -p 'test_*.py'   # scheduler/publishing
python -m unittest discover -s scripts -p 'test_*.py'           # sidecar, social dispatch
python -m pytest whop-clipper/tests -q                          # clipper
```

`pytest` is only needed for the clipper suite. `whop-clipper/requirements.txt`
is the clipper's runtime; you do not need it to run the other suites.

## What runs where

| Suite | Runner | Command |
|---|---|---|
| Worker (`src/`, `config.js`) | `node --test` | `npm test` |
| Scheduler / publishing (`.github/scripts`) | unittest | `python -m unittest discover -s .github/scripts -p 'test_*.py'` |
| Sidecar + social dispatch (`scripts/`) | unittest | `python -m unittest discover -s scripts -p 'test_*.py'` |
| Clipper (`whop-clipper/`) | pytest | `python -m pytest whop-clipper/tests -q` |
| Campaign snapshot publisher | pytest | `python -m pytest whop-clipper/tests/test_publish_campaigns.py -q` |

`.github/workflows/ci.yml` runs all four on every pull request, plus a syntax
gate (`node --check`, `py_compile`), a YAML parse check for every workflow, and
a size budget on committed state files. The older path-filtered workflows are
still there for fast feedback, but CI is the gate.

## Optional: the renderer tests

Tests that inspect the long-form renderer read it from `astrotobby/astro-blog`:

```bash
git clone https://github.com/astrotobby/astro-blog ../astro-blog
ASTRO_BLOG_ROOT=../astro-blog python -m unittest discover -s .github/scripts -p 'test_*.py'
```

Without it those assertions **skip** with a message rather than erroring, so a
bare checkout is still green. In CI, `astro-blog` is checked out at
`$GITHUB_WORKSPACE/astro-blog` by the long-form workflow.

## Manual checks that are not automated

These need real accounts and are documented so they are not forgotten:

- YouTube upload path (`source-shorts.yml`, `longform-youtube.yml`) — requires
  OAuth secrets and `LONGFORM_LIVE_ENABLED`; run a `dry_run: true` dispatch first.
- Make.com webhook delivery (`MAKE_LEAD_WEBHOOK`, `MAKE_CART_WEBHOOK`) — see the
  README testing table.
- Ad network fill/fallback — needs live tags from the networks.
