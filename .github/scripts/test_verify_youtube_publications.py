from __future__ import annotations

import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone

from verify_youtube_publications import (
    CHANNELS,
    _youtube_client,
    decide_video_action,
    has_due_jobs,
    run_verification,
)


NOW = datetime(2026, 11, 26, 10, 40, tzinfo=timezone.utc)
PUBLISH_AT = "2026-11-26T10:00:00Z"
CHANNEL_ID = CHANNELS["astrotobby"]["channel_id"]


def job(**overrides):
    value = {
        "job_id": "20261126_astrotobby_1300",
        "channel": "astrotobby",
        "channel_id": CHANNEL_ID,
        "publish_at": PUBLISH_AT,
        "video_id": "video123",
        "title": "A scheduled YouTube video",
        "package": {"title": "A scheduled YouTube video", "description": "Expected description"},
        "thumbnail_verified": True,
        "status": "scheduled",
    }
    value.update(overrides)
    return value


def video(**overrides):
    value = {
        "id": "video123",
        "snippet": {
            "channelId": CHANNEL_ID,
            "title": "A scheduled YouTube video",
            "description": "Expected description",
            "thumbnails": {"high": {"url": "https://i.ytimg.com/vi/video123/hqdefault.jpg"}},
        },
        "status": {
            "privacyStatus": "private",
            "publishAt": PUBLISH_AT,
            "uploadStatus": "processed",
            "selfDeclaredMadeForKids": False,
        },
        "processingDetails": {"processingStatus": "succeeded"},
    }
    value.update(overrides)
    return value


class FakeRequest:
    def __init__(self, callback):
        self.callback = callback

    def execute(self, num_retries=0):
        return self.callback()


class FakeVideos:
    def __init__(self, initial):
        self.current = initial
        self.update_calls = []

    def list(self, **kwargs):
        return FakeRequest(lambda: {"items": [] if self.current is None else [self.current]})

    def update(self, **kwargs):
        self.update_calls.append(kwargs)
        def update():
            body = kwargs["body"]
            self.current = {
                **self.current,
                "status": {**self.current.get("status", {}), **body["status"]},
            }
            return {"id": body["id"]}
        return FakeRequest(update)


class FakeYouTube:
    def __init__(self, initial):
        self._videos = FakeVideos(initial)

    def videos(self):
        return self._videos


class YouTubePublicationDecisionTests(unittest.TestCase):
    def test_already_public_video_is_only_verified(self):
        current = video(status={**video()["status"], "privacyStatus": "public"})
        self.assertEqual(
            decide_video_action(job(), current, CHANNEL_ID, NOW),
            (
                "verify_public",
                "YouTube reports public; channel, title, description, thumbnail and processing verified",
            ),
        )

    def test_correct_overdue_private_video_can_be_promoted(self):
        self.assertEqual(
            decide_video_action(job(), video(), CHANNEL_ID, NOW),
            (
                "promote_public",
                "channel, title, description, thumbnail, publishAt and completed-processing checks all passed",
            ),
        )

    def test_wrong_channel_is_never_promoted(self):
        current = video(snippet={"channelId": "UC_WRONG", "title": "A scheduled YouTube video"})
        action, reason = decide_video_action(job(), current, CHANNEL_ID, NOW)
        self.assertEqual(action, "manual_review")
        self.assertIn("channel ID", reason)

    def test_changed_youtube_publish_time_is_never_overwritten(self):
        current = video(status={**video()["status"], "publishAt": "2026-11-26T11:00:00Z"})
        action, reason = decide_video_action(job(), current, CHANNEL_ID, NOW)
        self.assertEqual(action, "manual_review")
        self.assertIn("publishAt", reason)

    def test_unlisted_video_is_not_changed(self):
        current = video(status={**video()["status"], "privacyStatus": "unlisted"})
        self.assertEqual(decide_video_action(job(), current, CHANNEL_ID, NOW)[0], "manual_review")

    def test_pending_processing_waits_without_promotion(self):
        current = video(processingDetails={"processingStatus": "processing"})
        action, reason = decide_video_action(job(), current, CHANNEL_ID, NOW)
        self.assertEqual(action, "wait")
        self.assertIn("not complete", reason)

    def test_failed_processing_needs_manual_review(self):
        current = video(processingDetails={"processingStatus": "failed"})
        self.assertEqual(decide_video_action(job(), current, CHANNEL_ID, NOW)[0], "manual_review")

    def test_public_video_with_pending_processing_is_not_verified(self):
        current = video(
            status={**video()["status"], "privacyStatus": "public", "uploadStatus": "uploaded"},
            processingDetails={"processingStatus": "processing"},
        )
        action, reason = decide_video_action(job(), current, CHANNEL_ID, NOW)
        self.assertEqual(action, "wait")
        self.assertIn("not complete", reason)

    def test_public_video_with_failed_processing_needs_manual_review(self):
        current = video(
            status={**video()["status"], "privacyStatus": "public"},
            processingDetails={"processingStatus": "failed"},
        )
        self.assertEqual(decide_video_action(job(), current, CHANNEL_ID, NOW)[0], "manual_review")

    def test_youtube_title_must_match_the_render_package(self):
        current = video(snippet={**video()["snippet"], "title": "Unexpected title"})
        action, reason = decide_video_action(job(), current, CHANNEL_ID, NOW)
        self.assertEqual(action, "manual_review")
        self.assertIn("title", reason)

    def test_youtube_description_must_match_the_render_package(self):
        current = video(snippet={**video()["snippet"], "description": "Unexpected description"})
        action, reason = decide_video_action(job(), current, CHANNEL_ID, NOW)
        self.assertEqual(action, "manual_review")
        self.assertIn("description", reason)

    def test_youtube_thumbnail_must_be_attached(self):
        current = video(snippet={**video()["snippet"], "thumbnails": {}})
        action, reason = decide_video_action(job(), current, CHANNEL_ID, NOW)
        self.assertEqual(action, "manual_review")
        self.assertIn("thumbnail", reason)

    def test_thumbnail_must_be_marked_verified_in_ledger(self):
        action, reason = decide_video_action(job(thumbnail_verified=False), video(), CHANNEL_ID, NOW)
        self.assertEqual(action, "manual_review")
        self.assertIn("thumbnail", reason)

    def test_private_video_metadata_mismatch_is_never_promoted(self):
        current = video(snippet={**video()["snippet"], "title": "Unexpected title"})
        self.assertEqual(decide_video_action(job(), current, CHANNEL_ID, NOW)[0], "manual_review")

    def test_ten_minute_grace_period_is_respected(self):
        now = datetime(2026, 11, 26, 10, 9, tzinfo=timezone.utc)
        self.assertEqual(decide_video_action(job(), video(), CHANNEL_ID, now)[0], "wait")

    def test_videos_more_than_24_hours_late_are_not_auto_promoted(self):
        now = datetime(2026, 11, 27, 10, 1, tzinfo=timezone.utc)
        action, reason = decide_video_action(job(), video(), CHANNEL_ID, now)
        self.assertEqual(action, "manual_review")
        self.assertIn("24 hours", reason)


class YouTubePublicationExecutionTests(unittest.TestCase):
    def test_ledger_channel_id_mismatch_is_not_sent_to_youtube(self):
        youtube = FakeYouTube(video())
        ledger_job = job(channel_id="UC_WRONG")
        ledger = {"jobs": {"job123": ledger_job}}
        result = run_verification(ledger, {"astrotobby": youtube}, NOW, apply_publication=True)

        self.assertEqual(youtube._videos.update_calls, [])
        self.assertEqual(ledger_job["status"], "scheduled")
        self.assertEqual(ledger_job["publication_check"]["state"], "manual_review")
        self.assertIn("ledger channel_id", ledger_job["publication_check"]["reason"])
        self.assertEqual(result["counts"]["manual_review"], 1)

    def test_due_preflight_skips_future_jobs_and_quarantined_manual_reviews(self):
        future = NOW + timedelta(hours=1)
        ledger = {"jobs": {
            "future": job(publish_at=future.isoformat()),
            "quarantined": job(publication_check={
                "state": "manual_review",
                "reason": "mismatched publishAt",
            }),
        }}
        self.assertFalse(has_due_jobs(ledger, NOW))

    def test_due_preflight_finds_overdue_scheduled_video(self):
        self.assertTrue(has_due_jobs({"jobs": {"job123": job()}}, NOW))

    def test_video_not_returned_by_youtube_is_manual_review_not_api_error(self):
        youtube = FakeYouTube(None)
        ledger = {"jobs": {"job123": job()}}
        result = run_verification(ledger, {"astrotobby": youtube}, NOW, apply_publication=True)

        self.assertEqual(youtube._videos.update_calls, [])
        self.assertEqual(ledger["jobs"]["job123"]["publication_check"]["state"], "manual_review")
        self.assertIn("no accessible item", ledger["jobs"]["job123"]["publication_check"]["reason"])
        self.assertEqual(result["counts"]["manual_review"], 1)
        self.assertEqual(result["counts"]["errors"], 0)

    def test_duplicate_video_id_is_quarantined_before_youtube_read(self):
        duplicate = job(job_id="other", status="published")
        ledger = {"jobs": {"job123": job(), "other": duplicate}}
        result = run_verification(ledger, {}, NOW, apply_publication=True)

        self.assertEqual(ledger["jobs"]["job123"]["status"], "scheduled")
        self.assertEqual(ledger["jobs"]["job123"]["publication_check"]["state"], "manual_review")
        self.assertIn("also assigned", ledger["jobs"]["job123"]["publication_check"]["reason"])
        self.assertEqual(result["counts"]["manual_review"], 1)

    def test_duplicate_channel_title_release_slot_is_quarantined(self):
        duplicate = job(job_id="other", video_id="different-video", status="published")
        ledger = {"jobs": {"job123": job(), "other": duplicate}}
        result = run_verification(ledger, {}, NOW, apply_publication=True)

        self.assertEqual(ledger["jobs"]["job123"]["publication_check"]["state"], "manual_review")
        self.assertIn("release slot", ledger["jobs"]["job123"]["publication_check"]["reason"])
        self.assertEqual(result["counts"]["manual_review"], 1)

    def test_promote_only_after_all_checks_and_verify_public_result(self):
        youtube = FakeYouTube(video())
        ledger = {"jobs": {"job123": job()}}
        result = run_verification(ledger, {"astrotobby": youtube}, NOW, apply_publication=True)

        saved = ledger["jobs"]["job123"]
        self.assertEqual(youtube._videos.update_calls[0]["body"]["status"]["privacyStatus"], "public")
        self.assertEqual(saved["status"], "published")
        self.assertEqual(saved["publication_check"]["state"], "public_verified")
        self.assertEqual(result["counts"]["promoted_public"], 1)

    def test_read_only_mode_does_not_make_any_youtube_changes(self):
        youtube = FakeYouTube(video())
        ledger = {"jobs": {"job123": job()}}
        result = run_verification(ledger, {"astrotobby": youtube}, NOW, apply_publication=False)

        self.assertEqual(youtube._videos.update_calls, [])
        self.assertEqual(ledger["jobs"]["job123"]["status"], "scheduled")
        self.assertEqual(ledger["jobs"]["job123"]["publication_check"]["state"], "would_promote")
        self.assertEqual(result["counts"]["would_promote"], 1)

    def test_public_video_is_marked_published_without_update(self):
        youtube = FakeYouTube(video(status={**video()["status"], "privacyStatus": "public"}))
        ledger = {"jobs": {"job123": job()}}
        result = run_verification(ledger, {"astrotobby": youtube}, NOW, apply_publication=True)

        self.assertEqual(youtube._videos.update_calls, [])
        self.assertEqual(ledger["jobs"]["job123"]["status"], "published")
        self.assertEqual(result["counts"]["already_public"], 1)

    def test_wrong_channel_stays_scheduled_and_unchanged(self):
        youtube = FakeYouTube(video(snippet={"channelId": "UC_WRONG"}))
        ledger = {"jobs": {"job123": job()}}
        result = run_verification(ledger, {"astrotobby": youtube}, NOW, apply_publication=True)

        self.assertEqual(youtube._videos.update_calls, [])
        self.assertEqual(ledger["jobs"]["job123"]["status"], "scheduled")
        self.assertEqual(ledger["jobs"]["job123"]["publication_check"]["state"], "manual_review")
        self.assertEqual(result["counts"]["manual_review"], 1)

    def test_future_release_is_not_touched(self):
        future = NOW + timedelta(hours=1)
        future_job = job(publish_at=(future + timedelta(hours=1)).isoformat())
        youtube = FakeYouTube(video())
        ledger = {"jobs": {"job123": future_job}}
        result = run_verification(ledger, {"astrotobby": youtube}, NOW, apply_publication=True)

        self.assertEqual(youtube._videos.update_calls, [])
        self.assertNotIn("publication_check", ledger["jobs"]["job123"])
        self.assertEqual(result["counts"]["checked"], 0)

    def test_stale_video_already_public_is_verified_without_promotion(self):
        old = NOW - timedelta(days=2)
        old_job = job(publish_at=old.isoformat())
        youtube = FakeYouTube(video(status={**video()["status"], "privacyStatus": "public"}))
        ledger = {"jobs": {"job123": old_job}}
        result = run_verification(ledger, {"astrotobby": youtube}, NOW, apply_publication=True)

        self.assertEqual(youtube._videos.update_calls, [])
        self.assertEqual(ledger["jobs"]["job123"]["status"], "published")
        self.assertEqual(ledger["jobs"]["job123"]["publication_check"]["state"], "public_verified")
        self.assertEqual(result["counts"]["stale_public_verified"], 1)

    def test_preflight_runs_one_read_only_audit_for_stale_manual_review(self):
        old = NOW - timedelta(days=2)
        ledger = {"jobs": {"job123": job(
            publish_at=old.isoformat(),
            publication_check={"state": "stale_manual_review", "reason": "older release"},
        )}}
        self.assertTrue(has_due_jobs(ledger, NOW))
        ledger["jobs"]["job123"]["publication_check"]["state"] = "stale_private_review"
        self.assertFalse(has_due_jobs(ledger, NOW))


    def test_stale_overdue_video_is_left_private(self):
        old = NOW - timedelta(days=2)
        old_job = job(publish_at=old.isoformat())
        youtube = FakeYouTube(video())
        ledger = {"jobs": {"job123": old_job}}
        result = run_verification(ledger, {"astrotobby": youtube}, NOW, apply_publication=True)

        self.assertEqual(youtube._videos.update_calls, [])
        self.assertEqual(ledger["jobs"]["job123"]["status"], "scheduled")
        self.assertEqual(ledger["jobs"]["job123"]["publication_check"]["state"], "stale_private_review")
        self.assertEqual(result["counts"]["stale"], 1)
        self.assertEqual(result["counts"]["stale_private_review"], 1)

    def test_youtube_client_uses_shared_credential_loader(self):
        source = __import__("inspect").getsource(_youtube_client)
        self.assertIn("select_working_credentials", source)
        self.assertNotIn("publish._yt_creds", source)


class VerificationWorkflowTriggerTests(unittest.TestCase):
    def test_publication_verifier_runs_after_longform_completion_and_operator_trigger(self):
        workflow = (
            Path(__file__).resolve().parents[1]
            / "workflows"
            / "verify-youtube-publications.yml"
        ).read_text(encoding="utf-8")
        self.assertIn('workflows: ["Daily long-form YouTube"]', workflow)
        self.assertIn("types: [completed]", workflow)
        self.assertIn(".github/triggers/verify-youtube-publications-now.json", workflow)
        self.assertIn('cron: "*/15 * * * *"', workflow)
        self.assertNotIn("longform-global-visual-history", workflow)
        self.assertIn("group: youtube-publication-verification", workflow)
        self.assertIn("queue: max", workflow)
        self.assertIn("defer_youtube_verification_if_longform_busy.py", workflow)


if __name__ == "__main__":
    unittest.main()
