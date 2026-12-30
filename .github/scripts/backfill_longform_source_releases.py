#!/usr/bin/env python3
"""Migrate retained long-form originals into durable per-job source releases.

Shorts refuse to scrape YouTube. Older publishes often still have a social-handoff
release or a non-expired Actions artifact, but no `longform-source-<job_id>`
release. This backfill copies those originals into the permanent release format
without uploading or changing YouTube visibility.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "whop-clipper" / "state" / "longform" / "ledger.json"
REPO = os.environ.get("GITHUB_REPOSITORY", "astrotobby/AI-GEMS")
SOURCE_PREFIX = "longform-source-"
SOCIAL_PREFIX = "social-handoff-"
# GitHub release assets must stay under 2 GiB. Split earlier so the upload is safe.
GITHUB_RELEASE_ASSET_LIMIT_BYTES = 2 * 1024 * 1024 * 1024
SOURCE_CHUNK_BYTES = 1_500_000_000


def run(command: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(command, capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        raise RuntimeError(f"Required command is unavailable: {command[0]}") from exc


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def load_jobs() -> dict:
    if not LEDGER.is_file():
        raise RuntimeError("Long-form ledger is missing; cannot backfill source releases")
    data = json.loads(LEDGER.read_text(encoding="utf-8"))
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, dict):
        raise RuntimeError("Long-form ledger is missing its jobs map")
    return jobs


def release_exists(tag: str) -> bool:
    return run(["gh", "release", "view", tag, "--repo", REPO]).returncode == 0


def download_social_video(job_id: str, destination: Path) -> Path | None:
    tag = f"{SOCIAL_PREFIX}{job_id}"
    if not release_exists(tag):
        return None
    destination.mkdir(parents=True, exist_ok=True)
    result = run([
        "gh", "release", "download", tag, "--repo", REPO,
        "--pattern", "video_16x9.mp4", "--dir", str(destination),
    ])
    if result.returncode != 0:
        raise RuntimeError(
            f"Social-handoff download failed for {tag}: {(result.stderr or result.stdout)[-400:]}"
        )
    video = destination / "video_16x9.mp4"
    if not video.is_file() or video.stat().st_size < 1_000_000:
        raise RuntimeError(f"Social-handoff {tag} did not contain a usable original MP4")
    return video


def download_artifact_video(job: dict, destination: Path) -> Path | None:
    run_id = str(job.get("workflow_run_id") or "")
    artifact_name = str(job.get("artifact_name") or "")
    if not run_id or not artifact_name or run_id == "null":
        return None
    destination.mkdir(parents=True, exist_ok=True)
    result = run([
        "gh", "run", "download", run_id, "--repo", REPO,
        "--name", artifact_name, "--dir", str(destination),
    ])
    if result.returncode != 0:
        return None
    matches = list(destination.rglob("video_16x9.mp4"))
    if not matches or matches[0].stat().st_size < 1_000_000:
        return None
    return matches[0]


def prepare_source_assets(video_path: Path, work_dir: Path, chunk_bytes: int = SOURCE_CHUNK_BYTES) -> list[Path]:
    size = video_path.stat().st_size
    if size <= 0:
        raise RuntimeError("Source MP4 is empty")
    if size > GITHUB_RELEASE_ASSET_LIMIT_BYTES and chunk_bytes >= GITHUB_RELEASE_ASSET_LIMIT_BYTES:
        raise RuntimeError("Chunk size must stay below GitHub's 2 GiB release-asset limit")
    if size <= chunk_bytes:
        if size > GITHUB_RELEASE_ASSET_LIMIT_BYTES:
            raise RuntimeError("Source MP4 exceeds GitHub's 2 GiB release-asset limit")
        return [video_path]
    work_dir.mkdir(parents=True, exist_ok=True)
    assets: list[Path] = []
    with video_path.open("rb") as source:
        part_number = 1
        while True:
            remaining = chunk_bytes
            part = work_dir / f"video_16x9.mp4.part{part_number:04d}"
            written = 0
            with part.open("wb") as target:
                while remaining:
                    block = source.read(min(1024 * 1024, remaining))
                    if not block:
                        break
                    target.write(block)
                    written += len(block)
                    remaining -= len(block)
            if written == 0:
                part.unlink(missing_ok=True)
                break
            if written > GITHUB_RELEASE_ASSET_LIMIT_BYTES:
                raise RuntimeError(f"{part.name} exceeds GitHub's 2 GiB release-asset limit")
            assets.append(part)
            part_number += 1
            if remaining:
                break
    if sum(item.stat().st_size for item in assets) != size:
        raise RuntimeError("Source media chunking did not preserve every input byte")
    return assets


def create_source_release(job_id: str, job: dict, video_path: Path) -> None:
    channel = str(job.get("channel") or "")
    video_id = str(job.get("video_id") or "")
    if not channel or not video_id:
        raise RuntimeError(f"Job {job_id} is missing channel or video_id")
    tag = f"{SOURCE_PREFIX}{job_id}"
    with tempfile.TemporaryDirectory(prefix="source-release-") as work:
        work_dir = Path(work)
        assets = prepare_source_assets(video_path, work_dir / "chunks")
        manifest = {
            "schema_version": 1,
            "job_id": job_id,
            "channel": channel,
            "video_id": video_id,
            "youtube_url": str(job.get("url") or f"https://youtu.be/{video_id}"),
            "source_file": "video_16x9.mp4",
            "source_size_bytes": video_path.stat().st_size,
            "source_sha256": sha256_file(video_path),
            "asset_files": [asset.name for asset in assets],
            "asset_sizes_bytes": [asset.stat().st_size for asset in assets],
        }
        manifest_path = work_dir / "source_manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        if not release_exists(tag):
            created = run([
                "gh", "release", "create", tag, "--repo", REPO,
                "--title", f"Long-form source media: {job_id}",
                "--notes", "Canonical original render for automated short-form derivatives.",
            ])
            if created.returncode != 0 and not release_exists(tag):
                raise RuntimeError(
                    f"Could not create {tag}: {(created.stderr or created.stdout)[-400:]}"
                )
        uploaded = run([
            "gh", "release", "upload", tag, *[str(path) for path in assets], str(manifest_path),
            "--repo", REPO, "--clobber",
        ])
        if uploaded.returncode != 0:
            raise RuntimeError(
                f"Could not upload {tag}: {(uploaded.stderr or uploaded.stdout)[-400:]}"
            )
    print(f"PERMANENT_SOURCE_RELEASE_READY tag={tag} video={video_id} bytes={video_path.stat().st_size}")


def main(argv: list[str] | None = None) -> int:
    args = list(argv or [])
    if args == ["--help"] or args == ["-h"]:
        print("Promote retained long-form originals into permanent longform-source releases.")
        print("Usage: python .github/scripts/backfill_longform_source_releases.py")
        return 0
    if args:
        raise SystemExit("Unknown arguments: " + " ".join(args))
    jobs = load_jobs()
    created = 0
    skipped = 0
    for job_id, job in sorted(jobs.items()):
        if not isinstance(job, dict):
            continue
        if job.get("status") not in {"scheduled", "published"} or not job.get("video_id"):
            continue
        tag = f"{SOURCE_PREFIX}{job_id}"
        if release_exists(tag):
            skipped += 1
            continue
        with tempfile.TemporaryDirectory(prefix=f"source-backfill-{job_id}-") as work:
            work_dir = Path(work)
            video = download_social_video(job_id, work_dir / "social")
            if video is None:
                video = download_artifact_video(job, work_dir / "artifact")
            if video is None:
                print(f"SOURCE_MEDIA_UNAVAILABLE job={job_id} video={job.get('video_id')}")
                continue
            create_source_release(job_id, job, video)
            created += 1
    print(f"SOURCE_RELEASE_BACKFILL_DONE created={created} already_present={skipped}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
