import importlib.util
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = Path(__file__).resolve().with_name("publish_source_shorts.py")
WORKFLOW = ROOT / ".github" / "workflows" / "source-shorts.yml"
spec = importlib.util.spec_from_file_location("publish_source_shorts", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class SourceShortsTests(unittest.TestCase):
    def test_edit_labs_edit_plan_and_rendered_short_are_preserved_as_artifacts(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn(".shorts-work/*.mp4", workflow)
        self.assertIn(".shorts-work/*-edit-plan.json", workflow)
        self.assertIn(".shorts-work/*.srt", workflow)

    def test_repository_root_resolves_from_nested_script(self):
        self.assertEqual(module.ROOT, SCRIPT.parents[2])

    def test_clone_only_source_requires_matching_channel_and_fingerprint(self):
        import os
        from unittest.mock import patch

        job = {
            "channel": "digital_nomad",
            "video_id": "owner-voice-source",
            "voice_provider": "chatterbox",
            "voice_clone": {
                "provider": "chatterbox",
                "channel": "digital_nomad",
                "model": "standard",
                "reference_fingerprint": "sha256:0123456789abcdefabcd",
            },
        }
        self.assertTrue(module.job_has_owner_clone_voice(job, "digital_nomad"))
        self.assertFalse(module.job_has_owner_clone_voice(job, "astrotobby"))
        job["voice_provider"] = "edge-tts"
        self.assertFalse(module.job_has_owner_clone_voice(job, "digital_nomad"))
        f5_job = {
            "channel": "digital_nomad",
            "video_id": "f5-master-source",
            "voice_provider": "f5-tts",
            "voice_clone": {
                "provider": "f5-tts",
                "channel": "digital_nomad",
                "model": "F5TTS_v1_Base",
                "reference_fingerprint": module.F5_TTS_MASTER_FINGERPRINT,
            },
        }
        self.assertTrue(module.job_has_owner_clone_voice(f5_job, "digital_nomad"))
        f5_job["voice_clone"]["reference_fingerprint"] = "sha256:0123456789abcdefabcd"
        self.assertFalse(module.job_has_owner_clone_voice(f5_job, "digital_nomad"))

    def test_clone_only_source_resolver_rejects_old_edge_narrated_archive(self):
        import os
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            ledger_path = Path(directory) / "longform-ledger.json"
            ledger_path.write_text(json.dumps({
                "jobs": {
                    "old-edge": {
                        "channel": "astrotobby",
                        "video_id": "old-public-video",
                        "voice_provider": "edge-tts",
                    }
                }
            }), encoding="utf-8")
            with patch.object(module, "LONGFORM_LEDGER", ledger_path), \
                 patch.dict(os.environ, {"REQUIRE_CLONED_VOICE": "true"}, clear=False):
                selected = module.resolve_saved_longform_source(
                    "astrotobby", {"id": "old-public-video"}, Path(directory) / "work"
                )
        self.assertIsNone(selected)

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
                        "voice_provider": "chatterbox",
                        "voice_clone": {
                            "provider": "chatterbox",
                            "channel": "astrotobby",
                            "model": "standard",
                            "reference_fingerprint": "sha256:0123456789abcdefabcd",
                        },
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

    def test_missing_archive_uses_newest_source_with_verified_retained_media(self):
        from unittest.mock import patch
        source = {
            "id": "latest-archived-video",
            "title": "Latest archived long-form",
            "published_at": "2026-12-27T08:00:00Z",
        }
        archived = Path(tempfile.gettempdir()) / "retained-source.mp4"
        yt = object()
        work = Path(tempfile.gettempdir())
        with patch.object(module, "latest_source_with_media", return_value=(source, archived)) as resolve:
            selected, local_file = module.select_source_for_slot(
                yt, "digital_nomad", work, "__latest_retained__"
            )
        self.assertEqual(selected, source)
        self.assertEqual(local_file, archived)
        resolve.assert_called_once_with(yt, "digital_nomad", work)

    def test_public_longform_sources_paginates_and_batches_uploads_playlist(self):
        from types import SimpleNamespace

        channel_id = module.CHANNELS["astrotobby"]["id"]
        page_calls = []
        video_calls = []
        first_page_ids = [f"recent-{index:02d}" for index in range(50)]
        second_page_ids = [
            "older-retained", "private-video", "short-video",
            "three-minute-upload", "four-fifty-nine-upload", "five-minute-upload",
        ]
        page_by_token = {
            None: {
                "items": [{"contentDetails": {"videoId": item}} for item in first_page_ids],
                "nextPageToken": "page-2",
            },
            "page-2": {
                "items": [{"contentDetails": {"videoId": item}} for item in second_page_ids],
            },
        }
        published = {}
        for index, video_id in enumerate(first_page_ids):
            published[video_id] = {
                "id": video_id,
                "snippet": {
                    "channelId": channel_id,
                    "title": video_id,
                    "publishedAt": f"2026-12-27T{index % 24:02d}:00:00Z",
                },
                "contentDetails": {"duration": "PT10M"},
                "status": {"privacyStatus": "public"},
            }
        published["older-retained"] = {
            "id": "older-retained",
            "snippet": {
                "channelId": channel_id,
                "title": "December 5 retained upload",
                "publishedAt": "2026-12-05T10:00:00Z",
            },
            "contentDetails": {"duration": "PT10M45S"},
            "status": {"privacyStatus": "public"},
        }
        published["private-video"] = {
            "id": "private-video",
            "snippet": {
                "channelId": channel_id,
                "title": "Private upload",
                "publishedAt": "2026-12-05T09:00:00Z",
            },
            "contentDetails": {"duration": "PT10M"},
            "status": {"privacyStatus": "private"},
        }
        published["short-video"] = {
            "id": "short-video",
            "snippet": {
                "channelId": channel_id,
                "title": "Short upload",
                "publishedAt": "2026-12-05T08:00:00Z",
            },
            "contentDetails": {"duration": "PT59S"},
            "status": {"privacyStatus": "public"},
        }
        published["three-minute-upload"] = {
            "id": "three-minute-upload",
            "snippet": {
                "channelId": channel_id,
                "title": "Three-minute upload",
                "publishedAt": "2026-12-05T07:00:00Z",
            },
            "contentDetails": {"duration": "PT3M"},
            "status": {"privacyStatus": "public"},
        }
        published["four-fifty-nine-upload"] = {
            "id": "four-fifty-nine-upload",
            "snippet": {
                "channelId": channel_id,
                "title": "Four minutes fifty-nine seconds",
                "publishedAt": "2026-12-05T06:00:00Z",
            },
            "contentDetails": {"duration": "PT4M59S"},
            "status": {"privacyStatus": "public"},
        }
        published["five-minute-upload"] = {
            "id": "five-minute-upload",
            "snippet": {
                "channelId": channel_id,
                "title": "Exactly five minutes",
                "publishedAt": "2026-12-05T05:00:00Z",
            },
            "contentDetails": {"duration": "PT5M"},
            "status": {"privacyStatus": "public"},
        }

        class Request:
            def __init__(self, payload):
                self.payload = payload

            def execute(self):
                return self.payload

        class Endpoint:
            def __init__(self, handler):
                self.handler = handler

            def list(self, **kwargs):
                return Request(self.handler(kwargs))

        class FakeYouTube:
            def channels(self):
                return Endpoint(
                    lambda kwargs: {
                        "items": [{
                            "contentDetails": {
                                "relatedPlaylists": {"uploads": "uploads-playlist"}
                            }
                        }]
                    }
                )

            def playlistItems(self):
                def handle(kwargs):
                    page_calls.append(kwargs)
                    return page_by_token.get(kwargs.get("pageToken"))
                return Endpoint(handle)

            def videos(self):
                def handle(kwargs):
                    requested = kwargs["id"].split(",")
                    video_calls.append(requested)
                    return {"items": [published[item] for item in requested if item in published]}
                return Endpoint(handle)

        sources = module.public_longform_sources(FakeYouTube(), "astrotobby")
        self.assertEqual([call.get("pageToken") for call in page_calls], [None, "page-2"])
        self.assertTrue(all(call["maxResults"] == 50 for call in page_calls))
        self.assertEqual([len(batch) for batch in video_calls], [50, 6])
        self.assertIn("older-retained", [source["id"] for source in sources])
        self.assertNotIn("private-video", [source["id"] for source in sources])
        source_ids = [source["id"] for source in sources]
        self.assertNotIn("short-video", source_ids)
        self.assertNotIn("three-minute-upload", source_ids)
        self.assertNotIn("four-fifty-nine-upload", source_ids)
        self.assertIn("five-minute-upload", source_ids)
        self.assertEqual(sources[0]["id"], "recent-23")
        self.assertEqual(module.MIN_LONGFORM_SOURCE_SECONDS, 300)
        self.assertEqual(module.SHORTS_SOURCE_CANDIDATE_LIMIT, 100)

    def test_existing_archive_is_preferred_for_latest_public_source(self):
        from unittest.mock import patch
        source = {
            "id": "latest-public-video",
            "title": "Latest verified public long-form",
            "published_at": "2026-12-27T08:00:00Z",
        }
        with tempfile.TemporaryDirectory() as directory:
            archived = Path(directory) / "video_16x9.mp4"
            archived.write_bytes(b"x" * 1_100_000)
            with patch.object(module, "public_longform_sources", return_value=[source]), \
                 patch.object(module, "resolve_saved_longform_source", return_value=archived):
                selected, local_file = module.latest_source_with_media(
                    object(), "digital_nomad", Path(directory)
                )
        self.assertEqual(selected, source)
        self.assertEqual(local_file, archived)

    def test_no_retained_archive_fails_closed_without_youtube_scraping(self):
        from unittest.mock import patch
        candidates = [
            {"id": "newest", "title": "Newest public upload", "published_at": "2026-12-27T08:00:00Z"},
            {"id": "older", "title": "Older public upload", "published_at": "2026-12-26T08:00:00Z"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(module, "public_longform_sources", return_value=candidates), patch.object(module, "resolve_saved_longform_source", return_value=None):
                with self.assertRaisesRegex(RuntimeError, "will not scrape YouTube"):
                    module.latest_source_with_media(object(), "astrotobby", Path(directory))

    def test_source_resolution_runs_inside_slot_executor_and_preserves_failure_ledger(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertNotIn(
            "      - name: Resolve the newest public long-form source with retained original MP4",
            workflow,
        )
        worker_start = workflow.index("      - name: Run source selection")
        worker_end = workflow.index("      - name: Persist Shorts idempotency", worker_start)
        worker = workflow[worker_start:worker_end]
        self.assertIn('--source-file "__latest_retained__"', worker)
        self.assertIn('source_video_id:', workflow)
        self.assertIn('--source-video-id "$SOURCE_VIDEO_ID"', worker)
        script = SCRIPT.read_text(encoding="utf-8")
        execute_start = script.index("def execute_slot(args)")
        execute_end = script.index("def publish_slot(args)", execute_start)
        executor = script[execute_start:execute_end]
        self.assertIn("mark_attempt_failed(ledger, key, exc)", executor)
        self.assertIn("save_ledger(ledger)", executor)

    def test_shorts_workflow_verifies_only_the_selected_channel_after_slot_resolution(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        resolve_at = workflow.index("      - name: Resolve channel, slot and Kenya date")
        verify_at = workflow.index("      - name: Verify the selected channel OAuth identity")
        run_at = workflow.index("      - name: Run source selection")
        self.assertLess(resolve_at, verify_at)
        self.assertLess(verify_at, run_at)
        self.assertNotIn("Verify both channel OAuth identities", workflow)
        self.assertIn("backfill_longform_source_releases.py", workflow)

    def test_overdue_recovery_tries_later_slots_when_the_oldest_channel_fails(self):
        from unittest.mock import patch
        calls = []

        def fake_execute(args):
            calls.append((args.channel, args.date, args.slot))
            if args.channel == "astrotobby":
                raise RuntimeError("astrotobby oauth expired")
            return 0

        candidates = [
            {"channel": "astrotobby", "date": "2026-12-24", "slot": "first"},
            {"channel": "digital_nomad", "date": "2026-12-24", "slot": "first"},
        ]
        with patch.object(module, "load_ledger", return_value={"slots": {}}), \
             patch.object(module, "due_overdue_slots", return_value=candidates), \
             patch.object(module, "execute_slot", side_effect=fake_execute), \
             patch.object(module.sys, "argv", ["publish_source_shorts.py", "--recover-overdue"]):
            self.assertEqual(module.main(), 0)
        self.assertEqual(calls, [
            ("astrotobby", "2026-12-24", "first"),
            ("digital_nomad", "2026-12-24", "first"),
        ])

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

    def test_latest_retained_source_searches_beyond_first_twelve_uploads(self):
        from unittest.mock import patch
        candidates = [
            {"id": f"video-{index}", "title": f"Public upload {index}",
             "published_at": f"2026-12-{27-index:02d}T08:00:00Z"}
            for index in range(20)
        ]
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            restored = work / "older-retained.mp4"
            restored.write_bytes(b"x" * 2_000_000)
            with patch.object(module, "public_longform_sources", return_value=candidates), patch.object(module, "resolve_saved_longform_source", side_effect=[None] * 14 + [restored]) as resolve:
                source, source_file = module.latest_source_with_media(
                    object(), "digital_nomad", work
                )
        self.assertEqual(source["id"], "video-14")
        self.assertEqual(source_file, restored)
        self.assertEqual(resolve.call_count, 15)

    def test_explicit_source_video_id_cannot_pair_latest_metadata_with_older_file(self):
        import os
        from unittest.mock import patch
        candidates = [
            {"id": "newest", "title": "Newest public upload", "published_at": "2026-12-27T08:00:00Z"},
            {"id": "archived", "title": "Archived source", "published_at": "2026-12-26T08:00:00Z"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            ledger_path = Path(directory) / "longform-ledger.json"
            ledger_path.write_text(json.dumps({
                "jobs": {
                    "archived-source": {
                        "channel": "astrotobby",
                        "video_id": "archived",
                        "voice_provider": "chatterbox",
                        "voice_clone": {
                            "provider": "chatterbox",
                            "channel": "astrotobby",
                            "model": "standard",
                            "reference_fingerprint": "sha256:0123456789abcdefabcd",
                        },
                    }
                }
            }), encoding="utf-8")
            with patch.object(module, "LONGFORM_LEDGER", ledger_path), \
                 patch.object(module, "public_longform_sources", return_value=candidates), \
                 patch.dict(os.environ, {"REQUIRE_CLONED_VOICE": "true"}, clear=False):
                selected, local_file = module.select_source_for_slot(
                    object(), "astrotobby", Path(directory), "/runner/source.mp4",
                    source_video_id="archived",
                )
        self.assertEqual(selected["id"], "archived")
        self.assertIsNone(local_file)

    def test_explicit_source_video_id_must_be_a_public_longform_upload(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(module, "public_longform_sources", return_value=[
                {"id": "newest", "title": "Newest public upload"},
            ]):
                with self.assertRaisesRegex(RuntimeError, "not an eligible public"):
                    module.select_source_for_slot(
                        object(), "astrotobby", Path(directory), "/runner/source.mp4",
                        source_video_id="wrong-video",
                    )

    def test_worker_does_not_use_ytdlp_or_youtube_cookie_fallback(self):
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("import yt_dlp", source)
        self.assertNotIn("YOUTUBE_COOKIES_B64", source)
        self.assertNotIn("YOUTUBE_COOKIES", source)

    def test_shorts_workflow_does_not_install_ytdlp_or_depend_on_cookies(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertNotIn("yt-dlp", workflow)
        self.assertNotIn("YOUTUBE_COOKIES_B64", workflow)
        self.assertNotIn("YOUTUBE_COOKIES:", workflow)


    def _transcript_from_sentences(self, sentences, start=0.0, duration=180.0):
        words = []
        cursor = float(start)
        index = 0
        while cursor < duration:
            sentence = sentences[index % len(sentences)]
            for token in sentence.split():
                words.append({"start": round(cursor, 3), "end": round(cursor + 0.28, 3), "text": token})
                cursor += 0.34
            cursor += 0.28
            index += 1
        return words

    def test_clip_selection_avoids_used_source_ranges(self):
        words = self._transcript_from_sentences(
            [
                "Why did the cooling system stop during the overnight render?",
                "Because the backup fans never started after the power flicker.",
                "That is why the whole rack overheated before morning.",
            ],
            duration=240.0,
        )
        first = module.select_clip(words, 240)
        second = module.select_clip(words, 240, [(first[1], first[2])])
        self.assertTrue(second[2] <= first[1] or second[1] >= first[2])
        self.assertGreaterEqual(second[2] - second[1], module.CLIP_MIN_SECONDS)
        self.assertLessEqual(second[2] - second[1], module.CLIP_MAX_SECONDS)


    def test_context_map_is_chronological_and_extracts_topic_terms(self):
        words = [
            {"start": 0.2, "end": 0.5, "text": "The"},
            {"start": 0.6, "end": 1.0, "text": "AI"},
            {"start": 1.1, "end": 1.5, "text": "model"},
            {"start": 13.0, "end": 13.4, "text": "Because"},
            {"start": 13.5, "end": 13.8, "text": "servers"},
            {"start": 13.9, "end": 14.2, "text": "overheat."},
        ]
        context = module.build_context_map(words, duration=20)
        self.assertEqual([item["id"] for item in context], ["context-0000", "context-0001"])
        self.assertIn("model", context[0]["topic_terms"])
        self.assertLess(context[0]["start"], context[1]["start"])

    def test_candidate_analysis_exposes_hook_development_and_payoff(self):
        words = [
            {"start": 0.0, "end": 0.3, "text": "Why"},
            {"start": 0.3, "end": 0.6, "text": "did"},
            {"start": 0.6, "end": 0.9, "text": "the"},
            {"start": 0.9, "end": 1.2, "text": "server"},
            {"start": 1.2, "end": 1.5, "text": "fail?"},
            {"start": 2.0, "end": 2.3, "text": "Because"},
            {"start": 2.3, "end": 2.6, "text": "the"},
            {"start": 2.6, "end": 3.0, "text": "cooling"},
            {"start": 3.0, "end": 3.4, "text": "system"},
            {"start": 3.4, "end": 3.8, "text": "stopped."},
            {"start": 4.0, "end": 4.3, "text": "That"},
            {"start": 4.3, "end": 4.6, "text": "means"},
            {"start": 4.6, "end": 5.0, "text": "the"},
            {"start": 5.0, "end": 5.3, "text": "whole"},
            {"start": 5.3, "end": 5.6, "text": "rack"},
            {"start": 5.6, "end": 6.0, "text": "overheated."},
        ]
        analysis = module.analyze_clip_candidate(words, 0, 8)
        self.assertTrue(analysis["hook"])
        self.assertTrue(analysis["development"])
        self.assertTrue(analysis["payoff"])
        self.assertGreater(analysis["score"], 0)
        self.assertTrue(analysis["standalone"])

    def test_context_dependent_opening_is_flagged(self):
        words = [
            {"start": 0.0, "end": 0.5, "text": "They"},
            {"start": 0.5, "end": 1.0, "text": "did"},
            {"start": 1.0, "end": 1.5, "text": "it"},
            {"start": 1.5, "end": 2.0, "text": "because"},
            {"start": 2.0, "end": 2.5, "text": "power"},
            {"start": 2.5, "end": 3.0, "text": "was"},
            {"start": 3.0, "end": 3.5, "text": "lost."},
        ]
        analysis = module.analyze_clip_candidate(words, 0, 5)
        self.assertFalse(analysis["standalone"])
        self.assertEqual(analysis["penalties"]["context_dependent_opening"], 2)

    def test_semantic_similarity_catches_repeated_moment_without_time_overlap(self):
        first = "The company changed its AI pricing because inference costs doubled. That is why customers paid more."
        repeated = "The company changed its AI pricing because inference costs doubled. That is why customers paid more, according to the report."
        unrelated = "A football club announced a new stadium and signed two players."
        self.assertGreaterEqual(module._semantic_clip_similarity(first, repeated), module.SEMANTIC_DUPLICATE_THRESHOLD)
        self.assertLess(module._semantic_clip_similarity(first, unrelated), module.SEMANTIC_DUPLICATE_THRESHOLD)

    def test_clip_selector_rejects_semantically_repeated_windows(self):
        words = []
        text = "The company changed AI prices because model inference costs doubled. That is why customers paid more. "
        tokens = text.split()
        for index in range(1200):
            start = index * 0.5
            token = tokens[index % len(tokens)]
            words.append({"start": start, "end": start + 0.3, "text": token})
        used_text = " ".join(tokens * 2)
        with self.assertRaisesRegex(RuntimeError, "semantically distinct"):
            module.select_clip_with_analysis(words, 600, used_texts=[used_text])

    def test_sentence_boundary_alignment_uses_nearby_sentence_edges(self):
        words = [
            {"start": 20.0, "end": 20.4, "text": "The"},
            {"start": 20.5, "end": 20.8, "text": "first"},
            {"start": 20.9, "end": 21.0, "text": "sentence."},
            {"start": 21.1, "end": 21.4, "text": "The"},
            {"start": 21.5, "end": 21.8, "text": "second"},
            {"start": 21.9, "end": 22.2, "text": "sentence."},
            {"start": 46.0, "end": 46.3, "text": "The"},
            {"start": 46.4, "end": 46.8, "text": "final"},
            {"start": 47.0, "end": 47.4, "text": "sentence."},
            {"start": 47.5, "end": 47.8, "text": "And"},
            {"start": 47.9, "end": 48.1, "text": "done."},
        ]
        start, end = module.align_clip_sentence_boundaries(words, 21.8, 48.8)
        self.assertAlmostEqual(start, 21.1, places=2)
        self.assertAlmostEqual(end, 48.1, places=2)

    def test_sentence_boundary_alignment_never_falls_back_to_mid_sentence_start(self):
        words = []
        cursor = 0.0
        script = [
            "The stolen source code created a real security problem.",
            "and it may help a competitor understand design choices that stay hidden.",
            "The company later confirmed the intrusion and cut off access.",
            "quoted in the reporting, described it as the first disclosed event.",
            "Investigators still do not know who received the copied files.",
            "Why would leaked model code matter to a rival lab?",
            "Because it can reveal design choices that took years to invent.",
            "That is why the disclosure is narrower than a total compromise.",
        ]
        while cursor < 90:
            for sentence in script:
                for token in sentence.split():
                    words.append({"start": round(cursor, 3), "end": round(cursor + 0.28, 3), "text": token})
                    cursor += 0.34
                cursor += 0.28
        mid_start = next(word["start"] for word in words if word["text"] == "and")
        aligned = module.align_clip_sentence_boundaries(words, mid_start, mid_start + 40)
        self.assertIsNotNone(aligned)
        start, end = aligned
        opening = next(word["text"] for word in words if word["start"] >= start)
        self.assertFalse(opening[:1].islower(), opening)
        self.assertNotIn(module._token_core(opening), module._CLIP_CONJUNCTION_STARTS)
        self.assertNotIn(module._token_core(opening), module._CLIP_PREPOSITION_STARTS)
        self.assertGreaterEqual(end - start, module.CLIP_MIN_SECONDS)
        self.assertLessEqual(end - start, module.CLIP_MAX_SECONDS)
        selected = [word for word in words if word["start"] >= start and word["end"] <= end]
        self.assertTrue(module._ends_sentence(selected[-1]["text"]))
        self.assertNotEqual(start, mid_start)

        text, clip_start, clip_end, selected_words, _ = module.select_clip_with_analysis(words, 90)
        first = selected_words[0]["text"]
        self.assertTrue(module.is_clean_clip_opening(first, mixed_case=True), text)
        self.assertFalse(text.lower().startswith("and "))
        self.assertFalse(text.lower().startswith("quoted "))
        self.assertTrue(module._ends_sentence(selected_words[-1]["text"]))
        self.assertGreaterEqual(clip_end - clip_start, module.CLIP_MIN_SECONDS)

    def test_short_title_is_hook_derived_hashtag_free_and_distinct(self):
        source_title = "Google Gemini Source Code Theft Explained In Full Detail"
        question_title = module.build_short_title(
            "Why would leaked model code matter to a rival lab?",
            source_title,
        )
        self.assertNotIn("#", question_title)
        self.assertLess(len(question_title), 70)
        self.assertNotEqual(question_title.casefold(), source_title.casefold())
        self.assertIn("leaked model code", question_title.casefold())

        statement_title = module.build_short_title(
            "The company later confirmed the intrusion and cut off access.",
            source_title,
        )
        self.assertNotIn("#", statement_title)
        self.assertLess(len(statement_title), 70)
        self.assertNotEqual(statement_title.casefold(), source_title.casefold())
        self.assertTrue(statement_title)

        colliding = module.build_short_title(source_title, source_title)
        self.assertNotIn("#", colliding)
        self.assertLess(len(colliding), 70)
        self.assertNotEqual(
            module._normalize_title_key(colliding),
            module._normalize_title_key(source_title),
        )

        hashed = module.build_short_title("Why this leak matters #Shorts #AI", source_title)
        self.assertNotIn("#", hashed)
        self.assertLess(len(hashed), 70)

        validated = module.validated_short_title(
            "Why did the cooling system stop during the overnight render?",
            {"title": source_title},
            {"hook": "Why did the cooling system stop during the overnight render?"},
        )
        self.assertNotIn("#", validated)
        self.assertLess(len(validated), 70)
        self.assertTrue(validated)

    def test_clip_cannot_drop_leading_article_before_age_fragment(self):
        words = []
        cursor = 0.0
        sentences = [
            "The overnight briefing opened with a routine security update.",
            "A 35-year-old identified as the concert promoter was arrested.",
            "Investigators later confirmed the arrest happened after the show.",
            "That is why the venue tightened bag checks before the next date.",
            "Why did the promoter try to leave through the side entrance?",
            "Because cameras already covered every public exit from the hall.",
        ]
        for sentence in sentences:
            tokens = sentence.replace("35-year-old", "35 -year -old").split()
            for index, token in enumerate(tokens):
                words.append({"start": round(cursor, 3), "end": round(cursor + 0.28, 3), "text": token})
                # Reproduce the dry-run split: a pause after the leading article "A".
                cursor += 0.70 if token == "A" else 0.34
            cursor += 0.28
        while cursor < 90:
            for sentence in sentences:
                tokens = sentence.replace("35-year-old", "35 -year -old").split()
                for token in tokens:
                    words.append({"start": round(cursor, 3), "end": round(cursor + 0.28, 3), "text": token})
                    cursor += 0.34
                cursor += 0.28

        age_index = next(index for index, word in enumerate(words) if word["text"] == "35")
        article_index = age_index - 1
        self.assertEqual(words[article_index]["text"], "A")
        self.assertFalse(module.is_valid_clip_start(words, age_index, mixed_case=True))
        self.assertTrue(module.is_valid_clip_start(words, article_index, mixed_case=True))

        aligned = module.align_clip_sentence_boundaries(
            words, words[age_index]["start"], words[age_index]["start"] + 38
        )
        self.assertIsNotNone(aligned)
        start, end = aligned
        opening = next(word["text"] for word in words if word["start"] >= start)
        self.assertNotEqual(opening, "35")
        selected = [word for word in words if word["start"] >= start and word["end"] <= end]
        selected_text = " ".join(word["text"] for word in selected)
        self.assertFalse(selected_text.startswith("35 "))
        self.assertFalse(selected_text.startswith("-year"))
        for span_start, _span_end in module.complete_sentence_spans(words):
            span_opening = next(word["text"] for word in words if word["start"] >= span_start)
            self.assertNotEqual(span_opening, "35")
            self.assertNotEqual(span_opening, "-year")
            self.assertNotEqual(span_opening, "-old")

        text, clip_start, clip_end, selected_words, analysis = module.select_clip_with_analysis(words, 90)
        self.assertNotEqual(selected_words[0]["text"], "35")
        self.assertFalse(text.startswith("35 "))
        self.assertFalse(text.startswith("-year"))
        if "35 -year -old" in text:
            self.assertIn("A 35 -year -old identified as the concert promoter was arrested.", text)
        title = module.validated_short_title(text, {"title": "Concert promoter arrest explained"}, analysis)
        self.assertNotIn("#", title)
        self.assertLess(len(title), 70)
        self.assertGreaterEqual(clip_end - clip_start, module.CLIP_MIN_SECONDS)

    def test_dry_run_logs_validated_short_title_before_ok(self):
        source = SCRIPT.read_text(encoding="utf-8")
        dry_run_block = source[source.index("    if args.dry_run:"):source.index("    from youtube_quota import")]
        self.assertIn("validated_short_title", dry_run_block)
        self.assertIn("SHORT_TITLE", dry_run_block)
        self.assertLess(dry_run_block.index("SHORT_TITLE"), dry_run_block.index("SHORT_DRY_RUN_OK"))
        self.assertIn("title={title}", dry_run_block)

    def test_shorts_workflow_uses_base_whisper_model(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertNotIn("SHORTS_WHISPER_MODEL: tiny", workflow)
        self.assertEqual(workflow.count("SHORTS_WHISPER_MODEL: base"), 2)
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('SHORTS_WHISPER_MODEL", "base"', source)

    def test_edit_plan_keeps_source_identity_and_word_timestamps(self):
        words = [
            {"start": 10.1, "end": 10.4, "text": "Why"},
            {"start": 10.5, "end": 10.8, "text": "now?"},
            {"start": 11.0, "end": 11.3, "text": "Because"},
            {"start": 11.4, "end": 11.7, "text": "it"},
            {"start": 11.8, "end": 12.2, "text": "matters."},
        ]
        analysis = {
            "hook": "Why now?", "development": "Because",
            "payoff": "It matters.", "score": 7.0,
        }
        plan = module.build_short_edit_plan(
            "astrotobby", "first", "2026-12-27",
            {"id": "source-123", "title": "Verified source"},
            10.0, 13.0, words, analysis,
        )
        self.assertEqual(plan["source_video_id"], "source-123")
        self.assertEqual(plan["visual_policy"], "original-source-footage-only")
        self.assertEqual(len(plan["word_timing"]), 5)
        self.assertAlmostEqual(plan["word_timing"][0]["start"], 0.1, places=2)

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
        from datetime import datetime, timedelta, timezone
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("Africa/Nairobi")
        now = datetime(2026, 12, 31, 22, 0, tzinfo=tz)
        recent_attempt = (now.astimezone(timezone.utc) - timedelta(minutes=20)).isoformat()
        ledger = {"slots": {
            "astrotobby:2026-12-31:first": {"verified_public": True},
            "digital_nomad:2026-12-31:first": {"last_attempt_at": recent_attempt},
        }}
        due = module.due_overdue_slots(now=now, ledger=ledger)
        keys = [item["slot_key"] for item in due]
        self.assertNotIn("astrotobby:2026-12-31:first", keys)
        self.assertNotIn("digital_nomad:2026-12-31:first", keys)
        self.assertEqual(keys, [
            "astrotobby:2026-12-31:second",
            "digital_nomad:2026-12-31:second",
        ])
        self.assertTrue(all(item["date"] >= "2026-12-31" for item in due))

    def test_overdue_recovery_does_not_republish_pre_campaign_backlog(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        now = datetime(2026, 12, 31, 23, 0, tzinfo=ZoneInfo("Africa/Nairobi"))
        due = module.due_overdue_slots(now=now, ledger={"slots": {}})
        self.assertTrue(due)
        self.assertTrue(all(item["date"] >= module.RECOVERY_START_DATE.isoformat() for item in due))
        self.assertFalse(any(item["date"] < "2026-12-31" for item in due))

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
        words = self._transcript_from_sentences(
            [
                "Why did the cooling system stop during the overnight render?",
                "The backup fans never started after the sudden power flicker.",
                "That is why the whole rack overheated before morning.",
            ],
            duration=240.0,
        )
        a = module.select_clip(words, 240)
        b = module.select_clip(words, 240, [(a[1], a[2])])
        self.assertNotEqual((a[1], a[2]), (b[1], b[2]))


    def test_upload_writes_the_idempotency_marker_into_tags_and_description(self):
        """YouTube can drop tags, and find_existing_marker() accepts a description hit.

        Writing the marker only to tags would let a recovery run re-upload the same
        slot when the tags were normalised away.
        """
        import sys
        import types

        captured = {}

        class FakeRequest:
            def next_chunk(self):
                return None, {"id": "short-123"}

        class FakeVideos:
            def insert(self, part=None, body=None, media_body=None):
                captured["body"] = body
                captured["part"] = part
                return FakeRequest()

        class FakeYouTube:
            def videos(self):
                return FakeVideos()

        fake_http = types.ModuleType("googleapiclient.http")
        fake_http.MediaFileUpload = lambda *args, **kwargs: object()
        fake_google = types.ModuleType("googleapiclient")
        fake_google.http = fake_http

        saved = {name: sys.modules.get(name) for name in ("googleapiclient", "googleapiclient.http")}
        sys.modules["googleapiclient"] = fake_google
        sys.modules["googleapiclient.http"] = fake_http
        try:
            with tempfile.TemporaryDirectory() as directory:
                clip = Path(directory) / "clip.mp4"
                clip.write_bytes(b"0" * 32)
                marker_value = module.marker("astrotobby", "2026-12-27", "first", "video123")
                module.upload(
                    FakeYouTube(),
                    "astrotobby",
                    clip,
                    {"id": "video123", "title": "A long-form source title"},
                    "astrotobby:2026-12-27:first",
                    marker_value,
                    1,
                    clip_text="Why did the cooling system stop during the overnight render?",
                    analysis={"hook": "Why did the cooling system stop during the overnight render?"},
                )
        finally:
            for name, value in saved.items():
                if value is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = value

        snippet = captured["body"]["snippet"]
        self.assertIn(marker_value, snippet["tags"])
        self.assertIn(marker_value, snippet["description"])
        self.assertTrue(snippet["description"].startswith(marker_value),
                        "marker must survive the description length cap")
        self.assertNotIn("#", snippet["title"])
        self.assertNotIn("#", snippet["description"])
        self.assertLess(len(snippet["title"]), 70)
        self.assertNotEqual(snippet["title"], "A long-form source title")
        self.assertIn("cooling system", snippet["title"].casefold())



    def test_corrupt_shorts_ledger_recovers_from_the_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            ledger = state / "ledger.json"
            backup = Path(str(ledger) + ".bak")
            ledger.write_text("{ truncated", encoding="utf-8")
            backup.write_text(
                json.dumps({"slots": {"astrotobby:2026-12-27:first": {"status": "verified_public"}}}),
                encoding="utf-8",
            )
            original = (module.LEDGER, module.STATE)
            module.LEDGER, module.STATE = ledger, state
            try:
                data = module.load_ledger()
                self.assertIn("astrotobby:2026-12-27:first", data["slots"])
                # The primary file is healed so the next write starts from good state.
                self.assertEqual(
                    json.loads(ledger.read_text(encoding="utf-8"))["slots"]["astrotobby:2026-12-27:first"]["status"],
                    "verified_public",
                )
            finally:
                module.LEDGER, module.STATE = original

    def test_two_corrupt_ledgers_still_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            ledger = state / "ledger.json"
            backup = Path(str(ledger) + ".bak")
            ledger.write_text("{ truncated", encoding="utf-8")
            backup.write_text("also broken", encoding="utf-8")
            original = (module.LEDGER, module.STATE)
            module.LEDGER, module.STATE = ledger, state
            try:
                with self.assertRaises(RuntimeError):
                    module.load_ledger()
            finally:
                module.LEDGER, module.STATE = original

    def test_all_shorts_workflow_jobs_require_owner_clone(self):
        import re
        workflow = WORKFLOW.read_text(encoding="utf-8")
        jobs = workflow.split("\njobs:\n", 1)[1]
        parts = re.split(r"(?m)^  ([a-zA-Z0-9_-]+):\n", jobs)
        found = dict(zip(parts[1::2], parts[2::2]))
        self.assertEqual(set(found), {"source-short", "recover-overdue"})
        for name, body in found.items():
            with self.subTest(job=name):
                job_settings = body.split("\n    steps:\n", 1)[0]
                self.assertIn("      REQUIRE_CLONED_VOICE: 'true'", job_settings)
                self.assertEqual(body.count("REQUIRE_CLONED_VOICE:"), 1)

    def test_shorts_cli_forces_clone_only_for_normal_and_recovery_runs(self):
        import os
        from unittest.mock import patch

        for flag in (None, "false"):
            for recovery in (False, True):
                with self.subTest(flag=flag, recovery=recovery), tempfile.TemporaryDirectory() as directory:
                    ledger_path = Path(directory) / "longform.json"
                    ledger_path.write_text(json.dumps({"jobs": {
                        "legacy": {"channel": "digital_nomad", "video_id": "legacy-edge", "voice_provider": "edge-tts"},
                        "clone": {
                            "channel": "digital_nomad", "video_id": "clone-source", "voice_provider": "chatterbox",
                            "voice_clone": {
                                "provider": "chatterbox", "channel": "digital_nomad", "model": "standard",
                                "reference_fingerprint": "sha256:0123456789abcdefabcd",
                            },
                        },
                    }}), encoding="utf-8")
                    seen = []

                    def fake_execute(args):
                        seen.append((
                            module.owner_clone_required(),
                            module.owner_clone_source_is_eligible("digital_nomad", "legacy-edge"),
                            module.owner_clone_source_is_eligible("digital_nomad", "clone-source"),
                        ))
                        return 0

                    argv = ["publish_source_shorts.py", "--recover-overdue"] if recovery else [
                        "publish_source_shorts.py", "--channel", "digital_nomad",
                        "--date", "2026-12-30", "--slot", "second",
                    ]
                    env = dict(os.environ)
                    env.pop("REQUIRE_CLONED_VOICE", None)
                    if flag is not None:
                        env["REQUIRE_CLONED_VOICE"] = flag
                    candidates = [{"channel": "digital_nomad", "date": "2026-12-30", "slot": "second"}]
                    with patch.dict(os.environ, env, clear=True), \
                         patch.object(module, "LONGFORM_LEDGER", ledger_path), \
                         patch.object(module, "load_ledger", return_value={"slots": {}}), \
                         patch.object(module, "due_overdue_slots", return_value=candidates), \
                         patch.object(module, "execute_slot", side_effect=fake_execute), \
                         patch.object(module.sys, "argv", argv):
                        self.assertEqual(module.main(), 0)
                    self.assertEqual(seen, [(True, False, True)])

    def test_clone_only_explicit_short_rejects_legacy_edge_source(self):
        import os
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            ledger_path = Path(directory) / "longform.json"
            ledger_path.write_text(json.dumps({"jobs": {
                "legacy": {"channel": "astrotobby", "video_id": "legacy-edge", "voice_provider": "edge-tts"},
            }}), encoding="utf-8")
            with patch.object(module, "LONGFORM_LEDGER", ledger_path), \
                 patch.object(module, "public_longform_sources", return_value=[
                     {"id": "legacy-edge", "title": "Legacy", "published_at": "2026-12-27T08:00:00Z"}
                 ]), \
                 patch.dict(os.environ, {"REQUIRE_CLONED_VOICE": "true"}):
                with self.assertRaisesRegex(RuntimeError, "lacks verified approved owner"):
                    module.select_source_for_slot(
                        object(), "astrotobby", Path(directory), "/runner/source.mp4",
                        source_video_id="legacy-edge",
                    )

    def test_clone_only_latest_retained_recovery_skips_edge_tts_source(self):
        import hashlib
        import os
        from unittest.mock import patch

        candidates = [
            {"id": "3gbqJawsB1o", "title": "Edge narrated source", "published_at": "2026-12-30T05:54:00Z"},
            {"id": "clone-source", "title": "Owner clone source", "published_at": "2026-12-29T08:00:00Z"},
        ]
        payload = b"x" * 2_000_000
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            ledger_path = work / "longform.json"
            ledger_path.write_text(json.dumps({"jobs": {
                "edge": {
                    "job_id": "edge",
                    "channel": "astrotobby",
                    "video_id": "3gbqJawsB1o",
                    "voice_provider": "edge-tts",
                },
                "clone": {
                    "job_id": "clone",
                    "channel": "astrotobby",
                    "video_id": "clone-source",
                    "voice_provider": "chatterbox",
                    "voice_clone": {
                        "provider": "chatterbox",
                        "channel": "astrotobby",
                        "model": "standard",
                        "reference_fingerprint": "sha256:0123456789abcdefabcd",
                    },
                },
            }}), encoding="utf-8")

            def fake_gh(args, **kwargs):
                if args[:3] == ["gh", "release", "view"]:
                    tag = args[3]
                    if tag == "longform-source-clone":
                        return subprocess.CompletedProcess(args, 0, "", "")
                    return subprocess.CompletedProcess(args, 1, "", "missing")
                if args[:3] == ["gh", "release", "download"]:
                    destination = Path(args[args.index("--dir") + 1])
                    destination.mkdir(parents=True, exist_ok=True)
                    (destination / "video_16x9.mp4").write_bytes(payload)
                    manifest = {
                        "schema_version": 1,
                        "job_id": "clone",
                        "channel": "astrotobby",
                        "video_id": "clone-source",
                        "source_size_bytes": len(payload),
                        "source_sha256": hashlib.sha256(payload).hexdigest(),
                        "asset_files": ["video_16x9.mp4"],
                        "asset_sizes_bytes": [len(payload)],
                    }
                    (destination / "source_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
                    return subprocess.CompletedProcess(args, 0, "", "")
                self.fail(f"Unexpected GitHub CLI invocation: {args}")

            with patch.object(module, "LONGFORM_LEDGER", ledger_path), \
                 patch.object(module, "public_longform_sources", return_value=candidates), \
                 patch.object(module.subprocess, "run", side_effect=fake_gh), \
                 patch("resolve_longform_source_media.resolve_source_media",
                       return_value={"size_bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}), \
                 patch.dict(os.environ, {"REQUIRE_CLONED_VOICE": "true"}):
                selected, local_file = module.latest_source_with_media(object(), "astrotobby", work)
                with patch.object(module, "public_longform_sources", return_value=candidates[:1]):
                    with self.assertRaisesRegex(RuntimeError, "No retained original MP4"):
                        module.latest_source_with_media(object(), "astrotobby", work / "edge-only")
                self.assertEqual(selected["id"], "clone-source")
                self.assertGreater(local_file.stat().st_size, 1_000_000)

    def test_short_upload_rechecks_clone_provenance(self):
        import argparse
        import copy
        import os
        import sys
        import types
        from unittest.mock import patch

        state = {"slots": {}}
        source = {"id": "source", "title": "Source", "duration": 300}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            longform = root / "longform.json"
            longform.write_text(json.dumps({"jobs": {}}), encoding="utf-8")
            quota = types.ModuleType("youtube_quota")
            quota.defer_until_iso = lambda: ""
            quota.is_quota_exceeded_error = lambda exc: False
            quota.slot_allowed = lambda *args, **kwargs: (True, "")
            args = argparse.Namespace(
                channel="astrotobby", date="2026-12-30", slot="second", dry_run=False,
                source_file="__latest_retained__", source_video_id=None, recovery=True,
            )
            with patch.dict(os.environ, {"REQUIRE_CLONED_VOICE": "true"}), \
                 patch.dict(sys.modules, {"youtube_quota": quota}), \
                 patch.object(module, "ROOT", root), \
                 patch.object(module, "LONGFORM_LEDGER", longform), \
                 patch.object(module, "load_ledger", side_effect=lambda: copy.deepcopy(state)), \
                 patch.object(module, "save_ledger"), \
                 patch.object(module, "load_credentials", return_value=object()), \
                 patch.object(module, "select_source_for_slot", return_value=(source, root / "source.mp4")), \
                 patch.object(module, "find_existing_marker", return_value=None), \
                 patch.object(module, "transcribe", return_value=[]), \
                 patch.object(module, "select_clip_with_analysis", return_value=("text", 0, 40, [], {})), \
                 patch.object(module, "build_short_edit_plan", return_value={}), \
                 patch.object(module, "render_clip"), \
                 patch.object(module.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "40.0", "")), \
                 patch.object(module, "upload") as upload:
                with self.assertRaisesRegex(RuntimeError, "lacks verified approved owner"):
                    module.publish_slot(args)
                upload.assert_not_called()

    def test_scheduled_slot_date_keeps_kenya_day_when_run_starts_after_midnight(self):
        from datetime import datetime, timezone
        # 08:30 UTC is the 11:30 EAT Astro Tobby first slot. A run delayed until
        # 21:30 UTC is already 00:30 EAT the next Kenya morning.
        delayed = datetime(2027, 1, 1, 21, 30, tzinfo=timezone.utc)
        self.assertEqual(module.scheduled_slot_date("30 8 * * *", now=delayed), "2027-01-01")
        on_time = datetime(2027, 1, 1, 8, 45, tzinfo=timezone.utc)
        self.assertEqual(module.scheduled_slot_date("30 8 * * *", now=on_time), "2027-01-01")
        retry = datetime(2027, 1, 1, 22, 10, tzinfo=timezone.utc)
        self.assertEqual(module.scheduled_slot_date("30 9 * * *", now=retry), "2027-01-01")
        digital_second = datetime(2027, 1, 1, 21, 5, tzinfo=timezone.utc)
        self.assertEqual(module.scheduled_slot_date("30 16 * * *", now=digital_second), "2027-01-01")

    def test_shorts_workflow_uses_scheduled_slot_date_for_blank_schedule_runs(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn('publish_source_shorts.py --scheduled-slot-date "$SCHEDULE"', workflow)
        self.assertIn("REQUIRE_CLONED_VOICE: 'true'", workflow)
        self.assertEqual(workflow.count("REQUIRE_CLONED_VOICE: 'true'"), 2)

    def test_find_existing_marker_paginates_past_the_first_fifty_uploads(self):
        marker_value = "AI-GEMS-SHORT:paginatedmarker"
        first_page_ids = [f"recent-{index:02d}" for index in range(50)]
        page_calls = []

        class Request:
            def __init__(self, payload):
                self.payload = payload

            def execute(self):
                return self.payload

        class Endpoint:
            def __init__(self, handler):
                self.handler = handler

            def list(self, **kwargs):
                return Request(self.handler(kwargs))

        class FakeYouTube:
            def channels(self):
                return Endpoint(lambda kwargs: {
                    "items": [{"contentDetails": {"relatedPlaylists": {"uploads": "uploads-playlist"}}}]
                })

            def playlistItems(self):
                def handle(kwargs):
                    page_calls.append(kwargs.get("pageToken"))
                    if kwargs.get("pageToken") == "page-2":
                        return {"items": [{"contentDetails": {"videoId": "older-short"}}]}
                    return {
                        "items": [{"contentDetails": {"videoId": item}} for item in first_page_ids],
                        "nextPageToken": "page-2",
                    }
                return Endpoint(handle)

            def videos(self):
                def handle(kwargs):
                    rows = []
                    for video_id in kwargs["id"].split(","):
                        snippet = {"tags": [], "description": ""}
                        if video_id == "older-short":
                            snippet = {"tags": [marker_value], "description": marker_value}
                        rows.append({"id": video_id, "snippet": snippet, "status": {}, "processingDetails": {}})
                    return {"items": rows}
                return Endpoint(handle)

        found = module.find_existing_marker(FakeYouTube(), "astrotobby", marker_value)
        self.assertEqual(page_calls, [None, "page-2"])
        self.assertEqual(found["id"], "older-short")

    def test_permanent_release_failure_falls_back_to_legacy_artifact_then_social(self):
        import os
        from unittest.mock import patch

        payload = b"x" * 1_100_000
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
                        "voice_provider": "chatterbox",
                        "voice_clone": {
                            "provider": "chatterbox",
                            "channel": "astrotobby",
                            "model": "standard",
                            "reference_fingerprint": "sha256:0123456789abcdefabcd",
                        },
                    }
                }
            }), encoding="utf-8")

            def fake_gh_artifact(args, **kwargs):
                if args[:3] == ["gh", "release", "view"] and args[3] == "longform-source-job-1":
                    return subprocess.CompletedProcess(args, 0, "", "")
                if args[:3] == ["gh", "release", "download"] and args[3] == "longform-source-job-1":
                    return subprocess.CompletedProcess(args, 1, "", "permanent missing assets")
                if args[:3] == ["gh", "run", "download"]:
                    destination = Path(args[args.index("--dir") + 1])
                    destination.mkdir(parents=True, exist_ok=True)
                    (destination / "video_16x9.mp4").write_bytes(payload)
                    (destination / "ledger.json").write_text(json.dumps({
                        "jobs": {
                            "job-1": {
                                "video_id": "vid-1",
                                "channel": "astrotobby",
                                "workflow_run_id": "123",
                                "artifact_name": "longform-astrotobby-123",
                            }
                        }
                    }), encoding="utf-8")
                    return subprocess.CompletedProcess(args, 0, "", "")
                return subprocess.CompletedProcess(args, 1, "", "missing")

            with patch.object(module, "LONGFORM_LEDGER", ledger_path), \
                 patch.object(module.subprocess, "run", side_effect=fake_gh_artifact), \
                 patch.dict(os.environ, {"REQUIRE_CLONED_VOICE": "true"}):
                restored = module.resolve_saved_longform_source(
                    "astrotobby", {"id": "vid-1"}, root / "work-artifact"
                )
            self.assertTrue(restored.is_file())
            self.assertGreater(restored.stat().st_size, 1_000_000)

            def fake_gh_social(args, **kwargs):
                if args[:3] == ["gh", "release", "view"] and args[3] == "longform-source-job-1":
                    return subprocess.CompletedProcess(args, 1, "", "missing")
                if args[:3] == ["gh", "run", "download"]:
                    return subprocess.CompletedProcess(args, 1, "", "artifact expired")
                if args[:3] == ["gh", "release", "view"] and args[3] == "social-handoff-job-1":
                    return subprocess.CompletedProcess(args, 0, "", "")
                if args[:3] == ["gh", "release", "download"] and args[3] == "social-handoff-job-1":
                    destination = Path(args[args.index("--dir") + 1])
                    destination.mkdir(parents=True, exist_ok=True)
                    (destination / "video_16x9.mp4").write_bytes(payload)
                    (destination / "manifest.json").write_text(json.dumps({
                        "job_id": "job-1",
                        "channel": "astrotobby",
                        "video_id": "vid-1",
                    }), encoding="utf-8")
                    return subprocess.CompletedProcess(args, 0, "", "")
                return subprocess.CompletedProcess(args, 1, "", "missing")

            with patch.object(module, "LONGFORM_LEDGER", ledger_path), \
                 patch.object(module.subprocess, "run", side_effect=fake_gh_social), \
                 patch.dict(os.environ, {"REQUIRE_CLONED_VOICE": "true"}):
                restored = module.resolve_saved_longform_source(
                    "astrotobby", {"id": "vid-1"}, root / "work-social"
                )
            self.assertTrue(restored.is_file())

            def fake_gh_none(args, **kwargs):
                return subprocess.CompletedProcess(args, 1, "", "missing")

            with patch.object(module, "LONGFORM_LEDGER", ledger_path), \
                 patch.object(module.subprocess, "run", side_effect=fake_gh_none), \
                 patch.dict(os.environ, {"REQUIRE_CLONED_VOICE": "true"}):
                self.assertIsNone(
                    module.resolve_saved_longform_source(
                        "astrotobby", {"id": "vid-1"}, root / "work-none"
                    )
                )

    def test_overdue_recovery_does_not_count_quota_deferred_slots_as_recovered(self):
        from unittest.mock import patch
        calls = []
        ledger = {"slots": {}}

        def fake_execute(args):
            calls.append((args.channel, args.date, args.slot))
            key = f"{args.channel}:{args.date}:{args.slot}"
            if args.channel == "astrotobby":
                ledger["slots"][key] = {"status": "quota_deferred", "quota_deferred": True}
                return 0
            ledger["slots"][key] = {"status": "verified_public", "verified_public": True}
            return 0

        candidates = [
            {"channel": "astrotobby", "date": "2026-12-31", "slot": "first",
             "slot_key": "astrotobby:2026-12-31:first"},
            {"channel": "digital_nomad", "date": "2026-12-31", "slot": "first",
             "slot_key": "digital_nomad:2026-12-31:first"},
        ]
        with patch.object(module, "load_ledger", side_effect=lambda: ledger), \
             patch.object(module, "due_overdue_slots", return_value=candidates), \
             patch.object(module, "execute_slot", side_effect=fake_execute), \
             patch.object(module.sys, "argv", ["publish_source_shorts.py", "--recover-overdue"]):
            self.assertEqual(module.main(), 0)
        self.assertEqual(calls, [
            ("astrotobby", "2026-12-31", "first"),
            ("digital_nomad", "2026-12-31", "first"),
        ])

    def test_two_shorts_per_channel_per_day_cap_is_enforced(self):
        self.assertEqual(module.SHORTS_PER_CHANNEL_PER_DAY, 2)
        ledger = {"slots": {
            "astrotobby:2026-12-31:first": {"short_video_id": "aaa", "verified_public": True},
            "astrotobby:2026-12-31:second": {"short_video_id": "bbb", "verified_public": True},
        }}
        self.assertEqual(
            module.channel_date_short_uploads(ledger, "astrotobby", "2026-12-31"),
            2,
        )
        from datetime import datetime
        from zoneinfo import ZoneInfo
        now = datetime(2026, 12, 31, 22, 0, tzinfo=ZoneInfo("Africa/Nairobi"))
        due = module.due_overdue_slots(now=now, ledger=ledger)
        self.assertFalse(any(item["channel"] == "astrotobby" and item["date"] == "2026-12-31" for item in due))

    def test_stored_markers_include_attempt_history(self):
        entry = {
            "marker": "AI-GEMS-SHORT:current",
            "attempt_history": [
                {"marker": "AI-GEMS-SHORT:previous"},
                {"marker": "AI-GEMS-SHORT:current"},
            ],
        }
        self.assertEqual(
            module.stored_slot_markers(entry),
            ["AI-GEMS-SHORT:current", "AI-GEMS-SHORT:previous"],
        )

    def test_recovery_start_date_remains_campaign_start(self):
        self.assertEqual(module.RECOVERY_START_DATE.isoformat(), "2026-12-31")
        self.assertEqual(len(module.SHORTS_SCHEDULE), 4)

    def _custom_scheduled_entry(self, video_id="custom123"):
        return {
            "status": "scheduled",
            "short_video_id": video_id,
            "verified_public": False,
            "custom_cloned_voice": True,
            "source_kind": "custom_cloned_voice",
        }

    def test_custom_scheduled_astro_tobby_slot_counts_toward_daily_cap(self):
        ledger = {"slots": {
            "astrotobby:2027-01-14:first": self._custom_scheduled_entry("aaa"),
            "astrotobby:2027-01-14:second": self._custom_scheduled_entry("bbb"),
        }}
        self.assertEqual(module.channel_date_short_uploads(ledger, "astrotobby", "2027-01-14"), 2)
        self.assertTrue(module.custom_short_occupies_slot(ledger["slots"]["astrotobby:2027-01-14:first"]))

    def test_daily_retry_and_catch_up_skip_live_custom_astro_tobby_slots(self):
        import argparse
        from datetime import datetime
        from unittest.mock import patch
        from zoneinfo import ZoneInfo

        ledger = {"slots": {
            "astrotobby:2027-01-14:first": self._custom_scheduled_entry("custom-first"),
            "astrotobby:2027-01-14:second": self._custom_scheduled_entry("custom-second"),
        }}
        now = datetime(2027, 1, 14, 22, 0, tzinfo=ZoneInfo("Africa/Nairobi"))
        due = module.due_overdue_slots(now=now, ledger=ledger)
        self.assertFalse(any(
            item["channel"] == "astrotobby" and item["date"] == "2027-01-14" for item in due
        ))
        args = argparse.Namespace(
            channel="astrotobby", date="2027-01-14", slot="first", dry_run=False,
            source_file="__latest_retained__", source_video_id=None, recovery=True,
        )
        with patch.object(module, "load_ledger", return_value=ledger), \
             patch.object(module, "save_ledger") as save_ledger, \
             patch.object(module, "load_credentials") as load_credentials:
            self.assertEqual(module.publish_slot(args), 0)
            load_credentials.assert_not_called()
            save_ledger.assert_not_called()

    def test_dry_run_or_failed_custom_upload_leaves_astro_tobby_slot_open(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        ledger = {"slots": {
            "astrotobby:2027-01-14:first": {
                "status": "retry_pending",
                "short_video_id": None,
                "verified_public": False,
            }
        }}
        self.assertFalse(module.custom_short_occupies_slot(ledger["slots"]["astrotobby:2027-01-14:first"]))
        now = datetime(2027, 1, 14, 22, 0, tzinfo=ZoneInfo("Africa/Nairobi"))
        due = module.due_overdue_slots(now=now, ledger=ledger)
        keys = [item["slot_key"] for item in due]
        self.assertIn("astrotobby:2027-01-14:first", keys)

    def test_custom_slot_skip_does_not_affect_dijitol_nomad_or_other_dates(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        ledger = {"slots": {
            "astrotobby:2027-01-14:first": self._custom_scheduled_entry("custom-first"),
            "digital_nomad:2027-01-14:first": {
                "status": "scheduled",
                "short_video_id": "nomad-should-not-skip",
                "custom_cloned_voice": True,
                "source_kind": "custom_cloned_voice",
            },
        }}
        now = datetime(2027, 1, 15, 22, 0, tzinfo=ZoneInfo("Africa/Nairobi"))
        due = module.due_overdue_slots(now=now, ledger=ledger)
        keys = [item["slot_key"] for item in due]
        self.assertNotIn("astrotobby:2027-01-14:first", keys)
        self.assertIn("astrotobby:2027-01-14:second", keys)
        self.assertIn("astrotobby:2027-01-15:first", keys)
        self.assertIn("digital_nomad:2027-01-14:first", keys)
        self.assertEqual(
            module.channel_date_short_uploads(ledger, "digital_nomad", "2027-01-14"),
            1,
        )


if __name__ == "__main__":
    unittest.main()
