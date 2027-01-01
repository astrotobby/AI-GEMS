#!/usr/bin/env python3
"""Offline tests for the Astro Tobby custom cloned-voice Shorts scheduler."""
from __future__ import annotations

import importlib.util
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = Path(__file__).resolve().with_name("schedule_astro_tobby_custom_shorts.py")
WORKFLOW = ROOT / ".github" / "workflows" / "schedule-astro-tobby-custom-shorts.yml"
spec = importlib.util.spec_from_file_location("schedule_astro_tobby_custom_shorts", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

NOW = datetime(2027, 1, 10, 12, 0, tzinfo=timezone.utc)
FUTURE = "2027-01-14T08:30:00Z"
ASTRO_ID = "UCxndvpcFaVhN1bJxgWIjG_A"
NOMAD_ID = "UCE_cklDludc6nkU1_4K6JzA"


class FakeRequest:
    def __init__(self, payload):
        self.payload = payload

    def execute(self, num_retries=0):
        return self.payload


class FakeChannels:
    def __init__(self, items):
        self.items = items
        self.calls = []

    def list(self, **kwargs):
        self.calls.append(kwargs)
        return FakeRequest({"items": self.items})


class FakeYouTube:
    def __init__(self, items):
        self._channels = FakeChannels(items)

    def channels(self):
        return self._channels


def channel_item(channel_id, title):
    return {"id": channel_id, "snippet": {"title": title}}


def write_manifest(directory: Path, items: list[dict]) -> Path:
    path = directory / "manifest.json"
    path.write_text(json.dumps({"items": items}), encoding="utf-8")
    return path


def write_placeholder_mp4(directory: Path, name: str, size: int = module.MIN_MP4_BYTES + 1) -> Path:
    path = directory / name
    path.write_bytes(b"\x00" * size)
    return path


def sample_item(item_id="short-1", filename="short-1.mp4", **overrides):
    item = {
        "id": item_id,
        "title": "A cloned voice science short",
        "description": "A scheduled Astro Tobby Short with cloned narration.",
        "publish_at_utc": FUTURE,
        "publish_at_eat": "2027-01-14 11:30 EAT",
        "filename": filename,
    }
    item.update(overrides)
    return item


def always_valid_media(path: Path) -> dict:
    return {"path": path, "size": path.stat().st_size, "mean_volume_db": -12.0}


def generate_mp4(path: Path, volume_filter: str | None = None) -> None:
    command = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=30:duration=8",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=8",
        "-c:v", "libx264", "-b:v", "1500k", "-minrate", "1500k", "-maxrate", "1500k",
        "-bufsize", "3000k", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-shortest",
    ]
    if volume_filter:
        command.extend(["-af", volume_filter])
    command.append(str(path))
    subprocess.run(command, check=True)


class ScheduleAstroTobbyCustomShortsTests(unittest.TestCase):
    def test_accepts_authenticated_astro_tobby_channel(self):
        youtube = FakeYouTube([channel_item(ASTRO_ID, "Astro Tobby")])
        self.assertEqual(module.verify_astro_tobby_channel(youtube), ASTRO_ID)
        self.assertEqual(youtube.channels().calls[0]["part"], "id,snippet")
        self.assertTrue(youtube.channels().calls[0]["mine"])

    def test_rejects_dijitol_nomad_channel(self):
        youtube = FakeYouTube([channel_item(NOMAD_ID, "DIJITOL NOMAD")])
        with self.assertRaises(module.ScheduleError) as raised:
            module.verify_astro_tobby_channel(youtube)
        self.assertIn("DIJITOL NOMAD", str(raised.exception))

    def test_rejects_any_other_channel_id(self):
        youtube = FakeYouTube([channel_item("UCsomeoneelse000000000000", "Other Channel")])
        with self.assertRaises(module.ScheduleError) as raised:
            module.verify_astro_tobby_channel(youtube)
        self.assertIn(ASTRO_ID, str(raised.exception))

    def test_rejects_hashtags_in_title_or_description(self):
        with self.assertRaises(module.ScheduleError):
            module.reject_hashtags("Title #Shorts", "clean description")
        with self.assertRaises(module.ScheduleError):
            module.reject_hashtags("Clean title", "Watch this #AI")
        module.reject_hashtags("Clean title", "Clean description")

    def test_rejects_hashtag_item_before_upload(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            write_placeholder_mp4(directory, "short-1.mp4")
            manifest = write_manifest(directory, [sample_item(title="Hashtag title #Shorts")])
            with self.assertRaises(module.ScheduleError) as raised:
                module.schedule_batch(
                    manifest_path=manifest,
                    media_dir=directory,
                    state_path=directory / "state.json",
                    max_uploads=4,
                    live=False,
                    now=NOW,
                    inspector=always_valid_media,
                )
            self.assertIn("hashtag", str(raised.exception))

    def test_rejects_missing_or_undersized_mp4(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            missing = directory / "missing.mp4"
            with self.assertRaises(module.ScheduleError):
                module.inspect_media(missing)
            small = write_placeholder_mp4(directory, "small.mp4", size=1024)
            with self.assertRaises(module.ScheduleError) as raised:
                module.inspect_media(small)
            self.assertIn("500 KB", str(raised.exception))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg is required")
    def test_inspect_media_rejects_quiet_mean_volume(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            quiet = write_placeholder_mp4(directory, "quiet.mp4")
            with patch.object(module, "probe_has_audio_stream", return_value=True), \
                 patch.object(module, "measure_mean_volume_db", return_value=-34.1):
                with self.assertRaises(module.ScheduleError) as raised:
                    module.inspect_media(quiet)
            self.assertIn("mean volume", str(raised.exception))
            self.assertIn("-28 dB", str(raised.exception))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg is required")
    def test_rejects_music_only_low_volume_master(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            quiet = directory / "quiet.mp4"
            generate_mp4(quiet, volume_filter="volume=-13dB")
            self.assertGreater(quiet.stat().st_size, module.MIN_MP4_BYTES)
            mean_volume = module.measure_mean_volume_db(quiet)
            self.assertLessEqual(mean_volume, -28.0)
            with self.assertRaises(module.ScheduleError) as raised:
                module.inspect_media(quiet)
            self.assertIn("mean volume", str(raised.exception))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg is required")
    def test_accepts_voiced_master_above_volume_floor(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            voiced = directory / "voiced.mp4"
            generate_mp4(voiced)
            self.assertGreater(voiced.stat().st_size, module.MIN_MP4_BYTES)
            media = module.inspect_media(voiced)
            self.assertGreater(media["mean_volume_db"], -28.0)

    def test_rejects_publish_at_that_is_not_future_utc(self):
        with self.assertRaises(module.ScheduleError):
            module.parse_publish_at_utc("2027-01-14T08:30:00", now=NOW)
        with self.assertRaises(module.ScheduleError):
            module.parse_publish_at_utc("2027-01-14T11:30:00+03:00", now=NOW)
        with self.assertRaises(module.ScheduleError):
            module.parse_publish_at_utc("2027-01-09T08:30:00Z", now=NOW)
        parsed = module.parse_publish_at_utc("2027-01-14T08:30:00Z", now=NOW)
        self.assertEqual(module.format_publish_at_utc(parsed), FUTURE)

    def test_dry_run_does_not_call_youtube(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            write_placeholder_mp4(directory, "short-1.mp4")
            manifest = write_manifest(directory, [sample_item()])
            youtube = FakeYouTube([channel_item(ASTRO_ID, "Astro Tobby")])
            uploads = []

            def uploader(*_args, **_kwargs):
                uploads.append(True)
                return "should-not-upload"

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                result = module.schedule_batch(
                    manifest_path=manifest,
                    media_dir=directory,
                    state_path=directory / "state.json",
                    max_uploads=4,
                    live=False,
                    youtube=youtube,
                    now=NOW,
                    inspector=always_valid_media,
                    uploader=uploader,
                )
            self.assertEqual(result["uploaded"], 0)
            self.assertEqual(uploads, [])
            self.assertEqual(youtube.channels().calls, [])
            self.assertFalse((directory / "state.json").exists())
            self.assertIn("dry-run", stdout.getvalue())
            self.assertEqual(result["rows"][0]["status"], "dry-run")

    def test_live_upload_uses_private_publish_at_payload(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            write_placeholder_mp4(directory, "short-1.mp4")
            manifest = write_manifest(directory, [sample_item()])
            youtube = FakeYouTube([channel_item(ASTRO_ID, "Astro Tobby")])
            captured = []

            def uploader(_youtube, media_path, body):
                captured.append({"media_path": media_path, "body": body})
                return "abc123xyz"

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                result = module.schedule_batch(
                    manifest_path=manifest,
                    media_dir=directory,
                    state_path=directory / "state.json",
                    max_uploads=4,
                    live=True,
                    youtube=youtube,
                    now=NOW,
                    inspector=always_valid_media,
                    uploader=uploader,
                )
            self.assertEqual(result["uploaded"], 1)
            self.assertEqual(len(captured), 1)
            status = captured[0]["body"]["status"]
            self.assertEqual(status["privacyStatus"], "private")
            self.assertEqual(status["publishAt"], FUTURE)
            self.assertIs(status["selfDeclaredMadeForKids"], False)
            self.assertNotEqual(status["privacyStatus"], "public")
            state = json.loads((directory / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["channel_id"], ASTRO_ID)
            self.assertEqual(state["items"][0]["video_id"], "abc123xyz")
            self.assertEqual(state["items"][0]["url"], "https://youtube.com/shorts/abc123xyz")
            self.assertEqual(state["items"][0]["publish_at_utc"], FUTURE)
            self.assertEqual(state["items"][0]["publish_at_eat"], "2027-01-14 11:30 EAT")

    def test_live_run_aborts_before_insert_when_channel_is_dijitol_nomad(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            write_placeholder_mp4(directory, "short-1.mp4")
            manifest = write_manifest(directory, [sample_item()])
            youtube = FakeYouTube([channel_item(NOMAD_ID, "DIJITOL NOMAD")])
            uploads = []

            def uploader(*_args, **_kwargs):
                uploads.append(True)
                return "nope"

            with self.assertRaises(module.ScheduleError):
                module.schedule_batch(
                    manifest_path=manifest,
                    media_dir=directory,
                    state_path=directory / "state.json",
                    max_uploads=4,
                    live=True,
                    youtube=youtube,
                    now=NOW,
                    inspector=always_valid_media,
                    uploader=uploader,
                )
            self.assertEqual(uploads, [])

    def test_idempotent_skip_via_state_json(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            write_placeholder_mp4(directory, "short-1.mp4")
            write_placeholder_mp4(directory, "short-2.mp4")
            manifest = write_manifest(directory, [
                sample_item("short-1", "short-1.mp4"),
                sample_item("short-2", "short-2.mp4", publish_at_utc="2027-01-15T08:30:00Z"),
            ])
            state_path = directory / "state.json"
            state_path.write_text(json.dumps({
                "channel_id": ASTRO_ID,
                "items": [{
                    "id": "short-1",
                    "video_id": "already123",
                    "url": "https://youtube.com/shorts/already123",
                    "publish_at_utc": FUTURE,
                    "publish_at_eat": "2027-01-14 11:30 EAT",
                }],
            }), encoding="utf-8")
            youtube = FakeYouTube([channel_item(ASTRO_ID, "Astro Tobby")])
            uploaded_ids = []

            def uploader(_youtube, media_path, body):
                uploaded_ids.append(media_path.name)
                return "new456"

            with redirect_stdout(io.StringIO()):
                result = module.schedule_batch(
                    manifest_path=manifest,
                    media_dir=directory,
                    state_path=state_path,
                    max_uploads=4,
                    live=True,
                    youtube=youtube,
                    now=NOW,
                    inspector=always_valid_media,
                    uploader=uploader,
                )
            self.assertEqual(uploaded_ids, ["short-2.mp4"])
            self.assertEqual(result["skipped"], 1)
            self.assertEqual(result["uploaded"], 1)
            state = json.loads(state_path.read_text(encoding="utf-8"))
            ids = [item["id"] for item in state["items"]]
            self.assertEqual(ids, ["short-1", "short-2"])

    def test_max_uploads_cap_is_enforced(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            items = []
            for index in range(1, 6):
                name = f"short-{index}.mp4"
                write_placeholder_mp4(directory, name)
                items.append(sample_item(
                    f"short-{index}",
                    name,
                    publish_at_utc=f"2027-01-{13 + index:02d}T08:30:00Z",
                ))
            manifest = write_manifest(directory, items)
            youtube = FakeYouTube([channel_item(ASTRO_ID, "Astro Tobby")])
            uploaded = []

            def uploader(_youtube, media_path, body):
                uploaded.append(media_path.name)
                return f"vid{len(uploaded)}"

            with redirect_stdout(io.StringIO()):
                result = module.schedule_batch(
                    manifest_path=manifest,
                    media_dir=directory,
                    state_path=directory / "state.json",
                    max_uploads=4,
                    live=True,
                    youtube=youtube,
                    now=NOW,
                    inspector=always_valid_media,
                    uploader=uploader,
                )
            self.assertEqual(len(uploaded), 4)
            self.assertEqual(result["uploaded"], 4)
            self.assertEqual(result["deferred"], 1)
            self.assertEqual(result["rows"][-1]["status"], "deferred")

    def test_cli_defaults_to_dry_run_and_max_uploads_four(self):
        args = module.parse_args(["--manifest", "manifest.json", "--media-dir", "media"])
        self.assertFalse(args.live)
        self.assertEqual(args.max_uploads, 4)
        live = module.parse_args([
            "--manifest", "manifest.json", "--media-dir", "media", "--live", "--max-uploads", "2",
        ])
        self.assertTrue(live.live)
        self.assertEqual(live.max_uploads, 2)

    def test_oauth_loader_matches_repo_helper_and_never_logs_secrets(self):
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('select_working_credentials("astrotobby")', source)
        self.assertIn("persist_working_file", source)
        self.assertIn('channels().list(part="id,snippet", mine=True)', source)
        self.assertNotIn("print(selected", source)
        self.assertNotIn("print(credentials", source)
        printed = "\n".join(
            line for line in source.splitlines() if "print(" in line
        )
        self.assertNotIn("refresh_token", printed)
        self.assertNotIn("client_secret", printed)
        self.assertNotIn("access_token", printed)

    def test_workflow_is_manual_astro_tobby_only(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("\n  schedule:", workflow)
        self.assertNotIn("cron:", workflow)
        self.assertIn("release_repo:", workflow)
        self.assertIn("astrotobby/astro-blog", workflow)
        self.assertIn("release_tag:", workflow)
        self.assertIn("max_uploads:", workflow)
        self.assertIn("gh release download", workflow)
        self.assertIn("yt-shorts-astro-tobby-state", workflow)
        self.assertIn("YOUTUBE_OAUTH_ASTRO_TOBBY_JSON: ${{ secrets.YOUTUBE_OAUTH_ASTRO_TOBBY_JSON }}", workflow)
        self.assertIn("YOUTUBE_REFRESH_TOKEN_ASTRO_TOBBY: ${{ secrets.YOUTUBE_REFRESH_TOKEN_ASTRO_TOBBY }}", workflow)
        self.assertIn("YOUTUBE_CLIENT_ID: ${{ secrets.YOUTUBE_CLIENT_ID }}", workflow)
        self.assertIn("YOUTUBE_CLIENT_SECRET: ${{ secrets.YOUTUBE_CLIENT_SECRET }}", workflow)
        self.assertIn("schedule_astro_tobby_custom_shorts.py", workflow)
        self.assertIn("--ledger-file whop-clipper/state/shorts/ledger.json", workflow)
        self.assertIn("Persist Shorts ledger after live custom schedules", workflow)
        self.assertIn("contents: write", workflow)
        self.assertNotIn("digital_nomad", workflow)
        self.assertNotIn("UCE_cklDludc6nkU1_4K6JzA", workflow)

    def test_kenya_slot_mapping_matches_daily_astro_tobby_times(self):
        self.assertEqual(module.kenya_slot_for_publish_at("2027-01-14T08:30:00Z"), ("2027-01-14", "first"))
        self.assertEqual(module.kenya_slot_for_publish_at("2027-01-14T13:30:00Z"), ("2027-01-14", "second"))
        self.assertIsNone(module.kenya_slot_for_publish_at("2027-01-14T09:00:00Z"))

    def test_live_schedule_records_astro_tobby_ledger_slot(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            write_placeholder_mp4(directory, "short-1.mp4")
            manifest = write_manifest(directory, [sample_item()])
            ledger_path = directory / "ledger.json"
            ledger_path.write_text(json.dumps({"slots": {
                "digital_nomad:2027-01-14:first": {"status": "verified_public", "verified_public": True},
            }}), encoding="utf-8")
            youtube = FakeYouTube([channel_item(ASTRO_ID, "Astro Tobby")])

            with redirect_stdout(io.StringIO()):
                result = module.schedule_batch(
                    manifest_path=manifest,
                    media_dir=directory,
                    state_path=directory / "state.json",
                    ledger_path=ledger_path,
                    max_uploads=4,
                    live=True,
                    youtube=youtube,
                    now=NOW,
                    inspector=always_valid_media,
                    uploader=lambda *_args, **_kwargs: "custom-first",
                )
            self.assertEqual(result["uploaded"], 1)
            ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
            entry = ledger["slots"]["astrotobby:2027-01-14:first"]
            self.assertEqual(entry["short_video_id"], "custom-first")
            self.assertEqual(entry["status"], "scheduled")
            self.assertTrue(entry["custom_cloned_voice"])
            self.assertEqual(
                ledger["slots"]["digital_nomad:2027-01-14:first"]["status"],
                "verified_public",
            )

    def test_dry_run_does_not_mark_ledger_slot_fulfilled(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            write_placeholder_mp4(directory, "short-1.mp4")
            manifest = write_manifest(directory, [sample_item()])
            ledger_path = directory / "ledger.json"
            original = {"slots": {}}
            ledger_path.write_text(json.dumps(original), encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                module.schedule_batch(
                    manifest_path=manifest,
                    media_dir=directory,
                    state_path=directory / "state.json",
                    ledger_path=ledger_path,
                    max_uploads=4,
                    live=False,
                    now=NOW,
                    inspector=always_valid_media,
                )
            self.assertEqual(json.loads(ledger_path.read_text(encoding="utf-8")), original)

    def test_failed_live_upload_does_not_mark_ledger_slot_fulfilled(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            write_placeholder_mp4(directory, "short-1.mp4")
            manifest = write_manifest(directory, [sample_item()])
            ledger_path = directory / "ledger.json"
            ledger_path.write_text(json.dumps({"slots": {}}), encoding="utf-8")
            youtube = FakeYouTube([channel_item(ASTRO_ID, "Astro Tobby")])

            def boom(*_args, **_kwargs):
                raise RuntimeError("upload failed")

            with self.assertRaises(RuntimeError):
                module.schedule_batch(
                    manifest_path=manifest,
                    media_dir=directory,
                    state_path=directory / "state.json",
                    ledger_path=ledger_path,
                    max_uploads=4,
                    live=True,
                    youtube=youtube,
                    now=NOW,
                    inspector=always_valid_media,
                    uploader=boom,
                )
            self.assertEqual(json.loads(ledger_path.read_text(encoding="utf-8")), {"slots": {}})

    def test_build_insert_body_never_sets_immediate_public(self):
        body = module.build_insert_body({
            "title": "Clean title",
            "description": "Clean description",
            "publish_at_utc": FUTURE,
        })
        self.assertEqual(body["status"], {
            "privacyStatus": "private",
            "publishAt": FUTURE,
            "selfDeclaredMadeForKids": False,
        })


if __name__ == "__main__":
    unittest.main(verbosity=2)
