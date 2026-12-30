"""Isolated campaigns.json publisher: validation, dirty-checkout safety, retry."""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import publish_campaigns as publisher  # noqa: E402

SCRIPT = ROOT / "run-whop-mcp.ps1"
OAUTH_INSTRUCTION = (
    "Whop MCP OAuth is not authenticated for this Windows account. "
    "Run the bundled Codex CLI: codex mcp login whop"
)


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def snapshot(*, hours_old: float = 0, country: str = "KE", data=None, fetched_at=None, **extra):
    at = fetched_at or (utc_now() - timedelta(hours=hours_old)).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {
        "fetched_at": at,
        "country": country,
        "data": data if data is not None else [{"id": "bnty_test", "title": "Test", "status": "open"}],
    }
    payload.update(extra)
    return payload


def write_json(path: Path, payload) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
    )
    if check and result.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {result.stderr or result.stdout}")
    return result


def init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-b", "main")
    git(path, "config", "user.name", "tester")
    git(path, "config", "user.email", "tester@example.com")
    git(path, "config", "commit.gpgsign", "false")


def commit_file(repo: Path, relpath: str, content: str, message: str) -> str:
    target = repo / relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    git(repo, "add", "--", relpath)
    git(repo, "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    origin = tmp_path / "origin.git"
    seed = tmp_path / "seed"
    init_repo(seed)
    commit_file(
        seed,
        "whop-clipper/state/campaigns.json",
        json.dumps(snapshot(hours_old=1), indent=1) + "\n",
        "seed campaigns",
    )
    commit_file(seed, "whop-clipper/CONNECTOR_TASK.md", "connector task\n", "seed docs")
    commit_file(seed, "README.md", "seed\n", "seed readme")
    git(tmp_path, "clone", "--bare", str(seed), str(origin))
    git(origin, "symbolic-ref", "HEAD", "refs/heads/main")
    return origin


def test_validate_accepts_fresh_kenya_snapshot():
    cleaned = publisher.validate_snapshot(
        snapshot(data=[{"id": "bnty_1", "poster": {"id": "x"}, "funding_account": {"id": "y"}}])
    )
    assert cleaned["country"] == "KE"
    assert cleaned["data"] == [{"id": "bnty_1"}]
    assert cleaned["fetched_at"].endswith("Z")


@pytest.mark.parametrize(
    "payload, match",
    [
        ({"country": "KE", "data": []}, "missing keys"),
        (snapshot(country="US"), "country must be KE"),
        (snapshot(data={"id": "nope"}), "data must be an array"),
        (snapshot(data=[{"title": "no id"}]), "missing id"),
        (snapshot(hours_old=13), "older than 12 hours"),
        (snapshot(extra_key=True), "unexpected keys"),
        (snapshot(fetched_at="not-a-timestamp"), "not valid ISO-8601"),
    ],
)
def test_validate_rejects_bad_snapshots(payload, match):
    with pytest.raises(publisher.PublishError, match=match):
        publisher.validate_snapshot(payload)


def test_validate_rejects_future_timestamp():
    future = (utc_now() + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with pytest.raises(publisher.PublishError, match="in the future"):
        publisher.validate_snapshot(snapshot(fetched_at=future))


def test_publish_updates_only_campaigns_json(remote: Path, tmp_path: Path):
    clone = tmp_path / "publisher"
    snap = snapshot()
    sha = publisher.publish_snapshot(snap, clone, remote_url=str(remote), retries=3)
    shown = git(remote, "show", f"{sha}:whop-clipper/state/campaigns.json").stdout
    published = json.loads(shown)
    assert published["fetched_at"] == publisher.validate_snapshot(snap)["fetched_at"]
    assert published["country"] == "KE"
    names = git(remote, "diff-tree", "--no-commit-id", "--name-only", "-r", sha).stdout.split()
    assert names == ["whop-clipper/state/campaigns.json"]
    readme = git(remote, "show", f"{sha}:README.md").stdout
    assert readme == "seed\n"


def test_publish_does_not_touch_dirty_user_checkout(remote: Path, tmp_path: Path):
    user = tmp_path / "user-checkout"
    git(tmp_path, "clone", str(remote), str(user))
    git(user, "config", "user.name", "owner")
    git(user, "config", "user.email", "owner@example.com")
    git(user, "config", "commit.gpgsign", "false")
    commit_file(user, "local-only.txt", "ahead\n", "local ahead commit")
    dirty = user / "uncommitted.txt"
    dirty.write_text("do not touch\n", encoding="utf-8")
    before_head = git(user, "rev-parse", "HEAD").stdout.strip()
    before_status = git(user, "status", "--porcelain").stdout
    before_branch = git(user, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()

    publisher.publish_snapshot(snapshot(), tmp_path / "publisher", remote_url=str(remote))

    assert git(user, "rev-parse", "HEAD").stdout.strip() == before_head
    assert git(user, "status", "--porcelain").stdout == before_status
    assert git(user, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == before_branch
    assert dirty.read_text(encoding="utf-8") == "do not touch\n"
    assert (user / "local-only.txt").read_text(encoding="utf-8") == "ahead\n"


def test_publish_retries_when_origin_moves(remote: Path, tmp_path: Path, monkeypatch):
    clone = tmp_path / "publisher"
    publisher.ensure_clone(clone, remote_url=str(remote))
    original_push = publisher.run_git
    calls = {"push": 0}

    def flaky_git(args, **kwargs):
        if list(args)[:2] == ["push", "origin"]:
            calls["push"] += 1
            if calls["push"] == 1:
                rival = tmp_path / "rival"
                git(tmp_path, "clone", str(remote), str(rival))
                git(rival, "config", "user.name", "rival")
                git(rival, "config", "user.email", "rival@example.com")
                git(rival, "config", "commit.gpgsign", "false")
                commit_file(rival, "README.md", "moved\n", "advance main")
                git(rival, "push", "origin", "HEAD:refs/heads/main")
                return subprocess.CompletedProcess(
                    args=["git", *args],
                    returncode=1,
                    stdout="",
                    stderr="! [rejected] HEAD -> main (non-fast-forward)\nfailed to push some refs\n",
                )
        return original_push(args, **kwargs)

    monkeypatch.setattr(publisher, "run_git", flaky_git)
    sha = publisher.publish_snapshot(
        snapshot(),
        clone,
        remote_url=str(remote),
        retries=3,
        sleeper=lambda _seconds: None,
    )
    assert calls["push"] == 2
    published = json.loads(git(remote, "show", f"{sha}:whop-clipper/state/campaigns.json").stdout)
    assert published["country"] == "KE"
    assert git(remote, "show", f"{sha}:README.md").stdout == "moved\n"


def test_publish_never_force_pushes(remote: Path, tmp_path: Path, monkeypatch):
    seen = []
    original = publisher.run_git

    def tracking_git(args, **kwargs):
        seen.append(list(args))
        return original(args, **kwargs)

    monkeypatch.setattr(publisher, "run_git", tracking_git)
    publisher.publish_snapshot(snapshot(), tmp_path / "publisher", remote_url=str(remote))
    flattened = [" ".join(cmd) for cmd in seen]
    assert any(cmd.startswith("push origin HEAD:refs/heads/main") for cmd in flattened)
    assert not any("--force" in cmd or cmd.startswith("push -f") for cmd in flattened)


def test_cli_validate_and_publish(remote: Path, tmp_path: Path, capsys):
    snap_path = write_json(tmp_path / "campaigns.json", snapshot())
    clone = tmp_path / "publisher"
    assert publisher.main(["--clone-dir", str(clone), "--remote-url", str(remote), "ensure"]) == 0
    assert publisher.main(["validate", "--snapshot", str(snap_path)]) == 0
    assert (
        publisher.main(
            [
                "--clone-dir",
                str(clone),
                "--remote-url",
                str(remote),
                "publish",
                "--snapshot",
                str(snap_path),
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "Snapshot OK" in out
    stale = write_json(tmp_path / "stale.json", snapshot(hours_old=24))
    assert publisher.main(["validate", "--snapshot", str(stale)]) == 1
    assert "PUBLISH FAILED" in capsys.readouterr().out


def test_runner_keeps_oauth_login_instruction():
    text = SCRIPT.read_text(encoding="utf-8")
    assert OAUTH_INSTRUCTION in text
    assert "codex mcp login whop" in text
    assert "publish_campaigns.py" in text
    assert "AI-GEMS-whop-publisher" in text
