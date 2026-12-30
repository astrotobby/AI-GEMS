# Required Whop MCP connector runner

This is the Whop half of the end-to-end clipper and MUST run automatically before the scheduled
GitHub Actions clipper cycles. GitHub Actions' saved WHOP_TOKEN returned 401 Authentication
failed, so direct API mode is disabled. Use the authenticated Whop MCP session in local Codex
(the official hosted endpoint https://mcp.whop.com/mcp; OAuth was completed) to act as the owner.

The Windows scheduled task **AstroTobby Whop MCP Clipper** launches `whop-clipper/run-whop-mcp.ps1`.
That runner refreshes the Kenya campaign snapshot through Codex, then publishes **only**
`whop-clipper/state/campaigns.json` to `origin/main` from a dedicated clone. It must never commit
or push from the owner's checkout at `C:\Users\chanz\AI-GEMS`, even when that checkout is on
`main`. Never mark a job submitted without a confirmed Whop response.

Repository: `astrotobby/AI-GEMS`, default branch `main`, files under `whop-clipper/state/`.

## Working directories

| Path | Role |
|---|---|
| `C:\Users\chanz\AI-GEMS` | Owner checkout. Read-only for this worker, except the scheduled task may still launch the runner script from here. Do not change its working tree, index, or branches. |
| `%USERPROFILE%\AI-GEMS-whop-publisher` | Dedicated sparse/shallow clone. Fetch `origin/main` and fast-forward here before writing. |
| `%USERPROFILE%\AI-GEMS-whop-mcp\` | Staging snapshot and connector logs. |

If Whop MCP OAuth is missing or expired, the runner fails immediately with:

```
Whop MCP OAuth is not authenticated for this Windows account. Run the bundled Codex CLI: codex mcp login whop
```

Do not fall back to `WHOP_TOKEN`.

## 1. Refresh the campaign snapshot

Work in the dedicated publisher clone, not the owner checkout.

1. List open bounties workable from Kenya with the Whop connector's bounty-list tool:
   `status=open`, `country=KE`, `first=100`, following `page_info.end_cursor` until
   `has_next_page` is false. If the connector call errors, authorization is expired, or pagination
   cannot complete, **do not claim a refresh succeeded** and do not overwrite the last good snapshot.
   Report the exact connector error and the last known `fetched_at`; the GitHub workflow now fails
   visibly when this snapshot is stale instead of appearing healthy.
2. Write `whop-clipper/state/campaigns.json` in the publisher clone:
   ```json
   {"fetched_at": "<UTC ISO-8601 now>", "country": "KE", "data": [ <bounty objects> ]}
   ```
   Keep each bounty object as returned, minus the `poster` and `funding_account` fields.
   The pipeline refuses snapshots older than 12 hours, so always rewrite `fetched_at`.
   The snapshot must contain only those three keys.

## 2. Submit queued jobs

Read `whop-clipper/state/ledger.json` from the publisher clone. Jobs in awaiting_submission and needs_livestream carry a submission object with bounty_id,
urls, caption, clip_url, clip_filename and source timestamps. The pipeline now fills these for
both statuses. For older jobs without clip_url, derive the release asset URL as:
https://github.com/astrotobby/AI-GEMS/releases/download/clips/<job.id>.mp4

**Attaching the clip.** When `submission.clip_url` is set: download it, create a file with the
connector's create-file tool (`filename` = `<job.id>.mp4`, `idempotency_key` = `clip-<job.id>`),
PUT the bytes to the returned `upload_url`, and wait until the file's status is `ready` before
using its `file_...` id. If the download 404s (the workflow has not published it yet), skip the
job this run and try again next run. Without a `clip_url`, submit links only.

### 2a. `awaiting_submission` (no livestream needed)

1. Read the bounty with the connector's get-bounty tool. If it is no longer `open` or has
   `spots_remaining` 0, set the job's status to `skipped` with `"reason": "closed before submission"`.
2. Otherwise create the submission with the connector's create-bounty-submission tool:
   `bounty_id` = `job.submission.bounty_id`, deliverable `urls` = `job.submission.urls`,
   `file_ids` = the clip's file id (if any), `caption` = `job.submission.caption`, and
   `idempotency_key` = `submit-<job.id>` so a retry can never double-submit.
3. Mark it submitted (see "Marking a job" below).

### 2b. `needs_livestream` (the owner streams, you attach and submit)

The proof livestream can only be done by the owner in the Whop app; the API cannot start or fake
one. These jobs wait until the owner has streamed:

1. List the owner's submissions on `job.submission.bounty_id` with the connector's
   list-bounty-submissions tool.
2. If there is none, do nothing (the owner has not streamed yet). If one is `approved`, `denied`
   or already has the job's URLs attached, just mark the job submitted with that id.
3. If an attempt exists whose proof livestream has **ended** (read it with the
   retrieve-bounty-submission tool; `latest_proof_livestream_feed.ended_at` is set), submit it
   with the connector's submit-bounty-submission tool: `id` = the `btys_...` id, deliverable
   `urls` = `job.submission.urls`, `file_ids` = the clip's file id, `caption` =
   `job.submission.caption`, `idempotency_key` = `submit-<job.id>`. (If the attempt already went
   to review when the stream ended, this attaches the deliverable to it, which is what we want.)
   A stream that is still live: leave it for the next run.
4. Mark it submitted.

Never create a new submission for a needs_livestream job, and never submit one whose
livestream has not ended: without the owner's real livestream it would be denied. This is the
only remaining human gate. After the owner completes the genuine stream, attach and submit on
the next connector run; do not require a local "done" command.

### Marking a job

Set the job's status to `submitted`, record `submission_id` (the `btys_...` id), set `updated` to
now (UTC ISO-8601), and append `{"at": <now>, "from": <old status>, "to": "submitted"}` to its
`history`. `updated` matters: when GitHub Actions and this task both touched the ledger, the copy
of each job with the newer `updated` wins.

Never submit jobs in any other status.

Do **not** commit or push ledger changes from this worker. GitHub Actions remains the publisher
of `ledger.json`. Submission retries are safe because every Whop write uses an idempotency key.

## 3. Publish

Do not run `git commit`, `git push`, `git pull`, or any other git write command yourself.
The runner publishes with `whop-clipper/publish_campaigns.py`:

1. Ensure `%USERPROFILE%\AI-GEMS-whop-publisher` exists as a sparse/shallow clone of `origin/main`.
2. Fetch `origin/main` and fast-forward that clone. Never force-push.
3. Validate the refreshed snapshot: `fetched_at` is UTC ISO-8601 and no older than 12 hours,
   `country` is `KE`, and `data` is an array of bounty objects with ids.
4. Write only `whop-clipper/state/campaigns.json`, commit with
   `whop connector: refresh campaigns`, and push `HEAD:refs/heads/main`.
5. If the push is rejected because `origin/main` moved, fetch, re-apply only that snapshot, and
   push again. If nothing changed except `fetched_at`, still commit (the pipeline needs a fresh
   timestamp).

The owner's checkout may be dirty or diverged from `origin/main`. That must not affect publish.

## 4. Verify and report

After the publish, re-read `origin/main:whop-clipper/state/campaigns.json` and confirm
`fetched_at` is the current UTC run time, `country` is `KE`, and the `data` array reflects the
completed pagination. Confirm the commit reached `main`. If any check fails, explicitly report
**REFRESH FAILED** with the exact reason and last successful timestamp; never report success
just because the file was written locally.

If anything was submitted or skipped, send one short Telegram summary through the clipper's
own notifier (or say so in the session). Stay silent otherwise.

## One-time PC setup

The scheduled task still starts from the owner checkout. After this change is on `main`, copy
the updated runner files into that checkout's working tree **without** committing or pulling:

- `whop-clipper/run-whop-mcp.ps1`
- `whop-clipper/publish_campaigns.py`
- `whop-clipper/CONNECTOR_TASK.md`

Python 3 and the existing Git credentials that can push to `astrotobby/AI-GEMS` must be
available to the scheduled task. The first successful run creates
`%USERPROFILE%\AI-GEMS-whop-publisher`. Do not reset, stash, or rebase the owner checkout to
make this worker run.
