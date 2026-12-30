#!/usr/bin/env python3
"""Open, update, or close the deduplicated YouTube OAuth health issue.

Reads a sanitized status file written by validate_youtube_channels.py. Token
values are never logged. One open issue labelled youtube-oauth is kept.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STATUS = ROOT / "whop-clipper" / "work" / "youtube_oauth_health.json"
LABEL = "youtube-oauth"
TITLE = "YouTube OAuth needs attention"
AUDIENCE_URL = "https://console.cloud.google.com/auth/audience"
TOKEN_RE = re.compile(r"(1//[0-9A-Za-z_\-]{20,}|ya29\.[0-9A-Za-z_\-]+)")


class HealthError(RuntimeError):
    pass


def sanitize(text: str) -> str:
    cleaned = TOKEN_RE.sub("[redacted]", str(text or ""))
    return " ".join(cleaned.split())[:280]


def load_status(path: Path) -> dict:
    if not path.is_file():
        return {
            "ok": False,
            "channels": [{
                "title": "YouTube channels",
                "ok": False,
                "error": "Credential validation did not write a health report.",
            }],
        }
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {
            "ok": False,
            "channels": [{
                "title": "YouTube channels",
                "ok": False,
                "error": "Credential validation wrote an unreadable health report.",
            }],
        }
    if not isinstance(payload, dict):
        raise HealthError("Health report is not a JSON object.")
    return payload


def failing_channels(status: dict) -> list[dict]:
    rows = []
    for item in status.get("channels") or []:
        if not isinstance(item, dict) or item.get("ok"):
            continue
        error = sanitize(item.get("error") or "credential validation failed")
        rows.append({
            "title": sanitize(item.get("title") or "YouTube channel"),
            "error": error,
        })
    if not rows and not status.get("ok"):
        rows.append({
            "title": "YouTube channels",
            "error": sanitize(status.get("error") or "credential validation failed"),
        })
    return rows


def should_alert(status: dict) -> bool:
    """Alert on any failed daily check, including invalid_grant, missing scope, and identity mismatch."""
    return not bool(status.get("ok"))


def issue_body(failures: list[dict]) -> str:
    lines = [
        "Daily YouTube OAuth validation failed. Automated publishing cannot refresh tokens until this is fixed.",
        "",
        "## Failed channels",
        "",
    ]
    for item in failures:
        lines.append(f"- **{item['title']}**: {item['error']}")
    lines += [
        "",
        "## Fix",
        "",
        "1. Check Google Auth Platform publishing status at "
        f"{AUDIENCE_URL}. Testing-mode apps expire refresh tokens after 7 days; "
        "publish the app to Production if it is still in Testing.",
        "2. Run Actions > Generate temporary YouTube re-authorization links "
        "(`generate-youtube-auth-links.yml`).",
        "3. Run Actions > Re-authorize a YouTube channel securely "
        "(`reauthorize-youtube-channel.yml`) for each failed channel.",
        "4. Confirm with Actions > validate-youtube-channels.",
        "",
        "This issue is updated in place while the failure continues and closed automatically after a successful daily check.",
    ]
    return "\n".join(lines)


def github_request(url: str, token: str, method: str = "GET", payload: dict | None = None):
    body = None if payload is None else json.dumps(payload).encode()
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "AI-GEMS-YouTube-OAuth-Health",
    }
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        raise HealthError(f"GitHub API {method} failed with HTTP {exc.code}: {sanitize(detail)}") from None
    except urllib.error.URLError as exc:
        raise HealthError(f"GitHub API connection failed ({type(exc.reason).__name__})") from None


def report(status: dict, repo: str, token: str, requester=None) -> str:
    request = requester or github_request
    api = "https://api.github.com/repos/" + repo

    def ensure() -> None:
        try:
            request(api + "/labels/" + urllib.parse.quote(LABEL), token)
            return
        except HealthError as exc:
            if "HTTP 404" not in str(exc):
                raise
        try:
            request(api + "/labels", token, method="POST", payload={
                "name": LABEL,
                "color": "B60205",
                "description": "YouTube OAuth credential health",
            })
        except HealthError as exc:
            if "HTTP 422" not in str(exc):
                raise

    def open_issues() -> list[dict]:
        _, payload = request(
            api + "/issues?" + urllib.parse.urlencode({"labels": LABEL, "state": "open", "per_page": "20"}),
            token,
        )
        if not isinstance(payload, list):
            raise HealthError("GitHub did not return an issue list.")
        return [item for item in payload if isinstance(item, dict) and "pull_request" not in item]

    ensure()
    issues = open_issues()
    if not should_alert(status):
        closed = 0
        for issue in issues:
            number = issue.get("number")
            request(
                api + f"/issues/{number}/comments",
                token,
                method="POST",
                payload={"body": "Daily YouTube OAuth validation succeeded. Closing this alert."},
            )
            request(
                api + f"/issues/{number}",
                token,
                method="PATCH",
                payload={"state": "closed"},
            )
            closed += 1
        print(f"YOUTUBE_OAUTH_HEALTH_OK closed_issues={closed}")
        return "closed" if closed else "ok"
    failures = failing_channels(status)
    body = issue_body(failures)
    if issues:
        number = issues[0].get("number")
        request(
            api + f"/issues/{number}",
            token,
            method="PATCH",
            payload={"title": TITLE, "body": body, "labels": [LABEL]},
        )
        for extra in issues[1:]:
            request(
                api + f"/issues/{extra.get('number')}",
                token,
                method="PATCH",
                payload={"state": "closed"},
            )
        print(f"YOUTUBE_OAUTH_HEALTH_UPDATED issue={number}")
        return "updated"
    _, created = request(
        api + "/issues",
        token,
        method="POST",
        payload={"title": TITLE, "body": body, "labels": [LABEL]},
    )
    print(f"YOUTUBE_OAUTH_HEALTH_OPENED issue={created.get('number')}")
    return "opened"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status-file", default=str(DEFAULT_STATUS))
    args = parser.parse_args()
    token = os.environ.get("GITHUB_TOKEN", "").strip() or os.environ.get("GH_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "astrotobby/AI-GEMS").strip()
    if not token:
        print("YOUTUBE_OAUTH_HEALTH_ERROR: missing GITHUB_TOKEN", file=sys.stderr)
        return 1
    try:
        status = load_status(Path(args.status_file))
        report(status, repo, token)
        return 0
    except HealthError as exc:
        print("YOUTUBE_OAUTH_HEALTH_ERROR: " + sanitize(str(exc)), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
