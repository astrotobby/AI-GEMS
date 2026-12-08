#!/usr/bin/env python3
"""Offline tests for persisted Kaggle GPU allocation cooldowns."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from kaggle_gpu_quarantine import (
    next_kaggle_weekly_reset,
    quarantine_block_reason,
    record_pool_failure,
)


class KaggleGpuQuarantineTests(unittest.TestCase):
    def test_friday_failure_quarantines_until_upcoming_saturday_midnight_utc(self):
        failed_at = datetime(2026, 12, 4, 11, 18, tzinfo=timezone.utc)
        self.assertEqual(
            next_kaggle_weekly_reset(failed_at),
            datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc),
        )

    def test_failure_after_saturday_reset_targets_the_following_week(self):
        failed_at = datetime(2026, 12, 5, 0, 1, tzinfo=timezone.utc)
        self.assertEqual(
            next_kaggle_weekly_reset(failed_at),
            datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc),
        )

    def test_pool_wide_device_failure_is_recorded_without_secrets_or_log_dump(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            log = root / "pipeline.log"
            state_path = root / "state" / "gpu-quarantine.json"
            log.write_text(
                "All configured Kaggle credential slots failed: "
                "RuntimeError: Kaggle accepted the GPU notebook metadata but did not "
                "mount an NVIDIA device. NVIDIA device nodes: []. "
                "PRIVATE_TOKEN_SHOULD_NOT_BE_STORED\n",
                encoding="utf-8",
            )
            failed_at = datetime(2026, 12, 4, 11, 18, tzinfo=timezone.utc)

            recorded = record_pool_failure(
                log,
                run_id=12345,
                state_path=state_path,
                now=failed_at,
            )

            self.assertTrue(recorded)
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "cooldown")
            self.assertEqual(state["run_id"], "12345")
            self.assertEqual(state["retry_after"], "2026-12-05T00:00:00Z")
            self.assertNotIn("PRIVATE_TOKEN", state_path.read_text(encoding="utf-8"))
            self.assertNotIn("log", state)

    def test_non_pool_failure_does_not_record_quarantine(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            log = root / "pipeline.log"
            state_path = root / "state.json"
            log.write_text("One Kaggle account hit a 429 quota limit.", encoding="utf-8")
            self.assertFalse(record_pool_failure(log, state_path=state_path))
            self.assertFalse(state_path.exists())

    def test_missing_log_does_not_overwrite_existing_quarantine(self):
        with tempfile.TemporaryDirectory() as folder:
            state_path = Path(folder) / "state.json"
            state_path.write_text(
                json.dumps({
                    "schema_version": 1,
                    "status": "cooldown",
                    "retry_after": "2026-12-05T00:00:00Z",
                }),
                encoding="utf-8",
            )
            self.assertFalse(
                record_pool_failure(Path(folder) / "missing.log", state_path=state_path)
            )
            self.assertEqual(
                json.loads(state_path.read_text(encoding="utf-8"))["status"],
                "cooldown",
            )

    def test_active_quarantine_blocks_a_dispatch(self):
        with tempfile.TemporaryDirectory() as folder:
            state_path = Path(folder) / "state.json"
            state_path.write_text(
                json.dumps({
                    "schema_version": 1,
                    "status": "cooldown",
                    "failed_at": "2026-12-04T11:18:00Z",
                    "retry_after": "2026-12-05T00:00:00Z",
                }),
                encoding="utf-8",
            )
            reason = quarantine_block_reason(
                state_path,
                now=datetime(2026, 12, 4, 23, 59, tzinfo=timezone.utc),
            )
            self.assertIsNotNone(reason)
            self.assertIn("2026-12-05T00:00:00Z", reason)

    def test_expired_quarantine_remains_blocked_without_owner_confirmation(self):
        with tempfile.TemporaryDirectory() as folder:
            state_path = Path(folder) / "state.json"
            state_path.write_text(
                json.dumps({
                    "schema_version": 1,
                    "status": "cooldown",
                    "failed_at": "2026-12-04T11:18:00Z",
                    "retry_after": "2026-12-05T00:00:00Z",
                }),
                encoding="utf-8",
            )
            reason = quarantine_block_reason(
                state_path,
                now=datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc),
                confirmed_reset_at="",
            )
            self.assertIsNotNone(reason)
            self.assertIn("calendar boundary does not confirm", reason)
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "cooldown")
            self.assertNotIn("cleared_at", state)

    def test_owner_confirmed_reset_after_failure_releases_quarantine(self):
        with tempfile.TemporaryDirectory() as folder:
            state_path = Path(folder) / "state.json"
            state_path.write_text(
                json.dumps({
                    "schema_version": 1,
                    "status": "cooldown",
                    "failed_at": "2026-12-04T11:18:00Z",
                    "retry_after": "2026-12-05T00:00:00Z",
                }),
                encoding="utf-8",
            )
            reason = quarantine_block_reason(
                state_path,
                now=datetime(2026, 12, 5, 0, 5, tzinfo=timezone.utc),
                confirmed_reset_at="2026-12-05T00:00:00Z",
            )
            self.assertIsNone(reason)
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "clear")
            self.assertEqual(state["cleared_at"], "2026-12-05T00:05:00Z")
            self.assertEqual(state["owner_confirmed_reset_at"], "2026-12-05T00:00:00Z")

    def test_stale_or_future_owner_confirmation_does_not_release_quarantine(self):
        with tempfile.TemporaryDirectory() as folder:
            state_path = Path(folder) / "state.json"
            state_path.write_text(
                json.dumps({
                    "schema_version": 1,
                    "status": "cooldown",
                    "failed_at": "2026-12-04T11:18:00Z",
                    "retry_after": "2026-12-05T00:00:00Z",
                }),
                encoding="utf-8",
            )
            now = datetime(2026, 12, 5, 0, 5, tzinfo=timezone.utc)
            for confirmation in ("2026-12-04T11:17:00Z", "2026-12-05T00:06:00Z", "not-a-date"):
                with self.subTest(confirmation=confirmation):
                    reason = quarantine_block_reason(
                        state_path,
                        now=now,
                        confirmed_reset_at=confirmation,
                    )
                    self.assertIsNotNone(reason)
                    self.assertIn("quarantine remains active", reason)
            self.assertEqual(json.loads(state_path.read_text(encoding="utf-8"))["status"], "cooldown")

    def test_missing_failure_timestamp_fails_closed_even_after_retry_boundary(self):
        with tempfile.TemporaryDirectory() as folder:
            state_path = Path(folder) / "state.json"
            state_path.write_text(
                json.dumps({
                    "schema_version": 1,
                    "status": "cooldown",
                    "retry_after": "2026-12-05T00:00:00Z",
                }),
                encoding="utf-8",
            )
            reason = quarantine_block_reason(
                state_path,
                now=datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc),
                confirmed_reset_at="2026-12-05T00:00:00Z",
            )
            self.assertIsNotNone(reason)
            self.assertIn("no valid failure timestamp", reason)

    def test_corrupt_state_fails_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            state_path = Path(folder) / "state.json"
            state_path.write_text("{not-json", encoding="utf-8")
            reason = quarantine_block_reason(state_path)
            self.assertIsNotNone(reason)
            self.assertIn("cannot be read safely", reason)


if __name__ == "__main__":
    unittest.main(verbosity=2)
