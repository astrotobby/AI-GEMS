"""Publish only whop-clipper/state/campaigns.json to origin/main.

The Windows connector used to commit from the owner's working checkout. That
checkout can be dirty and diverged, so a normal commit/push is unsafe. This
helper keeps a dedicated sparse clone, validates the Kenya snapshot, and
fast-forwards origin/main with a single-file commit. It never force-pushes and
never touches the owner's main checkout.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

SNAPSHOT_RELPATH = Path("whop-clipper") / "state" / "campaigns.json"
DEFAULT_REMOTE = "https://github.com/astrotobby/AI-GEMS.git"
DEFAULT_BRANCH = "main"
MAX_AGE = timedelta(hours=12)
MAX_FUTURE_SKEW = timedelta(minutes=10)
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
COMMIT_MESSAGE = "whop connector: refresh campaigns"
GIT_AUTHOR_NAME = "whop-mcp-connector"
GIT_AUTHOR_EMAIL = "whop-mcp-connector@users.noreply.github.com"
NON_FAST_FORWARD_MARKERS = (
    "non-fast-forward",
    "fetch first",
    "failed to push some refs",
    "[rejected]",
    "updates were rejected",
)


class PublishError(RuntimeError):
    """Raised when the snapshot cannot be validated or published."""


def log(message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {message}", flush=True)


def default_clone_dir() -> Path:
    home = os.environ.get("USERPROFILE") or os.environ.get("HOME")
    if not home:
        raise PublishError("USERPROFILE/HOME is not set; cannot place the publisher clone")
    return Path(home) / "AI-GEMS-whop-publisher"


def parse_fetched_at(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise PublishError("fetched_at must be a UTC ISO-8601 timestamp")
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise PublishError(f"fetched_at is not valid ISO-8601: {value}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def validate_snapshot(
    payload: Any,
    *,
    now: datetime | None = None,
    max_age: timedelta = MAX_AGE,
) -> dict[str, Any]:
    """Return a normalised snapshot or raise PublishError."""
    if not isinstance(payload, dict):
        raise PublishError("campaign snapshot must be a JSON object")
    missing = [key for key in ("fetched_at", "country", "data") if key not in payload]
    if missing:
        raise PublishError(f"campaign snapshot missing keys: {', '.join(missing)}")
    extra = sorted(set(payload) - {"fetched_at", "country", "data"})
    if extra:
        raise PublishError(f"campaign snapshot has unexpected keys: {', '.join(extra)}")
    if payload["country"] != "KE":
        raise PublishError(f"country must be KE, got {payload['country']!r}")
    data = payload["data"]
    if not isinstance(data, list):
        raise PublishError("data must be an array of bounty objects")
    cleaned: list[dict[str, Any]] = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise PublishError(f"data[{index}] must be an object")
        if not item.get("id"):
            raise PublishError(f"data[{index}] is missing id")
        bounty = dict(item)
        bounty.pop("poster", None)
        bounty.pop("funding_account", None)
        cleaned.append(bounty)
    fetched_at = parse_fetched_at(payload["fetched_at"])
    current = now or datetime.now(timezone.utc)
    if fetched_at - current > MAX_FUTURE_SKEW:
        raise PublishError(f"fetched_at {payload['fetched_at']} is in the future")
    age = current - fetched_at
    if age > max_age:
        hours = age.total_seconds() / 3600
        raise PublishError(
            f"fetched_at {payload['fetched_at']} is {hours:.1f}h old; "
            "the pipeline refuses snapshots older than 12 hours"
        )
    return {
        "fetched_at": fetched_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "country": "KE",
        "data": cleaned,
    }


def load_snapshot(path: Path, *, now: datetime | None = None) -> dict[str, Any]:
    if not path.is_file():
        raise PublishError(f"snapshot not found: {path}")
    size = path.stat().st_size
    if size > MAX_SNAPSHOT_BYTES:
        raise PublishError(f"snapshot is {size} bytes; limit is {MAX_SNAPSHOT_BYTES}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise PublishError(f"snapshot is not valid JSON: {exc}") from exc
    return validate_snapshot(payload, now=now)


def dump_snapshot(snapshot: dict[str, Any]) -> str:
    return json.dumps(snapshot, indent=1, ensure_ascii=False) + "\n"


def run_git(
    args: Iterable[str],
    *,
    cwd: Path | None = None,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    command = ["git", *args]
    merged = os.environ.copy()
    if env:
        merged.update(env)
    # Keep credential prompts from hanging an unattended scheduled task.
    merged.setdefault("GIT_TERMINAL_PROMPT", "0")
    result = subprocess.run(
        command,
        cwd=str(cwd) if cwd else None,
        check=False,
        capture_output=True,
        text=True,
        env=merged,
    )
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise PublishError(f"git {' '.join(args)} failed ({result.returncode}): {detail}")
    return result


def is_non_fast_forward(result: subprocess.CompletedProcess[str]) -> bool:
    text = f"{result.stdout}\n{result.stderr}".lower()
    return result.returncode != 0 and any(marker in text for marker in NON_FAST_FORWARD_MARKERS)


def configure_clone(clone_dir: Path) -> None:
    run_git(["config", "user.name", GIT_AUTHOR_NAME], cwd=clone_dir)
    run_git(["config", "user.email", GIT_AUTHOR_EMAIL], cwd=clone_dir)
    run_git(["config", "commit.gpgsign", "false"], cwd=clone_dir)


def clone_is_usable(clone_dir: Path) -> bool:
    git_dir = clone_dir / ".git"
    if not git_dir.exists():
        return False
    result = run_git(["rev-parse", "--is-inside-work-tree"], cwd=clone_dir, check=False)
    return result.returncode == 0 and result.stdout.strip() == "true"


def ensure_clone(
    clone_dir: Path,
    *,
    remote_url: str = DEFAULT_REMOTE,
    branch: str = DEFAULT_BRANCH,
) -> Path:
    """Create or refresh the dedicated publisher clone at origin/<branch>."""
    clone_dir = clone_dir.expanduser().resolve()
    if clone_dir.exists() and not clone_is_usable(clone_dir):
        log(f"Publisher clone at {clone_dir} is unusable; recloning")
        shutil.rmtree(clone_dir)

    if not clone_dir.exists():
        clone_dir.parent.mkdir(parents=True, exist_ok=True)
        log(f"Creating sparse shallow publisher clone at {clone_dir}")
        sparse = run_git(
            [
                "clone",
                "--depth",
                "1",
                "--filter=blob:none",
                "--sparse",
                "--branch",
                branch,
                "--single-branch",
                remote_url,
                str(clone_dir),
            ],
            check=False,
        )
        if sparse.returncode != 0:
            if clone_dir.exists():
                shutil.rmtree(clone_dir)
            log("Sparse clone unavailable; falling back to a shallow single-branch clone")
            run_git(
                [
                    "clone",
                    "--depth",
                    "1",
                    "--branch",
                    branch,
                    "--single-branch",
                    remote_url,
                    str(clone_dir),
                ]
            )
        else:
            run_git(["sparse-checkout", "set", "whop-clipper"], cwd=clone_dir)
    else:
        log(f"Refreshing publisher clone at {clone_dir}")
        run_git(["remote", "set-url", "origin", remote_url], cwd=clone_dir)
        run_git(["sparse-checkout", "set", "whop-clipper"], cwd=clone_dir)

    configure_clone(clone_dir)
    fast_forward_clone(clone_dir, branch=branch)
    return clone_dir


def fast_forward_clone(clone_dir: Path, *, branch: str = DEFAULT_BRANCH) -> str:
    """Fetch origin/<branch> and reset the publisher clone to that tip."""
    run_git(["fetch", "--depth", "1", "origin", branch], cwd=clone_dir)
    run_git(["checkout", "-B", branch, f"origin/{branch}"], cwd=clone_dir)
    run_git(["reset", "--hard", f"origin/{branch}"], cwd=clone_dir)
    run_git(["clean", "-fd"], cwd=clone_dir)
    sha = run_git(["rev-parse", "HEAD"], cwd=clone_dir).stdout.strip()
    log(f"Publisher clone is at origin/{branch} {sha}")
    return sha


def snapshot_path(clone_dir: Path) -> Path:
    return clone_dir / SNAPSHOT_RELPATH


def write_snapshot(clone_dir: Path, snapshot: dict[str, Any]) -> Path:
    path = snapshot_path(clone_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(dump_snapshot(snapshot), encoding="utf-8")
    tmp.replace(path)
    return path


def staged_paths(clone_dir: Path) -> list[str]:
    result = run_git(["diff", "--cached", "--name-only"], cwd=clone_dir)
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def publish_snapshot(
    snapshot: dict[str, Any],
    clone_dir: Path,
    *,
    remote_url: str = DEFAULT_REMOTE,
    branch: str = DEFAULT_BRANCH,
    retries: int = 5,
    sleeper: Callable[[float], None] = time.sleep,
) -> str:
    """Commit and push only campaigns.json. Retry when origin/main moved."""
    ensure_clone(clone_dir, remote_url=remote_url, branch=branch)
    last_error = "publish did not run"
    for attempt in range(1, retries + 1):
        log(f"Publish attempt {attempt}/{retries}")
        fast_forward_clone(clone_dir, branch=branch)
        write_snapshot(clone_dir, snapshot)
        run_git(["add", "--", str(SNAPSHOT_RELPATH).replace("\\", "/")], cwd=clone_dir)
        staged = staged_paths(clone_dir)
        unexpected = [path for path in staged if path != str(SNAPSHOT_RELPATH).replace("\\", "/")]
        if unexpected:
            raise PublishError(f"refusing to commit unexpected paths: {unexpected}")
        if not staged:
            sha = run_git(["rev-parse", "HEAD"], cwd=clone_dir).stdout.strip()
            log(f"origin/{branch} already has this snapshot at {sha}")
            return sha
        run_git(["commit", "-m", COMMIT_MESSAGE], cwd=clone_dir)
        push = run_git(
            ["push", "origin", f"HEAD:refs/heads/{branch}"],
            cwd=clone_dir,
            check=False,
        )
        if push.returncode == 0:
            verified = verify_published(clone_dir, snapshot, branch=branch)
            log(f"Published {SNAPSHOT_RELPATH.as_posix()} to origin/{branch} at {verified}")
            return verified
        last_error = (push.stderr or push.stdout or "").strip()
        if is_non_fast_forward(push) and attempt < retries:
            log(f"Push was not a fast-forward; fetching origin/{branch} and retrying")
            sleeper(min(2 ** attempt, 16))
            continue
        raise PublishError(f"git push failed ({push.returncode}): {last_error}")
    raise PublishError(f"exhausted {retries} publish retries: {last_error}")


def verify_published(
    clone_dir: Path,
    snapshot: dict[str, Any],
    *,
    branch: str = DEFAULT_BRANCH,
) -> str:
    run_git(["fetch", "--depth", "1", "origin", branch], cwd=clone_dir)
    remote_sha = run_git(["rev-parse", f"origin/{branch}"], cwd=clone_dir).stdout.strip()
    shown = run_git(
        ["show", f"origin/{branch}:{SNAPSHOT_RELPATH.as_posix()}"],
        cwd=clone_dir,
    ).stdout
    published = validate_snapshot(json.loads(shown))
    if published["fetched_at"] != snapshot["fetched_at"] or published["country"] != "KE":
        raise PublishError("published snapshot on origin/main does not match the validated refresh")
    if len(published["data"]) != len(snapshot["data"]):
        raise PublishError("published snapshot data length does not match the validated refresh")
    return remote_sha


def read_remote_url(user_checkout: Path | None) -> str:
    if user_checkout:
        result = run_git(
            ["-C", str(user_checkout), "remote", "get-url", "origin"],
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    return DEFAULT_REMOTE


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clone-dir", type=Path, default=None)
    parser.add_argument("--remote-url", default=None)
    parser.add_argument("--branch", default=DEFAULT_BRANCH)
    parser.add_argument(
        "--user-checkout",
        type=Path,
        default=None,
        help="Read-only path used only to discover origin's URL",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("ensure", help="Create or fast-forward the publisher clone")

    validate = sub.add_parser("validate", help="Validate a snapshot file")
    validate.add_argument("--snapshot", type=Path, required=True)

    publish = sub.add_parser("publish", help="Validate and publish a snapshot")
    publish.add_argument("--snapshot", type=Path, required=True)
    publish.add_argument("--retries", type=int, default=5)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    clone_dir = (args.clone_dir or default_clone_dir()).expanduser()
    remote_url = args.remote_url or read_remote_url(args.user_checkout)
    try:
        if args.command == "ensure":
            ensure_clone(clone_dir, remote_url=remote_url, branch=args.branch)
            print(str(clone_dir))
            return 0
        if args.command == "validate":
            snapshot = load_snapshot(args.snapshot)
            log(
                f"Snapshot OK: fetched_at={snapshot['fetched_at']} "
                f"country={snapshot['country']} campaigns={len(snapshot['data'])}"
            )
            return 0
        if args.command == "publish":
            snapshot = load_snapshot(args.snapshot)
            sha = publish_snapshot(
                snapshot,
                clone_dir,
                remote_url=remote_url,
                branch=args.branch,
                retries=args.retries,
            )
            print(sha)
            return 0
        raise PublishError(f"unknown command {args.command}")
    except PublishError as exc:
        log(f"PUBLISH FAILED: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
