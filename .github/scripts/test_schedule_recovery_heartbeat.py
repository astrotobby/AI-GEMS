from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
from schedule_recovery_heartbeat import (  # noqa: E402
    RECOVERY_WORKFLOW_FILE,
    chain_is_stale,
    dispatch_next_heartbeat,
    next_tick_decision,
    other_active_recovery_runs,
)


WORKFLOW_FILE = Path(__file__).resolve().parents[1] / "workflows" / "longform-scheduler-recovery.yml"
LONGFORM_WORKFLOW_FILE = Path(__file__).resolve().parents[1] / "workflows" / "longform-youtube.yml"
NOW = datetime(2026, 12, 30, 16, 0, tzinfo=timezone.utc)


def run(run_id, status, minutes_ago=0):
    stamped = (NOW - timedelta(minutes=minutes_ago)).isoformat()
    return {
        "id": run_id,
        "status": status,
        "created_at": stamped,
        "updated_at": stamped,
        "run_started_at": stamped,
    }


class RecoveryHeartbeatTests(unittest.TestCase):
    def test_workflow_self_chains_with_cron_backstop_and_optional_dispatch(self):
        workflow = WORKFLOW_FILE.read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("heartbeat:", workflow)
        self.assertIn('cron: "7,22,37,52 * * * *"', workflow)
        self.assertIn("schedule_recovery_heartbeat.py", workflow)
        self.assertIn("github.token", workflow)
        self.assertIn("longform-scheduler-heartbeat", workflow)
        self.assertNotIn("runs-on: windows", workflow.casefold())
        self.assertNotIn("gh workflow run", workflow)
        self.assertIn("permissions:", workflow)
        self.assertIn("actions: write", workflow)

    def test_heartbeat_sleep_does_not_block_immediate_reconcile(self):
        workflow = WORKFLOW_FILE.read_text(encoding="utf-8")
        self.assertNotIn("\nconcurrency:\n  group: longform-scheduler-reconciliation\n", workflow)
        self.assertIn("group: longform-scheduler-reconciliation", workflow)
        self.assertIn("cancel-in-progress: true", workflow)
        self.assertIn("needs: reconcile", workflow)

    def test_heartbeat_never_dispatches_the_longform_render_workflow(self):
        source = Path(__file__).with_name("schedule_recovery_heartbeat.py").read_text(encoding="utf-8")
        self.assertIn(RECOVERY_WORKFLOW_FILE, source)
        self.assertNotIn("longform-youtube.yml", source)
        self.assertNotIn("LONGFORM_WORKFLOW_ID", source)
        longform = LONGFORM_WORKFLOW_FILE.read_text(encoding="utf-8")
        self.assertIn("group: longform-global-visual-history", longform)

    def test_duplicate_chain_is_refused_when_another_run_is_queued(self):
        decision = next_tick_decision(
            [run(11, "in_progress"), run(12, "queued")],
            current_run_id=11,
        )
        self.assertFalse(decision["dispatch"])
        self.assertIn("duplicate heartbeat chain", decision["reason"])

    def test_duplicate_chain_is_refused_when_another_run_is_in_progress(self):
        decision = next_tick_decision(
            [run(21, "completed", minutes_ago=1), run(22, "in_progress")],
            current_run_id=21,
        )
        self.assertFalse(decision["dispatch"])

    def test_current_run_alone_may_schedule_the_next_tick(self):
        decision = next_tick_decision([run(31, "in_progress")], current_run_id=31)
        self.assertTrue(decision["dispatch"])
        self.assertEqual(other_active_recovery_runs([run(31, "in_progress")], 31), [])

    def test_dead_chain_is_stale_so_cron_backstop_can_restart_it(self):
        runs = [run(41, "completed", minutes_ago=40)]
        self.assertTrue(chain_is_stale(runs, NOW))
        decision = next_tick_decision(runs, current_run_id=None)
        self.assertTrue(decision["dispatch"])

    def test_recent_completed_tick_is_not_stale_while_a_successor_is_queued(self):
        runs = [run(51, "completed", minutes_ago=2), run(52, "queued")]
        self.assertFalse(chain_is_stale(runs, NOW))
        decision = next_tick_decision(runs, current_run_id=51)
        self.assertFalse(decision["dispatch"])

    def test_dispatch_targets_recovery_workflow_on_main_with_heartbeat_input(self):
        captured = {}

        def fake_request(method, path, token, payload=None):
            captured["method"] = method
            captured["path"] = path
            captured["payload"] = payload
            return None

        with patch("schedule_recovery_heartbeat.api_request", side_effect=fake_request):
            dispatch_next_heartbeat("token")

        self.assertEqual(captured["method"], "POST")
        self.assertIn("/actions/workflows/longform-scheduler-recovery.yml/dispatches", captured["path"])
        self.assertEqual(captured["payload"]["ref"], "main")
        self.assertEqual(captured["payload"]["inputs"], {"heartbeat": "true"})
        self.assertNotIn("longform-youtube", captured["path"])


if __name__ == "__main__":
    unittest.main()
