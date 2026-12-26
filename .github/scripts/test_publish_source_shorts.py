import importlib.util
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().with_name("publish_source_shorts.py")
spec = importlib.util.spec_from_file_location("publish_source_shorts", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class SourceShortsTests(unittest.TestCase):
    def test_repository_root_resolves_from_nested_script(self):
        self.assertEqual(module.ROOT, SCRIPT.parents[2])

    def test_parse_youtube_iso8601_duration(self):
        self.assertEqual(module.parse_duration("PT1H2M3S"), 3723)
        self.assertEqual(module.parse_duration("PT12M"), 720)
        self.assertEqual(module.parse_duration("PT45S"), 45)
        self.assertEqual(module.parse_duration("P1D"), 0)

    def test_marker_is_stable_and_slot_specific(self):
        a = module.marker("astrotobby", "2026-12-24", "first", "video123")
        self.assertEqual(a, module.marker("astrotobby", "2026-12-24", "first", "video123"))
        self.assertNotEqual(a, module.marker("astrotobby", "2026-12-24", "second", "video123"))
        self.assertNotEqual(a, module.marker("digital_nomad", "2026-12-24", "first", "video123"))
        self.assertNotEqual(
            a, module.marker("astrotobby", "2026-12-24", "first", "video123", attempt=2)
        )

    def test_recovery_resolves_permanent_release_before_youtube_fallback(self):
        from unittest.mock import patch
        import hashlib
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ledger_path = root / "longform-ledger.json"
            ledger_path.write_text(json.dumps({
                "jobs": {
                    "job-1": {
                        "job_id": "job-1",
                        "channel": "astrotobby",
                        "video_id": "vid-1",
                        "workflow_run_id": "123",
                        "artifact_name": "longform-astrotobby-123",
                    }
                }
            }), encoding="utf-8")
            payload = b"permanent-source-media"
            def fake_gh(args, **kwargs):
                if args[:3] == ["gh", "release", "view"]:
                    return subprocess.CompletedProcess(args, 0, "", "")
                if args[:3] == ["gh", "release", "download"]:
                    destination = Path(args[args.index("--dir") + 1])
                    destination.mkdir(parents=True, exist_ok=True)
                    (destination / "video_16x9.mp4").write_bytes(payload)
                    manifest = {
                        "schema_version": 1,
                        "job_id": "job-1",
                        "channel": "astrotobby",
                        "video_id": "vid-1",
                        "source_size_bytes": len(payload),
                        "source_sha256": hashlib.sha256(payload).hexdigest(),
                        "asset_files": ["video_16x9.mp4"],
                        "asset_sizes_bytes": [len(payload)],
                    }
                    (destination / "source_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
                    return subprocess.CompletedProcess(args, 0, "", "")
                self.fail(f"Unexpected GitHub CLI invocation: {args}")
            with patch.object(module, "LONGFORM_LEDGER", ledger_path), \
                 patch.object(module.subprocess, "run", side_effect=fake_gh), \
                 patch("resolve_longform_source_media.resolve_source_media",
                       return_value={"size_bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}):
                source_file = module.resolve_saved_longform_source(
                    "astrotobby", {"id": "vid-1"}, root / "work"
                )
            self.assertEqual(source_file.read_bytes(), payload)
            self.assertIn("permanent-job-1", str(source_file))

    def test_latest_public_source_skips_uploads_without_retained_original_media(self):
        from unittest.mock import patch
        candidates = [
            {"id": "newest", "title": "Newest public upload", "duration": 600, "published_at": "2026-12-26T08:00:00Z"},
            {"id": "archived", "title": "Latest archived upload", "duration": 600, "published_at": "2026-12-25T08:00:00Z"},
            {"id": "older", "title": "Older archived upload", "duration": 600, "published_at": "2026-12-24T08:00:00Z"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            restored = work / "archived.mp4"
            restored.write_bytes(b"x" * 2_000_000)
            with patch.object(module, "public_longform_sources", return_value=candidates), \
                 patch.object(module, "resolve_saved_longform_source", side_effect=[None, restored]) as resolve:
                source, source_file = module.latest_source_with_media(object(), "astrotobby", work)
        self.assertEqual(source["id"], "archived")
        self.assertEqual(source_file, restored)
        self.assertEqual(resolve.call_count, 2)

    def test_selected_source_id_allows_the_configured_youtube_fallback(self):
        from unittest.mock import patch
        newer = {"id": "newer", "title": "Newer public upload", "duration": 600}
        selected = {"id": "selected", "title": "Selected public upload", "duration": 600}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(module, "public_longform_sources", return_value=[newer, selected]), \
             patch.object(module, "latest_source_with_media",
                          side_effect=AssertionError("retained-media selection must not run")):
            source, restored = module.select_source_for_slot(
                object(), "astrotobby", "__yt_dlp__", Path(directory), "selected"
            )
        self.assertEqual(source, selected)
        self.assertIsNone(restored)

    def test_selected_source_id_never_substitutes_another_public_video(self):
        from unittest.mock import patch
        other = {"id": "other", "title": "Different public upload", "duration": 600}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(module, "public_longform_sources", return_value=[other]):
            with self.assertRaisesRegex(RuntimeError, "refusing to clip a different video"):
                module.select_source_for_slot(
                    object(), "astrotobby", "__yt_dlp__", Path(directory), "selected"
                )

    def test_clip_selection_avoids_used_source_ranges(self):
        words = []
        for i in range(1200):
            start = i * 0.5
            words.append({"start": start, "end": start + 0.3, "text": "because"})
        first = module.select_clip(words, 600)
        second = module.select_clip(words, 600, [(first[1], first[2])])
        self.assertTrue(second[2] <= first[1] or second[1] >= first[2])
        self.assertGreaterEqual(second[2] - second[1], module.CLIP_MIN_SECONDS)
        self.assertLessEqual(second[2] - second[1], module.CLIP_MAX_SECONDS)

    def test_srt_cue_numbers_are_unique_for_word_by_word_captions(self):
        import tempfile
        words = [
            {"start": i * 0.4, "end": i * 0.4 + 0.25, "text": f"word{i}"}
            for i in range(6)
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "captions.srt"
            module.write_srt(words, 0, 3, path)
            lines = path.read_text(encoding="utf-8").splitlines()
        cue_numbers = [
            lines[index] for index in range(len(lines) - 1)
            if lines[index].isdigit() and "-->" in lines[index + 1]
        ]
        self.assertEqual(cue_numbers, ["1", "2", "3", "4", "5", "6"])

    def test_failed_slot_is_recorded_as_retry_pending(self):
        ledger = {"slots": {
            "astrotobby:2026-12-25:first": {
                "status": "rendering",
                "verified_public": False,
                "attempt": 1,
                "last_attempt_at": "2026-12-25T05:32:00+00:00",
            }
        }}
        key = "astrotobby:2026-12-25:first"
        entry = module.mark_attempt_failed(ledger, key, RuntimeError("source unavailable"))
        self.assertEqual(entry["status"], "retry_pending")
        self.assertFalse(entry["verified_public"])
        self.assertEqual(entry["last_failure_type"], "RuntimeError")
        self.assertIn("last_failure_at", entry)
        self.assertEqual(entry["last_attempt_at"], "2026-12-25T05:32:00+00:00")

    def test_overdue_recovery_skips_verified_and_recently_attempted_slots(self):
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("Africa/Nairobi")
        now = datetime(2026, 12, 25, 14, 0, tzinfo=tz)
        ledger = {"slots": {
            "astrotobby:2026-12-24:first": {"verified_public": True},
            "digital_nomad:2026-12-24:first": {
                "last_attempt_at": datetime(2026, 12, 25, 13, 30, tzinfo=timezone.utc).isoformat()
            },
        }}
        due = module.due_overdue_slots(now=now, ledger=ledger)
        keys = [item["slot_key"] for item in due]
        self.assertNotIn("astrotobby:2026-12-24:first", keys)
        self.assertNotIn("digital_nomad:2026-12-24:first", keys)
        self.assertEqual(keys[0], "astrotobby:2026-12-24:second")

    def test_render_clip_outputs_vertical_video_with_word_captions(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("FFmpeg and FFprobe are required for renderer regression")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.mp4"
            output = root / "short.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-y",
                    "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24",
                    "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                    "-t", "27", "-shortest",
                    "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac",
                    str(source),
                ],
                check=True, capture_output=True, text=True,
            )
            words = [
                {"start": 0.2 + index * 0.4, "end": 0.45 + index * 0.4, "text": f"word{index}"}
                for index in range(60)
            ]
            module.render_clip(source, words, 0, 26, output, root)
            probe = subprocess.run(
                [
                    "ffprobe", "-v", "error", "-show_streams", "-show_format",
                    "-of", "json", str(output),
                ],
                check=True, capture_output=True, text=True,
            )
            metadata = json.loads(probe.stdout)
            video = next(stream for stream in metadata["streams"] if stream["codec_type"] == "video")
            self.assertEqual((video["width"], video["height"]), (1080, 1920))
            duration = float(metadata["format"]["duration"])
            self.assertGreaterEqual(duration, 25)
            self.assertLessEqual(duration, 60)
            caption_file = root / "short.srt"
            self.assertTrue(caption_file.is_file())
            caption_text = caption_file.read_text(encoding="utf-8")
            self.assertIn("word0", caption_text)
            self.assertIn("word59", caption_text)

    def test_source_clips_are_distinct(self):
        words = []
        for i in range(1200):
            start = i * 0.5
            words.append({"start": start, "end": start + 0.3, "text": "why"})
        a = module.select_clip(words, 600)
        b = module.select_clip(words, 600, [(a[1], a[2])])
        self.assertNotEqual((a[1], a[2]), (b[1], b[2]))


if __name__ == "__main__":
    unittest.main()
