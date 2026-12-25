"""Resolve the durable source MP4 attached to a verified long-form job release."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def resolve_source_media(
    manifest_path: Path,
    assets_dir: Path,
    expected_job_id: str,
    expected_channel: str,
    expected_video_id: str,
    output_path: Path,
    *,
    probe: bool = True,
) -> dict:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != 1:
        raise ValueError("Unsupported source media manifest schema")
    expected = {
        "job_id": expected_job_id,
        "channel": expected_channel,
        "video_id": expected_video_id,
    }
    for key, value in expected.items():
        if manifest.get(key) != value:
            raise ValueError(f"Source media identity mismatch for {key}")

    size = manifest.get("source_size_bytes")
    digest = manifest.get("source_sha256")
    files = manifest.get("asset_files")
    sizes = manifest.get("asset_sizes_bytes")
    if not isinstance(size, int) or size <= 0:
        raise ValueError("Source media manifest has an invalid byte size")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Source media manifest has an invalid SHA-256 digest")
    if not isinstance(files, list) or not files or not isinstance(sizes, list) or len(files) != len(sizes):
        raise ValueError("Source media manifest has invalid asset lists")
    if len(set(files)) != len(files):
        raise ValueError("Source media manifest contains duplicate asset names")

    parts: list[Path] = []
    for name, expected_size in zip(files, sizes):
        if not isinstance(name, str) or not name or Path(name).name != name or "/" in name or "\\" in name:
            raise ValueError(f"Unsafe source media asset name: {name!r}")
        if not isinstance(expected_size, int) or expected_size <= 0:
            raise ValueError(f"Invalid asset size for {name}")
        path = assets_dir / name
        if not path.is_file():
            raise FileNotFoundError(f"Source media asset is missing: {name}")
        actual_size = path.stat().st_size
        if actual_size != expected_size:
            raise ValueError(f"Source media asset size mismatch for {name}: {actual_size} != {expected_size}")
        parts.append(path)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_name(output_path.name + ".partial")
    digest_builder = hashlib.sha256()
    total = 0
    try:
        with temporary.open("wb") as target:
            for part in parts:
                with part.open("rb") as source:
                    for block in iter(lambda: source.read(1024 * 1024), b""):
                        target.write(block)
                        digest_builder.update(block)
                        total += len(block)
        if total != size:
            raise ValueError(f"Reassembled source size mismatch: {total} != {size}")
        if digest_builder.hexdigest() != digest:
            raise ValueError("Reassembled source SHA-256 does not match the trusted manifest")
        if probe:
            result = subprocess.run(
                [
                    "ffprobe", "-v", "error", "-show_streams", "-show_format",
                    "-of", "json", str(temporary),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            metadata = json.loads(result.stdout)
            videos = [stream for stream in metadata.get("streams", []) if stream.get("codec_type") == "video"]
            if not videos:
                raise ValueError("Reassembled source has no video stream")
            duration = float(metadata.get("format", {}).get("duration") or 0)
            if duration <= 0:
                raise ValueError("Reassembled source has an invalid duration")
        temporary.replace(output_path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise

    return {
        "job_id": expected_job_id,
        "channel": expected_channel,
        "video_id": expected_video_id,
        "path": str(output_path),
        "size_bytes": total,
        "sha256": digest,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--release-dir", required=True, type=Path)
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--channel", required=True)
    parser.add_argument("--video-id", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = resolve_source_media(
        args.release_dir / "source_manifest.json",
        args.release_dir,
        args.job_id,
        args.channel,
        args.video_id,
        args.output,
    )
    print(
        "SOURCE_MEDIA_VERIFIED "
        f"job={result['job_id']} channel={result['channel']} "
        f"video={result['video_id']} bytes={result['size_bytes']} sha256={result['sha256']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
