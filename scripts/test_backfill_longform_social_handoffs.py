"""Safe recovery tests for existing long-form social handoff releases."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import backfill_longform_social_handoffs as backfill


def result(returncode=0, stdout="", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class BackfillExistingReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workdir = Path(self.temp.name)
        self.video = self.workdir / "original.mp4"
        self.video.write_bytes(b"verified original MP4 bytes" * 128)
        self.manifest = {
            "job_id": "20261126_digital_nomad_1200",
            "video_id": "381MHh771jQ",
            "publish_at": "2026-11-26T09:00:00Z",
        }
        self.tag = f"social-handoff-{self.manifest['job_id']}"

    def _fake_subprocess(self, assets, *, downloaded_video=None, downloaded_manifest=None,
                         view_error=None):
        def fake(command, **_kwargs):
            if command[:3] == ["gh", "release", "view"]:
                if view_error is not None:
                    return result(1, stderr=view_error)
                return result(0, stdout=json.dumps({
                    "tagName": self.tag,
                    "assets": [{"name": name} for name in assets],
                }))
            if command[:3] == ["gh", "release", "download"]:
                pattern = command[command.index("--pattern") + 1]
                folder = Path(command[command.index("--dir") + 1])
                folder.mkdir(parents=True, exist_ok=True)
                if pattern == "video_16x9.mp4" and downloaded_video is not None:
                    (folder / pattern).write_bytes(downloaded_video)
                    return result()
                if pattern == "manifest.json" and downloaded_manifest is not None:
                    (folder / pattern).write_text(
                        json.dumps(downloaded_manifest), encoding="utf-8"
                    )
                    return result()
                return result(1, stderr=f"asset {pattern} not found")
            raise AssertionError(f"Unexpected subprocess command: {command!r}")
        return fake

    def test_attaches_only_manifest_when_existing_mp4_matches_original_artifact(self):
        upload = []
        fake = self._fake_subprocess(
            ["video_16x9.mp4"],
            downloaded_video=self.video.read_bytes(),
        )
        with patch.object(backfill.subprocess, "run", side_effect=fake), patch.object(
            backfill, "run", side_effect=lambda command, **kwargs: upload.append(command)
        ):
            output = backfill.create_release(
                self.manifest["job_id"], self.manifest, self.video, self.workdir
            )

        self.assertEqual(output["status"], "manifest_added")
        self.assertEqual(output["video_id"], self.manifest["video_id"])
        self.assertEqual(output["video_sha256"], backfill.sha256_file(self.video))
        self.assertEqual(len(upload), 1)
        self.assertEqual(upload[0][:3], ["gh", "release", "upload"])
        self.assertEqual(upload[0][3], self.tag)
        self.assertIn("manifest.json", upload[0][4])

    def test_refuses_manifest_when_existing_mp4_does_not_match(self):
        fake = self._fake_subprocess(
            ["video_16x9.mp4"],
            downloaded_video=b"different MP4 bytes",
        )
        with patch.object(backfill.subprocess, "run", side_effect=fake), patch.object(
            backfill, "run"
        ) as gh_run:
            with self.assertRaisesRegex(RuntimeError, "does not match original render artifact"):
                backfill.create_release(
                    self.manifest["job_id"], self.manifest, self.video, self.workdir
                )
        gh_run.assert_not_called()

    def test_existing_manifest_with_same_video_id_is_left_unchanged(self):
        fake = self._fake_subprocess(
            ["manifest.json", "video_16x9.mp4"],
            downloaded_manifest={"video_id": self.manifest["video_id"]},
        )
        with patch.object(backfill.subprocess, "run", side_effect=fake), patch.object(
            backfill, "run"
        ) as gh_run:
            output = backfill.create_release(
                self.manifest["job_id"], self.manifest, self.video, self.workdir
            )
        self.assertEqual(output["status"], "already_exists")
        gh_run.assert_not_called()

    def test_existing_manifest_for_another_video_is_never_overwritten(self):
        fake = self._fake_subprocess(
            ["manifest.json", "video_16x9.mp4"],
            downloaded_manifest={"video_id": "differentID1"},
        )
        with patch.object(backfill.subprocess, "run", side_effect=fake), patch.object(
            backfill, "run"
        ) as gh_run:
            with self.assertRaisesRegex(RuntimeError, "different YouTube video"):
                backfill.create_release(
                    self.manifest["job_id"], self.manifest, self.video, self.workdir
                )
        gh_run.assert_not_called()

    def test_release_without_manifest_or_mp4_is_not_modified(self):
        fake = self._fake_subprocess(["notes.txt"])
        with patch.object(backfill.subprocess, "run", side_effect=fake), patch.object(
            backfill, "run"
        ) as gh_run:
            with self.assertRaisesRegex(RuntimeError, "without manifest.json or video_16x9.mp4"):
                backfill.create_release(
                    self.manifest["job_id"], self.manifest, self.video, self.workdir
                )
        gh_run.assert_not_called()

    def test_unknown_release_lookup_error_does_not_create_a_duplicate_release(self):
        fake = self._fake_subprocess([], view_error="HTTP 403: Resource not accessible")
        with patch.object(backfill.subprocess, "run", side_effect=fake), patch.object(
            backfill, "run"
        ) as gh_run:
            with self.assertRaisesRegex(RuntimeError, "Could not safely inspect"):
                backfill.create_release(
                    self.manifest["job_id"], self.manifest, self.video, self.workdir
                )
        gh_run.assert_not_called()

    def test_creates_a_new_release_only_when_github_confirms_tag_is_missing(self):
        fake = self._fake_subprocess([], view_error="HTTP 404: release not found")
        created = []
        with patch.object(backfill.subprocess, "run", side_effect=fake), patch.object(
            backfill, "run", side_effect=lambda command, **kwargs: created.append(command)
        ):
            output = backfill.create_release(
                self.manifest["job_id"], self.manifest, self.video, self.workdir
            )
        self.assertEqual(output["status"], "created")
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0][:3], ["gh", "release", "create", self.tag][:3])
        self.assertEqual(created[0][2], self.tag)


if __name__ == "__main__":
    unittest.main()
