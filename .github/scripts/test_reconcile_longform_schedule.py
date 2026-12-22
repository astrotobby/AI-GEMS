from __future__ import annotations

import json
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
    kaggle_quota_block_reason,
    live_publishing_enabled,
    read_ledger,
    SLOTS,
    select_next_slot,
    select_recovery_slot,
)


class LongformScheduleRecoveryTests(unittest.TestCase):
    def test_schedule_matches_ten_production_slots(self):
        self.assertEqual(
            list(SLOTS),
            [
                ("astrotobby", "06:00"),
                ("digital_nomad", "07:40"),
                ("astrotobby", "09:20"),
                ("digital_nomad", "11:00"),
                ("astrotobby", "12:40"),
                ("digital_nomad", "14:20"),
                ("astrotobby", "16:00"),
                ("digital_nomad", "17:40"),
                ("astrotobby", "19:20"),
                ("digital_nomad", "21:00"),
            ],
        )

    def test_live_master_switch_does_not_depend_on_legacy_visual_gate(self):
        self.assertTrue(live_publishing_enabled({"LONGFORM_LIVE_ENABLED": "true"}))

    def test_live_master_switch_requires_literal_true(self):
        for value in ("", "false", "1", "yes", "enabled"):
            with self.subTest(value=value):
                self.assertFalse(live_publishing_enabled({"LONGFORM_LIVE_ENABLED": value}))

    def setUp(self):
        self.target = date(2026, 11, 23)
        self.now = datetime(2026, 11, 22, 16, 0, tzinfo=EAT)
        # Tests must not inherit the live, repository-persisted GPU cooldown.
        # Individual quarantine tests install their own explicit mock.
        self.quarantine_patcher = patch(
            "reconcile_longform_schedule.kaggle_gpu_quarantine_block_reason",
            return_value=None,
        )
        self.quarantine_patcher.start()
        self.addCleanup(self.quarantine_patcher.stop)

    def key(self, channel, slot):
        return job_id(self.target, channel, slot)

    def test_active_persisted_gpu_quarantine_blocks_hourly_recovery_dispatch(self):
        with patch(
            "reconcile_longform_schedule.kaggle_gpu_quarantine_block_reason",
            return_value="Kaggle free GPU cooldown is active",
        ):
            result = select_next_slot({"jobs": {}}, self.target, self.now)
        self.assertEqual(result["action"], "blocked")
        self.assertIn("Kaggle free GPU cooldown is active", result["reason"])

    def test_empty_ledger_dispatches_first_slot(self):
        result = select_next_slot({"jobs": {}}, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "06:00"))

    def test_skips_slots_already_scheduled_or_published(self):
        ledger = {
            "jobs": {
                self.key("astrotobby", "06:00"): {"status": "scheduled"},
                self.key("digital_nomad", "07:40"): {"status": "published"},
            }
        }
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "09:20"))

    def test_all_ten_completed_returns_complete(self):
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
                self.key("astrotobby", "06:00"): {
                    "status": "rendering",
                    "updated_at": (self.now - timedelta(minutes=20)).isoformat(),
                }
            }
        }
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "wait")
        self.assertEqual(result["job_id"], self.key("astrotobby", "06:00"))

    def test_stale_render_state_can_be_retried(self):
        ledger = {
            "jobs": {
                self.key("astrotobby", "06:00"): {
                    "status": "rendering",
                    "updated_at": (self.now - timedelta(hours=4)).isoformat(),
                }
            }
        }
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "06:00"))

    def test_ambiguous_upload_is_quarantined_while_later_slot_can_run(self):
        ledger = {
            "jobs": {
                self.key("astrotobby", "06:00"): {
                    "status": "uploading",
                    "updated_at": (self.now - timedelta(hours=4)).isoformat(),
                }
            }
        }
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("digital_nomad", "07:40"))
        self.assertEqual(len(result["blocked_slots"]), 1)
        self.assertEqual(result["blocked_slots"][0]["job_id"], self.key("astrotobby", "06:00"))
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
        key = self.key("astrotobby", "06:00")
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
        self.assertEqual((result["channel"], result["slot"]), ("digital_nomad", "07:40"))
        self.assertEqual(result["blocked_slots"][0]["job_id"], key)
        self.assertIn("upload evidence", result["blocked_slots"][0]["reason"])

    def test_failed_job_with_video_id_is_quarantined(self):
        key = self.key("astrotobby", "06:00")
        ledger = {"jobs": {key: {"status": "failed", "video_id": "existing-video-id"}}}
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual(result["blocked_slots"][0]["job_id"], key)
        self.assertNotEqual((result["channel"], result["slot"]), ("astrotobby", "06:00"))

    def test_failed_job_without_upload_evidence_can_be_retried(self):
        key = self.key("astrotobby", "06:00")
        ledger = {
            "jobs": {
                key: {
                    "status": "failed",
                    "failure": {"message": "MuseTalk kernel timed out before upload"},
                }
            }
        }
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "06:00"))

    def test_weekly_kaggle_quota_failure_blocks_new_dispatches(self):
        key = self.key("astrotobby", "06:00")
        failed_at = self.now - timedelta(minutes=5)
        ledger = {
            "jobs": {
                key: {
                    "status": "failed",
                    "updated_at": failed_at.isoformat(),
                    "failure": {
                        "failed_at": failed_at.isoformat(),
                        "message": "All configured Kaggle credential slots failed: slot 2: Maximum weekly GPU quota reached | slot 3: Maximum weekly GPU quota reached",
                    },
                }
            }
        }
        with patch.dict("os.environ", {"MUSE_TALK_GPU_QUOTA_RESET_AT": ""}):
            result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "blocked")
        self.assertIn("Kaggle weekly GPU quota exhaustion", result["reason"])
        self.assertEqual(result["blocked_slots"][0]["job_id"], key)

    def test_single_profile_quota_failure_allows_remaining_pool_to_fail_over(self):
        key = self.key("astrotobby", "06:00")
        failed_at = self.now - timedelta(minutes=5)
        ledger = {
            "jobs": {
                key: {
                    "status": "failed",
                    "updated_at": failed_at.isoformat(),
                    "failure": {
                        "failed_at": failed_at.isoformat(),
                        "message": (
                            "Kaggle MuseTalk attempt on credential slot 1 failed: "
                            "Maximum weekly GPU quota of 30.00 hours reached."
                        ),
                    },
                }
            }
        }
        with patch.dict("os.environ", {"MUSE_TALK_GPU_QUOTA_RESET_AT": ""}):
            result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "06:00"))

    def test_quota_block_clears_only_after_a_later_successful_render(self):
        quota_failed_at = self.now - timedelta(hours=2)
        prior_day = self.target - timedelta(days=1)
        failed_key = self.key("astrotobby", "06:00")
        successful_key = job_id(prior_day, "digital_nomad", "07:40")
        ledger = {
            "jobs": {
                failed_key: {
                    "status": "failed",
                    "failure": {
                        "failed_at": quota_failed_at.isoformat(),
                        "message": "All configured Kaggle credential slots failed: slot 2: Maximum weekly GPU quota reached",
                    },
                },
                successful_key: {
                    "status": "published",
                    "rendered_at": (quota_failed_at + timedelta(minutes=30)).isoformat(),
                },
            }
        }
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "06:00"))

    def test_quota_block_requires_newer_owner_confirmed_reset_timestamp(self):
        failed_at = self.now - timedelta(minutes=5)
        key = self.key("astrotobby", "06:00")
        ledger = {
            "jobs": {
                key: {
                    "status": "failed",
                    "updated_at": failed_at.isoformat(),
                    "failure": {
                        "failed_at": failed_at.isoformat(),
                        "message": "All configured Kaggle credential slots failed: slot 2: Maximum weekly GPU quota of 30.00 hours reached",
                    },
                }
            }
        }
        self.assertIsNotNone(kaggle_quota_block_reason(ledger, ""))
        self.assertIsNone(
            kaggle_quota_block_reason(
                ledger, (self.now + timedelta(minutes=1)).isoformat()
            )
        )

    def test_owner_reset_timestamp_older_than_failure_does_not_release_lock(self):
        failed_at = self.now - timedelta(minutes=5)
        key = self.key("astrotobby", "06:00")
        ledger = {
            "jobs": {
                key: {
                    "status": "failed",
                    "failure": {
                        "failed_at": failed_at.isoformat(),
                        "message": "All configured Kaggle credential slots failed: slot 2: Maximum weekly GPU quota reached",
                    },
                }
            }
        }
        stale_confirmation = (failed_at - timedelta(minutes=1)).isoformat()
        self.assertIsNotNone(kaggle_quota_block_reason(ledger, stale_confirmation))

    def test_owner_confirmed_reset_allows_scheduler_after_quota_block(self):
        failed_at = self.now - timedelta(minutes=5)
        key = self.key("astrotobby", "06:00")
        ledger = {
            "jobs": {
                key: {
                    "status": "failed",
                    "failure": {
                        "failed_at": failed_at.isoformat(),
                        "message": "Maximum weekly GPU quota reached",
                    },
                }
            }
        }
        confirmation = (self.now + timedelta(minutes=1)).isoformat()
        with patch.dict("os.environ", {"MUSE_TALK_GPU_QUOTA_RESET_AT": confirmation}):
            result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "06:00"))

    def test_dry_run_record_is_not_mistaken_for_a_live_schedule(self):
        ledger = {
            "jobs": {
                self.key("astrotobby", "06:00"): {
                    "status": "dry_run_complete",
                    "updated_at": self.now.isoformat(),
                }
            }
        }
        result = select_next_slot(ledger, self.target, self.now)
        self.assertEqual(result["action"], "dispatch")

    def test_recovery_dispatches_failed_current_day_slot_before_tomorrow(self):
        now = datetime(2026, 11, 23, 3, 30, tzinfo=EAT)
        key = job_id(now.date(), "astrotobby", "06:00")
        ledger = {
            "jobs": {
                key: {
                    "status": "failed",
                    "failure": {"message": "MuseTalk render failed before upload"},
                }
            }
        }

        result = select_recovery_slot(ledger, now)

        self.assertEqual(result["action"], "dispatch")
        self.assertEqual(result["target_date"], now.date().isoformat())
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "06:00"))

    def test_recovery_skips_current_day_slots_without_two_hour_render_window(self):
        now = datetime(2026, 11, 23, 19, 10, tzinfo=EAT)

        result = select_recovery_slot({"jobs": {}}, now)

        self.assertEqual(result["action"], "dispatch")
        self.assertEqual(result["target_date"], (now.date() + timedelta(days=1)).isoformat())
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "06:00"))

    def test_ambiguous_current_day_upload_does_not_block_tomorrow(self):
        now = datetime(2026, 11, 23, 19, 10, tzinfo=EAT)
        key = job_id(now.date(), "astrotobby", "06:00")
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
        self.assertEqual((result["channel"], result["slot"]), ("astrotobby", "06:00"))
        self.assertEqual(result["blocked_slots"][0]["job_id"], key)

    def test_gpu_quarantine_blocks_today_and_tomorrow_recovery(self):
        now = datetime(2026, 11, 23, 4, 0, tzinfo=EAT)
        with patch(
            "reconcile_longform_schedule.kaggle_gpu_quarantine_block_reason",
            return_value="Kaggle free GPU cooldown is active",
        ):
            result = select_recovery_slot({"jobs": {}}, now)

        self.assertEqual(result["action"], "blocked")
        self.assertIn("Kaggle free GPU cooldown is active", result["reason"])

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


if __name__ == "__main__":
    unittest.main()
