from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from unittest.mock import patch
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from reconcile_longform_schedule import (  # noqa: E402
    EAT,
    job_id,
    live_publishing_enabled,
    read_ledger,
    SLOTS,
    select_next_slot,
    select_recovery_slot,
)


WORKFLOW_FILE = Path(__file__).resolve().parents[1] / "workflows" / "longform-youtube.yml"
RECOVERY_WORKFLOW_FILE = Path(__file__).resolve().parents[1] / "workflows" / "longform-scheduler-recovery.yml"


class LongformScheduleRecoveryTests(unittest.TestCase):
    def test_recovery_heartbeat_runs_every_fifteen_minutes(self):
        workflow = RECOVERY_WORKFLOW_FILE.read_text(encoding="utf-8")
        crons = re.findall(r'^\s+- cron:\s+"([^"]+)"', workflow, re.MULTILINE)
        self.assertEqual(crons, ["7,22,37,52 * * * *"])
        self.assertIn("schedule_recovery_heartbeat.py", workflow)
        self.assertIn("heartbeat:", workflow)

    def test_one_shot_recovery_trigger_is_path_scoped(self):
        workflow = RECOVERY_WORKFLOW_FILE.read_text(encoding="utf-8")
        self.assertIn('".github/triggers/longform-recovery-now.json"', workflow)
        self.assertIn("  push:", workflow)

    def test_schedule_matches_five_production_slots(self):
        self.assertEqual(
            list(SLOTS),
            [
                ("astrotobby", "10:00"),
                ("digital_nomad", "12:00"),
                ("astrotobby", "15:00"),
                ("digital_nomad", "18:00"),
                ("astrotobby", "20:00"),
            ],
        )

    def test_publishing_workflow_is_dispatch_only_so_queued_slots_are_not_cancelled(self):
        workflow = WORKFLOW_FILE.read_text(encoding="utf-8")
        crons = re.findall(r'^\s+- cron:\s+"([^"]+)"', workflow, re.MULTILINE)
        self.assertEqual(crons, [])
        self.assertNotIn("\n  schedule:", workflow)
        self.assertIn('options: ["10:00", "12:00", "15:00", "18:00", "20:00"]', workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("queue: max", workflow)
        self.assertNotIn("cancel-in-progress: ${{ inputs.cancel_stale_run == true }}", workflow)
        recovery = RECOVERY_WORKFLOW_FILE.read_text(encoding="utf-8")
        self.assertIn("workflow_run:", recovery)
        self.assertIn("Daily long-form YouTube", recovery)

    def test_live_master_switch_does_not_depend_on_legacy_visual_gate(self):
        self.assertTrue(live_publishing_enabled({"LONGFORM_LIVE_ENABLED": "true"}))

    def test_live_master_switch_requires_literal_true(self):
        for value in ("", "false", "1", "yes", "enabled"):
            with self.subTest(value=value):
                self.assertFalse(live_publishing_enabled({"LONGFORM_LIVE_ENABLED": value}))

    def setUp(self):
        self.target = date(2026, 11, 23)
        self.now = datetime(2026, 11, 22, 16, 0, tzinfo=EAT)

    def key(self, channel, slot):
        return job_id(self.target, channel, slot)

    def test_failed_slot_with_more_than_one_hour_lead_remains_dispatchable(self):
        target = date(2026, 11, 23)
        now = datetime(2026, 11, 23, 11, 0, tzinfo=EAT)
        jobs = {
            job_id(target, "astrotobby", "10:00"): {"status": "scheduled"},
            job_id(target, "digital_nomad", "12:00"): {"status": "scheduled"},
            job_id(target, "digital_nomad", "18:00"): {"status": "scheduled"},
            job_id(target, "astrotobby", "20:00"): {"status": "scheduled"},
        }
        for channel, slot in SLOTS:
            if slot == "15:00":
                jobs[job_id(target, channel, slot)] = {
                    "status": "failed",
                    "attempt_count": 3,
                    "failure": {
                        "message": "pre-upload footage search failed",
                        "failed_at": (now - timedelta(hours=1)).isoformat(),
                        "retry_after": (now - timedelta(minutes=30)).isoformat(),
                    },
                }
        tomorrow = target + timedelta(days=1)
        for channel, slot in SLOTS:
            jobs[job_id(tomorrow, channel, slot)] = {"status": "scheduled"}
        result = select_next_slot({"jobs": jobs}, target, now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "15:00"))

    def test_shared_quota_still_dispatches_existing_morning_slots(self):
        result = select_next_slot({"jobs": {}}, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "10:00"))

    def test_quota_deferred_slot_waits_until_pacific_reset(self):
        key = self.key("astrotobby", "10:00")
        ledger = {
            "jobs": {
                key: {
                    "status": "quota_deferred",
                    "quota_deferred": True,
                    "quota_defer_until": (self.now + timedelta(hours=2)).isoformat(),
                    "attempt_count": 1,
                }
            }
        }
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("digital_nomad", "12:00"))
        self.assertEqual(result["blocked_slots"][0]["job_id"], key)
        self.assertIn("skipped for quota", result["blocked_slots"][0]["reason"])

    def test_quota_deferred_slot_retries_after_reset_without_upload_evidence(self):
        now = datetime(2026, 12, 30, 20, 0, tzinfo=EAT)
        target = date(2026, 12, 30)
        key = job_id(target, "astrotobby", "10:00")
        ledger = {
            "jobs": {
                key: {
                    "status": "quota_deferred",
                    "quota_deferred": True,
                    "quota_defer_until": (now - timedelta(minutes=5)).isoformat(),
                    "attempt_count": 1,
                }
            }
        }
        result = select_next_slot(ledger, target, now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "10:00"))
        self.assertTrue(result["publish_now"])
        self.assertTrue(result["allow_past_slot"])

    def test_empty_ledger_dispatches_first_slot(self):
        result = select_next_slot({"jobs": {}}, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "10:00"))

    def test_skips_slots_already_scheduled_or_published(self):
        ledger = {
            "jobs": {
                self.key("astrotobby", "10:00"): {"status": "scheduled"},
                self.key("digital_nomad", "12:00"): {"status": "published"},
            }
        }
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "15:00"))

    def test_private_quality_check_upload_reserves_its_slot(self):
        ledger = {
            "jobs": {
                self.key("astrotobby", "10:00"): {
                    "status": "quality_check_private",
                    "video_id": "private-qa-video",
                    "upload_started_at": "2026-11-22T16:05:00+00:00",
                },
            }
        }
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("digital_nomad", "12:00"))

    def test_all_five_completed_returns_complete(self):
        ledger = {
            "jobs": {
                self.key(channel, slot): {"status": "scheduled"}
                for channel, slot in SLOTS
            }
        }
        self.assertEqual(select_next_slot(ledger, self.target, self.now)["action"], "complete")

    def test_recent_render_state_waits_instead_of_dispatching_duplicate(self):
        ledger = {
            "jobs": {
                self.key("astrotobby", "10:00"): {
                    "status": "rendering",
                    "updated_at": (self.now - timedelta(minutes=20)).isoformat(),
                }
            }
        }
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "wait")
        self.assertEqual(result["job_id"], self.key("astrotobby", "10:00"))

    def test_stale_render_state_can_be_retried(self):
        ledger = {
            "jobs": {
                self.key("astrotobby", "10:00"): {
                    "status": "rendering",
                    "updated_at": (self.now - timedelta(hours=4)).isoformat(),
                }
            }
        }
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "10:00"))

    def test_ambiguous_upload_is_quarantined_while_later_slot_can_run(self):
        ledger = {
            "jobs": {
                self.key("astrotobby", "10:00"): {
                    "status": "uploading",
                    "updated_at": (self.now - timedelta(hours=4)).isoformat(),
                }
            }
        }
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("digital_nomad", "12:00"))
        self.assertEqual(len(result["blocked_slots"]), 1)
        self.assertEqual(result["blocked_slots"][0]["job_id"], self.key("astrotobby", "10:00"))
        self.assertIn("ambiguous", result["blocked_slots"][0]["reason"])

    def test_all_ambiguous_uploads_are_blocked_without_dispatch(self):
        ledger = {
            "jobs": {
                self.key(channel, slot): {
                    "status": "uploading",
                    "updated_at": (self.now - timedelta(hours=4)).isoformat(),
                }
                for channel, slot in SLOTS
            }
        }
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "blocked")
        self.assertEqual(len(result["blocked_slots"]), len(SLOTS))
        self.assertIn("ambiguous uploads", result["reason"])

    def test_failed_job_with_upload_started_at_is_quarantined(self):
        key = self.key("astrotobby", "10:00")
        ledger = {
            "jobs": {
                key: {
                    "status": "failed",
                    "upload_started_at": self.now.isoformat(),
                }
            }
        }
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("digital_nomad", "12:00"))
        self.assertEqual(result["blocked_slots"][0]["job_id"], key)
        self.assertIn("upload evidence", result["blocked_slots"][0]["reason"])

    def test_failed_job_with_video_id_is_quarantined(self):
        key = self.key("astrotobby", "10:00")
        ledger = {"jobs": {key: {"status": "failed", "video_id": "existing-video-id"}}}
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual(result["blocked_slots"][0]["job_id"], key)
        self.assertNotEqual((result["channel"], result["slot"]), ("astrotobby", "10:00"))

    def test_failed_job_without_upload_evidence_can_retry_after_backoff(self):
        key = self.key("astrotobby", "10:00")
        ledger = {
            "jobs": {
                key: {
                    "status": "failed",
                    "attempt_count": 1,
                    "failure": {
                        "message": "render failed before upload",
                        "failed_at": (self.now - timedelta(minutes=45)).isoformat(),
                        "retry_after": (self.now - timedelta(minutes=15)).isoformat(),
                    },
                }
            }
        }
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "10:00"))

    def test_failed_job_waits_until_retry_backoff_expires(self):
        key = self.key("astrotobby", "10:00")
        completed = {
            self.key(channel, slot): {"status": "scheduled"}
            for channel, slot in SLOTS
            if (channel, slot) != ("astrotobby", "10:00")
        }
        completed[key] = {
            "status": "failed",
            "attempt_count": 1,
            "failure": {
                "message": "Gemini generation failed before render",
                "failed_at": (self.now - timedelta(minutes=10)).isoformat(),
                "retry_after": (self.now + timedelta(minutes=20)).isoformat(),
            },
        }
        result = select_next_slot({"jobs": completed}, self.target, self.now)
        self.assertEqual(result["action"], "blocked")
        self.assertEqual(result["blocked_slots"][0]["job_id"], key)
        self.assertIn("retry backoff", result["blocked_slots"][0]["reason"])

    def test_failed_job_after_three_attempts_can_retry_once_after_pipeline_fixes(self):
        key = self.key("astrotobby", "10:00")
        completed = {
            self.key(channel, slot): {"status": "scheduled"}
            for channel, slot in SLOTS
            if (channel, slot) != ("astrotobby", "10:00")
        }
        completed[key] = {
            "status": "failed",
            "attempt_count": 3,
            "failure": {
                "message": "A previously fixed render dependency failed",
                "failed_at": (self.now - timedelta(hours=1)).isoformat(),
                "retry_after": None,
            },
        }
        result = select_next_slot({"jobs": completed}, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual(result["blocked_slots"], [])

    def test_exhausted_retry_block_reason_is_not_reported_as_ambiguous_upload(self):
        key = self.key("astrotobby", "10:00")
        completed = {
            self.key(channel, slot): {"status": "scheduled"}
            for channel, slot in SLOTS
            if (channel, slot) != ("astrotobby", "10:00")
        }
        completed[key] = {
            "status": "failed",
            "attempt_count": 4,
            "failure": {
                "message": "All bounded retries exhausted",
                "failed_at": (self.now - timedelta(hours=1)).isoformat(),
                "retry_after": None,
            },
        }
        result = select_next_slot({"jobs": completed}, self.target, self.now)
        self.assertEqual(result["action"], "blocked")
        self.assertIn("exhausted automatic retries", result["reason"])
        self.assertNotIn("ambiguous uploads", result["reason"])

    def test_pre_fix_footage_exhaustion_gets_one_extra_recovery_attempt(self):
        now = datetime(2026, 12, 29, 23, 55, tzinfo=EAT)
        target = date(2026, 12, 30)
        key = job_id(target, "astrotobby", "10:00")
        ledger = {
            "jobs": {
                key: {
                    "status": "failed",
                    "attempt_count": 4,
                    "failure": {
                        "stage": "rendering",
                        "message": (
                            "Scene 82 has no sufficiently active unique real-world footage "
                            "from Coverr, Pexels, Pixabay, or Wikimedia Commons Video."
                        ),
                        "failed_at": "2026-12-29T19:56:41.194544+00:00",
                        "retry_after": None,
                    },
                }
            }
        }
        result = select_next_slot(ledger, target, now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "10:00"))

    def test_pre_fix_short_script_failure_gets_one_extra_recovery_attempt(self):
        now = datetime(2026, 12, 29, 23, 55, tzinfo=EAT)
        target = date(2026, 12, 30)
        key = job_id(target, "digital_nomad", "12:00")
        ledger = {
            "jobs": {
                job_id(target, "astrotobby", "10:00"): {"status": "scheduled"},
                key: {
                    "status": "failed",
                    "attempt_count": 4,
                    "failure": {
                        "stage": "researching",
                        "message": (
                            "Engagement revision produced 1400 words; curated source-grounded "
                            "repair chain produced 1484 words; expected 1,500-2,200"
                        ),
                        "failed_at": "2026-12-29T20:21:36.196676+00:00",
                        "retry_after": "2026-12-29T20:51:36.196676+00:00",
                    },
                },
            }
        }
        result = select_next_slot(ledger, target, now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("digital_nomad", "12:00"))

    def test_pre_fix_footage_failure_with_upload_evidence_stays_quarantined(self):
        now = datetime(2026, 12, 29, 23, 55, tzinfo=EAT)
        target = date(2026, 12, 30)
        key = job_id(target, "astrotobby", "10:00")
        ledger = {
            "jobs": {
                key: {
                    "status": "failed",
                    "attempt_count": 4,
                    "video_id": "already-uploaded",
                    "failure": {
                        "message": (
                            "Scene 82 has no sufficiently active unique real-world footage "
                            "from Coverr, Pexels, Pixabay, or Wikimedia Commons Video."
                        ),
                        "failed_at": "2026-12-29T19:56:41.194544+00:00",
                    },
                }
            }
        }
        result = select_next_slot(ledger, target, now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("digital_nomad", "12:00"))
        self.assertEqual(result["blocked_slots"][0]["job_id"], key)
        self.assertIn("upload evidence", result["blocked_slots"][0]["reason"])

    def test_post_fix_exhausted_footage_failure_still_requires_manual_review(self):
        now = datetime(2026, 12, 30, 1, 0, tzinfo=EAT)
        target = date(2026, 12, 30)
        key = job_id(target, "astrotobby", "10:00")
        completed = {
            job_id(target, channel, slot): {"status": "scheduled"}
            for channel, slot in SLOTS
            if (channel, slot) != ("astrotobby", "10:00")
        }
        completed[key] = {
            "status": "failed",
            "attempt_count": 5,
            "failure": {
                "message": (
                    "Scene 82 has no sufficiently active unique real-world footage "
                    "from Coverr, Pexels, Pixabay, or Wikimedia Commons Video."
                ),
                "failed_at": "2026-12-29T21:10:00+00:00",
                "retry_after": None,
            },
        }
        result = select_next_slot({"jobs": completed}, target, now)
        self.assertEqual(result["action"], "blocked")
        self.assertIn("retries exhausted", result["blocked_slots"][0]["reason"])

    def test_dec31_description_credit_failure_can_retry_after_credit_repair(self):
        now = datetime(2026, 12, 31, 18, 40, tzinfo=EAT)
        target = date(2026, 12, 31)
        key = job_id(target, "astrotobby", "15:00")
        ledger = {
            "jobs": {
                job_id(target, "astrotobby", "10:00"): {"status": "published", "video_id": "already-published"},
                job_id(target, "digital_nomad", "12:00"): {"status": "published", "video_id": "already-public"},
                key: {
                    "status": "failed",
                    "attempt_count": 3,
                    "failure": {
                        "stage": "rendering",
                        "message": "Required footage credits make the YouTube description 6057 characters; the 5,000-character YouTube limit would be exceeded.",
                        "failed_at": "2026-12-31T14:35:05+00:00",
                    },
                },
                job_id(target, "digital_nomad", "18:00"): {"status": "scheduled", "video_id": "scheduled-video"},
                job_id(target, "astrotobby", "20:00"): {"status": "scheduled", "video_id": "next-slot"},
            }
        }
        result = select_next_slot(ledger, target, now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "15:00"))
        self.assertTrue(result["allow_past_slot"])
        self.assertTrue(result["publish_now"])

    def test_held_dijitol_noon_slot_gets_one_retry_after_renderer_fix_epoch(self):
        now = datetime(2026, 12, 30, 20, 0, tzinfo=EAT)
        target = date(2026, 12, 30)
        key = job_id(target, "digital_nomad", "12:00")
        ledger = {
            "jobs": {
                job_id(target, "astrotobby", "10:00"): {"status": "published", "video_id": "already-public"},
                key: {
                    "status": "failed",
                    "attempt_count": 4,
                    "failure": {
                        "stage": "rendering",
                        "message": "list index out of range",
                        "failed_at": "2026-12-30T06:39:42.416262+00:00",
                    },
                },
                job_id(target, "astrotobby", "15:00"): {"status": "scheduled"},
                job_id(target, "digital_nomad", "18:00"): {"status": "scheduled"},
                job_id(target, "astrotobby", "20:00"): {"status": "scheduled"},
            }
        }
        result = select_next_slot(ledger, target, now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("digital_nomad", "12:00"))
        self.assertTrue(result["publish_now"])
        self.assertTrue(result["allow_past_slot"])

    def test_held_slot_with_upload_evidence_is_not_retried_after_fix_epoch(self):
        now = datetime(2026, 12, 30, 20, 0, tzinfo=EAT)
        target = date(2026, 12, 30)
        key = job_id(target, "digital_nomad", "12:00")
        ledger = {
            "jobs": {
                job_id(target, "astrotobby", "10:00"): {"status": "published"},
                key: {
                    "status": "failed",
                    "attempt_count": 4,
                    "video_id": "already-uploaded",
                    "failure": {
                        "message": "list index out of range",
                        "failed_at": "2026-12-30T06:39:42.416262+00:00",
                    },
                },
            }
        }
        result = select_next_slot(ledger, target, now)
        self.assertNotEqual((result.get("channel"), result.get("slot")), ("digital_nomad", "12:00"))
        self.assertEqual(result["blocked_slots"][0]["job_id"], key)

    def test_exhausted_gemini_visual_verifier_failure_gets_one_retry_after_verifier_fix(self):
        target = date(2027, 1, 2)
        now = datetime(2027, 1, 2, 12, 1, tzinfo=EAT)
        key = job_id(target, "digital_nomad", "12:00")
        completed = {
            job_id(target, channel, slot): {"status": "scheduled"}
            for channel, slot in SLOTS
            if (channel, slot) != ("digital_nomad", "12:00")
        }
        completed[key] = {
            "status": "failed",
            "attempt_count": 4,
            "failure": {
                "stage": "rendering",
                "message": "Gemini visual verifier returned an invalid result object.",
                "failed_at": "2027-01-01T15:38:45.563823+00:00",
            },
        }
        result = select_next_slot({"jobs": completed}, target, now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("digital_nomad", "12:00"))
        self.assertTrue(result["publish_now"])
        self.assertTrue(result["allow_past_slot"])

    def test_exhausted_non_visual_failure_is_not_retried_by_visual_verifier_fix(self):
        target = date(2027, 1, 2)
        now = datetime(2027, 1, 2, 11, 0, tzinfo=EAT)
        key = job_id(target, "astrotobby", "10:00")
        completed = {
            job_id(target, channel, slot): {"status": "scheduled"}
            for channel, slot in SLOTS
            if (channel, slot) != ("astrotobby", "10:00")
        }
        completed[key] = {
            "status": "failed",
            "attempt_count": 4,
            "failure": {
                "stage": "researching",
                "message": "All configured long-form script-generation providers were exhausted.",
                "failed_at": "2027-01-01T16:07:08.456267+00:00",
            },
        }
        result = select_next_slot({"jobs": completed}, target, now)
        self.assertEqual(result["action"], "blocked")
        self.assertIn("retries exhausted", result["blocked_slots"][0]["reason"])

    def test_visual_verifier_failure_after_fix_epoch_is_not_given_an_extra_retry(self):
        target = date(2027, 1, 2)
        now = datetime(2027, 1, 2, 11, 0, tzinfo=EAT)
        key = job_id(target, "digital_nomad", "12:00")
        completed = {
            job_id(target, channel, slot): {"status": "scheduled"}
            for channel, slot in SLOTS
            if (channel, slot) != ("digital_nomad", "12:00")
        }
        completed[key] = {
            "status": "failed",
            "attempt_count": 4,
            "failure": {
                "stage": "rendering",
                "message": "Gemini visual verifier returned an invalid result object.",
                "failed_at": "2027-01-01T17:00:01+00:00",
            },
        }
        result = select_next_slot({"jobs": completed}, target, now)
        self.assertEqual(result["action"], "blocked")
        self.assertIn("retries exhausted", result["blocked_slots"][0]["reason"])

    def test_failed_job_after_four_attempts_requires_manual_review(self):
        key = self.key("astrotobby", "10:00")
        completed = {
            self.key(channel, slot): {"status": "scheduled"}
            for channel, slot in SLOTS
            if (channel, slot) != ("astrotobby", "10:00")
        }
        completed[key] = {
            "status": "failed",
            "attempt_count": 4,
            "failure": {
                "message": "All bounded retries exhausted",
                "failed_at": (self.now - timedelta(hours=1)).isoformat(),
                "retry_after": None,
            },
        }
        result = select_next_slot({"jobs": completed}, self.target, self.now)
        self.assertEqual(result["action"], "blocked")
        self.assertEqual(result["blocked_slots"][0]["job_id"], key)
        self.assertIn("retries exhausted", result["blocked_slots"][0]["reason"])

    def test_researching_state_waits_instead_of_dispatching_another_run(self):
        key = self.key("digital_nomad", "12:00")
        ledger = {"jobs": {
            self.key("astrotobby", "10:00"): {"status": "scheduled"},
            key: {
                "status": "researching",
                "attempt_count": 1,
                "updated_at": (self.now - timedelta(minutes=5)).isoformat(),
            }
        }}
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "wait")
        self.assertEqual(result["job_id"], key)

    def test_dry_run_record_is_not_mistaken_for_a_live_schedule(self):
        ledger = {
            "jobs": {
                self.key("astrotobby", "10:00"): {
                    "status": "dry_run_complete",
                    "updated_at": self.now.isoformat(),
                }
            }
        }
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")

    def test_recovery_dispatches_failed_current_day_slot_before_tomorrow(self):
        now = datetime(2026, 11, 23, 3, 30, tzinfo=EAT)
        key = job_id(now.date(), "astrotobby", "10:00")
        ledger = {
            "jobs": {
                key: {
                    "status": "failed",
                    "attempt_count": 1,
                    "failure": {
                        "message": "render failed before upload",
                        "failed_at": (now - timedelta(minutes=45)).isoformat(),
                        "retry_after": (now - timedelta(minutes=15)).isoformat(),
                    },
                }
            }
        }

        result = select_recovery_slot(ledger, now)

        self.assertEqual(result["action"], "dispatch")
        self.assertEqual(result["target_date"], now.date().isoformat())
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "10:00"))

    def test_recovery_skips_current_day_slots_without_two_hour_render_window(self):
        now = datetime(2026, 11, 23, 19, 10, tzinfo=EAT)

        result = select_recovery_slot({"jobs": {}}, now)

        self.assertEqual(result["action"], "dispatch")
        self.assertEqual(result["target_date"], (now.date() + timedelta(days=1)).isoformat())
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "10:00"))

    def test_ambiguous_current_day_upload_does_not_block_tomorrow(self):
        now = datetime(2026, 11, 23, 19, 10, tzinfo=EAT)
        key = job_id(now.date(), "astrotobby", "10:00")
        ledger = {
            "jobs": {
                key: {
                    "status": "failed",
                    "video_id": "existing-video-id",
                }
            }
        }

        result = select_recovery_slot(ledger, now)

        self.assertEqual(result["action"], "dispatch")
        self.assertEqual(result["target_date"], (now.date() + timedelta(days=1)).isoformat())
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "10:00"))
        self.assertEqual(result["blocked_slots"][0]["job_id"], key)

    def test_missing_ledger_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing-ledger.json"
            with self.assertRaises(RuntimeError):
                read_ledger(path)

    def test_corrupt_ledger_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ledger.json"
            path.write_text("{not-json", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                read_ledger(path)

    def test_ledger_missing_jobs_field_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ledger.json"
            path.write_text(json.dumps({"schema": 1}), encoding="utf-8")
            with self.assertRaises(RuntimeError):
                read_ledger(path)


class CloneVoiceRepairTriggerTests(unittest.TestCase):
    def test_one_use_clone_repair_trigger_targets_only_the_known_edge_voice_job(self):
        from pathlib import Path
        import json

        root = Path(__file__).resolve().parents[2]
        trigger_path = root / ".github" / "triggers" / "repair-dec31-dijitol-cloned-voice.json"
        trigger = json.loads(trigger_path.read_text(encoding="utf-8"))
        self.assertEqual(
            {key: trigger.get(key) for key in ("channel", "slot", "target_date", "repair_job_ids")},
            {
                "channel": "digital_nomad",
                "slot": "18:00",
                "target_date": "2026-12-31",
                "repair_job_ids": "20261231_digital_nomad_1800",
            },
        )
        self.assertEqual(trigger.get("attempt"), 4)
        workflow = (root / ".github" / "workflows" / "longform-youtube.yml").read_text(encoding="utf-8")
        self.assertIn(".github/triggers/repair-dec31-dijitol-cloned-voice.json", workflow)
        self.assertIn('REPAIR_JOB_IDS="${repair_values[3]}"', workflow)


if __name__ == "__main__":
    unittest.main()
