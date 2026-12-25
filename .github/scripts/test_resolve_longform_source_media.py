"""Tests for trusted permanent source-media retrieval and reassembly."""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".github" / "scripts"))

from resolve_longform_source_media import resolve_source_media  # noqa: E402


def write_manifest(root: Path, parts: list[tuple[str, bytes]], *, job="job-1", channel="astrotobby", video="vid-1"):
    payload = b"".join(content for _, content in parts)
    manifest = {
        "schema_version": 1,
        "job_id": job,
        "channel": channel,
        "video_id": video,
        "source_size_bytes": len(payload),
        "source_sha256": hashlib.sha256(payload).hexdigest(),
        "asset_files": [name for name, _ in parts],
        "asset_sizes_bytes": [len(content) for _, content in parts],
    }
    for name, content in parts:
        (root / name).write_bytes(content)
    manifest_path = root / "source_manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_path


class PermanentSourceMediaResolverTests(unittest.TestCase):
    def test_resolves_single_mp4_asset_and_checks_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = b"valid-video-bytes"
            manifest = write_manifest(root, [("video_16x9.mp4", payload)])
            result = resolve_source_media(manifest, root, "job-1", "astrotobby", "vid-1",
                                          root / "output.mp4", probe=False)
            self.assertEqual((root / "output.mp4").read_bytes(), payload)
            self.assertEqual(result["sha256"], hashlib.sha256(payload).hexdigest())

    def test_reassembles_ordered_large_file_parts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = b"part-one|part-two|part-three"
            manifest = write_manifest(root, [
                ("video_16x9.mp4.part0001", b"part-one|"),
                ("video_16x9.mp4.part0002", b"part-two|"),
                ("video_16x9.mp4.part0003", b"part-three"),
            ])
            resolve_source_media(manifest, root, "job-1", "astrotobby", "vid-1",
                                 root / "output.mp4", probe=False)
            self.assertEqual((root / "output.mp4").read_bytes(), payload)

    def test_rejects_wrong_channel_or_video_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = write_manifest(root, [("video_16x9.mp4", b"video")])
            with self.assertRaisesRegex(ValueError, "identity mismatch"):
                resolve_source_media(manifest, root, "job-1", "digital_nomad", "vid-1",
                                     root / "output.mp4", probe=False)
            with self.assertRaisesRegex(ValueError, "identity mismatch"):
                resolve_source_media(manifest, root, "job-1", "astrotobby", "other-video",
                                     root / "output.mp4", probe=False)

    def test_rejects_corrupted_media_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = write_manifest(root, [("video_16x9.mp4", b"original-video")])
            (root / "video_16x9.mp4").write_bytes(b"tampered-video")
            with self.assertRaisesRegex(ValueError, "size mismatch|SHA-256"):
                resolve_source_media(manifest, root, "job-1", "astrotobby", "vid-1",
                                     root / "output.mp4", probe=False)
            self.assertFalse((root / "output.mp4").exists())

    def test_rejects_path_traversal_asset_names(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = write_manifest(root, [("../video.mp4", b"video")])
            with self.assertRaisesRegex(ValueError, "Unsafe source media asset name"):
                resolve_source_media(manifest, root, "job-1", "astrotobby", "vid-1",
                                     root / "output.mp4", probe=False)

    def test_rejects_missing_media_part(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = write_manifest(root, [("video_16x9.mp4", b"video")])
            (root / "video_16x9.mp4").unlink()
            with self.assertRaises(FileNotFoundError):
                resolve_source_media(manifest, root, "job-1", "astrotobby", "vid-1",
                                     root / "output.mp4", probe=False)


if __name__ == "__main__":
    unittest.main()
