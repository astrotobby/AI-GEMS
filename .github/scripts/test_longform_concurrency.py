from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).parent))
from reconcile_longform_schedule import (  # noqa: E402
    concurrency_drop_detected,
    dispatch_inputs_from_run_name,
    parse_longform_run_name,
    recover_cancelled_never_started_runs,
)


ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
WRITER_WORKFLOWS = (
    "longform-youtube.yml",
    "repair-duplicate-longform-visuals.yml",
    "reconcile-existing-longform-upload.yml",
)
RUN_NAME = (
    "Long-form channel=astrotobby slot=10:00 date=2027-01-02 dry_run=true "
    "publish_now=false quality_check_only=false repair=none allow_past_slot=false "
    "qa_package=none"
)


def load_workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


class LongformConcurrencyWorkflowTests(unittest.TestCase):
    def test_writer_workflows_queue_instead_of_cancelling_pending_runs(self):
        for name in WRITER_WORKFLOWS:
            with self.subTest(workflow=name):
                data = load_workflow(name)
                concurrency = data["concurrency"]
                self.assertEqual(concurrency["group"], "longform-global-visual-history")
                self.assertIs(concurrency["cancel-in-progress"], False)
                self.assertEqual(concurrency["queue"], "max")
                self.assertNotEqual(concurrency.get("cancel-in-progress"), True)

    def test_verification_and_read_only_inspect_do_not_share_the_writer_lock(self):
        verify = load_workflow("verify-youtube-publications.yml")
        inspect = load_workflow("inspect-existing-longform-upload.yml")
        self.assertEqual(verify["concurrency"]["group"], "youtube-publication-verification")
        self.assertEqual(verify["concurrency"]["queue"], "max")
        self.assertNotEqual(verify["concurrency"]["group"], "longform-global-visual-history")
        self.assertEqual(inspect["concurrency"]["group"], "youtube-longform-inspect-existing")
        self.assertNotIn(
            "longform-global-visual-history",
            (WORKFLOWS / "verify-youtube-publications.yml").read_text(encoding="utf-8"),
        )

    def test_longform_run_name_encodes_dispatch_inputs_for_recovery(self):
        text = (WORKFLOWS / "longform-youtube.yml").read_text(encoding="utf-8")
        self.assertIn("run-name: Long-form channel=", text)
        self.assertIn("dry_run=", text)
        self.assertIn("qa_package=", text)
        self.assertIn("workflow_call:", text)
        callers = (
            "publish-two-quality-videos-now.yml",
            "trigger-live-astrotobby.yml",
        )
        for name in callers:
            with self.subTest(caller=name):
                self.assertIn(
                    "./.github/workflows/longform-youtube.yml",
                    (WORKFLOWS / name).read_text(encoding="utf-8"),
                )

    def test_longform_timeouts_remain_long_enough_for_cpu_f5_tts(self):
        data = load_workflow("longform-youtube.yml")
        job = data["jobs"]["render-and-publish"]
        steps = {step.get("name"): step for step in job["steps"]}
        self.assertGreaterEqual(job["timeout-minutes"], 360)
        self.assertGreaterEqual(int(job["env"]["F5_TTS_TIMEOUT"]), 14400)
        self.assertGreaterEqual(steps["Run end-to-end long-form pipeline"]["timeout-minutes"], 300)
        self.assertGreaterEqual(
            steps["Repair existing video using its saved topic and narration"]["timeout-minutes"],
            300,
        )
        self.assertGreaterEqual(
            steps["Set up required F5-TTS CPU master-voice runtime"]["timeout-minutes"],
            30,
        )
        self.assertEqual(job["env"]["F5_TTS_MODEL"], "F5TTS_v1_Base")
        self.assertEqual(job["env"]["F5_TTS_SPEED"], "1.12")
        self.assertEqual(job["env"]["F5_TTS_NFE_STEP"], "48")
        self.assertEqual(job["env"]["F5_TTS_CFG_STRENGTH"], "2.5")
        self.assertEqual(job["env"]["F5_TTS_REMOVE_SILENCE"], "true")

        repair = load_workflow("repair-duplicate-longform-visuals.yml")["jobs"]["repair"]
        repair_steps = {step.get("name"): step for step in repair["steps"]}
        self.assertGreaterEqual(repair["timeout-minutes"], 360)
        self.assertGreaterEqual(
            repair_steps["Render, publish and verify unique replacements"]["timeout-minutes"],
            300,
        )

    def test_recovery_dispatcher_requeues_cancelled_never_started_runs(self):
        source = (ROOT / ".github" / "scripts" / "reconcile_longform_schedule.py").read_text(
            encoding="utf-8"
        )
        workflow = (WORKFLOWS / "longform-scheduler-recovery.yml").read_text(encoding="utf-8")
        self.assertIn("recover_cancelled_never_started_runs", source)
        self.assertIn("reconcile_longform_schedule.py", workflow)
        self.assertNotIn("group: longform-global-visual-history", workflow)


class CancelledRunRecoveryTests(unittest.TestCase):
    def test_parse_run_name_and_dispatch_inputs(self):
        fields = parse_longform_run_name(RUN_NAME)
        self.assertIsNotNone(fields)
        inputs = dispatch_inputs_from_run_name(fields)
        self.assertEqual(
            inputs,
            {
                "channel": "astrotobby",
                "slot": "10:00",
                "dry_run": "true",
                "publish_now": "false",
                "quality_check_only": "false",
                "allow_past_slot": "false",
                "target_date": "2027-01-02",
            },
        )
        self.assertIsNone(parse_longform_run_name("Daily long-form YouTube"))

    def test_concurrency_drop_matches_verification_arrival(self):
        cancelled = {
            "id": 53188938189,
            "updated_at": "2027-01-01T21:53:24Z",
            "created_at": "2027-01-01T19:36:39Z",
        }
        group_runs = [
            {
                "id": 53205279300,
                "created_at": "2027-01-01T21:53:23Z",
                "run_started_at": "2027-01-01T21:53:23Z",
            }
        ]
        self.assertTrue(concurrency_drop_detected(cancelled, group_runs))
        later = {
            "id": 1,
            "created_at": "2027-01-01T21:40:00Z",
            "run_started_at": "2027-01-01T21:40:00Z",
        }
        self.assertFalse(concurrency_drop_detected(cancelled, [later]))

    def test_recover_redispatches_parseable_cancelled_dry_run(self):
        now = datetime(2027, 1, 1, 22, 0, tzinfo=timezone.utc)
        cancelled = {
            "id": 53188938189,
            "conclusion": "cancelled",
            "status": "completed",
            "display_title": RUN_NAME,
            "created_at": "2027-01-01T19:36:39Z",
            "updated_at": "2027-01-01T21:53:24Z",
        }
        verification = {
            "id": 53205279300,
            "created_at": "2027-01-01T21:53:23Z",
            "run_started_at": "2027-01-01T21:53:23Z",
        }
        posted = []

        def fake_list(token, workflow, per_page=100):
            if workflow == "longform-youtube.yml":
                return [cancelled]
            if workflow == "verify-youtube-publications.yml":
                return [verification]
            return []

        def fake_jobs(token, run_id):
            return 0

        def fake_api(method, path, token, payload=None):
            posted.append((method, path, payload))
            return None

        with patch("reconcile_longform_schedule.list_workflow_runs", side_effect=fake_list), patch(
            "reconcile_longform_schedule.run_job_count", side_effect=fake_jobs
        ), patch("reconcile_longform_schedule.api_request", side_effect=fake_api):
            recovered = recover_cancelled_never_started_runs("token", now)

        self.assertEqual(len(recovered), 1)
        self.assertIn("re-dispatched cancelled never-started run 53188938189", recovered[0])
        self.assertEqual(posted[0][0], "POST")
        self.assertIn("/dispatches", posted[0][1])
        self.assertEqual(posted[0][2]["inputs"]["dry_run"], "true")
        self.assertEqual(posted[0][2]["inputs"]["channel"], "astrotobby")

    def test_recover_reruns_legacy_cancelled_run_without_inputs_in_title(self):
        now = datetime(2027, 1, 1, 22, 0, tzinfo=timezone.utc)
        cancelled = {
            "id": 53188938189,
            "conclusion": "cancelled",
            "display_title": "Daily long-form YouTube",
            "created_at": "2027-01-01T19:36:39Z",
            "updated_at": "2027-01-01T21:53:24Z",
        }
        verification = {
            "id": 53205279300,
            "created_at": "2027-01-01T21:53:23Z",
            "run_started_at": "2027-01-01T21:53:23Z",
        }
        posted = []

        def fake_list(token, workflow, per_page=100):
            if workflow == "longform-youtube.yml":
                return [cancelled]
            if workflow == "verify-youtube-publications.yml":
                return [verification]
            return []

        with patch("reconcile_longform_schedule.list_workflow_runs", side_effect=fake_list), patch(
            "reconcile_longform_schedule.run_job_count", return_value=0
        ), patch(
            "reconcile_longform_schedule.api_request",
            side_effect=lambda method, path, token, payload=None: posted.append((method, path)),
        ):
            recovered = recover_cancelled_never_started_runs("token", now)

        self.assertEqual(recovered, ["re-ran cancelled never-started run 53188938189"])
        self.assertEqual(posted, [("POST", "/repos/astrotobby/AI-GEMS/actions/runs/53188938189/rerun")])

    def test_started_or_manually_cancelled_runs_are_not_recovered(self):
        now = datetime(2027, 1, 1, 22, 0, tzinfo=timezone.utc)
        started = {
            "id": 1,
            "conclusion": "cancelled",
            "display_title": "Daily long-form YouTube",
            "created_at": (now - timedelta(hours=1)).isoformat(),
            "updated_at": now.isoformat(),
        }
        manual = {
            "id": 2,
            "conclusion": "cancelled",
            "display_title": "Daily long-form YouTube",
            "created_at": (now - timedelta(hours=2)).isoformat(),
            "updated_at": (now - timedelta(hours=1, minutes=50)).isoformat(),
        }

        def fake_list(token, workflow, per_page=100):
            if workflow == "longform-youtube.yml":
                return [started, manual]
            return []

        def fake_jobs(token, run_id):
            return 1 if run_id == 1 else 0

        with patch("reconcile_longform_schedule.list_workflow_runs", side_effect=fake_list), patch(
            "reconcile_longform_schedule.run_job_count", side_effect=fake_jobs
        ), patch("reconcile_longform_schedule.api_request") as api:
            recovered = recover_cancelled_never_started_runs("token", now)

        self.assertEqual(recovered, [])
        api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
