"""Atomic-save / backup-recovery tests for the clipper ledger.

The ledger is the only record that prevents double-posting and double-submitting,
so a partially written file must never be able to lose jobs.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "whop-clipper"))

from clipper.ledger import Ledger  # noqa: E402


class LedgerDurabilityTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.path = Path(self._dir.name) / "state" / "ledger.json"

    def tearDown(self):
        self._dir.cleanup()

    def test_save_leaves_no_temp_file_and_writes_a_backup(self):
        ledger = Ledger(self.path)
        ledger.data["jobs"]["job-1"] = {"id": "job-1", "status": "planned", "history": []}
        ledger.save()

        self.assertTrue(self.path.exists())
        self.assertTrue(self.path.with_suffix(".json.tmp").exists() is False)
        self.assertTrue(self.path.with_suffix(".json.bak").exists())
        self.assertEqual(json.loads(self.path.read_text())["jobs"]["job-1"]["status"], "planned")

    def test_corrupt_primary_recovers_from_backup(self):
        ledger = Ledger(self.path)
        ledger.data["jobs"]["job-1"] = {"id": "job-1", "status": "published", "history": []}
        ledger.save()
        ledger.save()  # second save promotes the good copy to .bak

        self.path.write_text("{ this is not json", encoding="utf-8")

        recovered = Ledger(self.path)
        self.assertIn("job-1", recovered.jobs)
        self.assertEqual(recovered.jobs["job-1"]["status"], "published")

    def test_missing_ledger_starts_empty(self):
        ledger = Ledger(self.path)
        self.assertEqual(ledger.jobs, {})
        self.assertEqual(ledger.data["seen"], {})

    def test_move_records_history_and_persists(self):
        ledger = Ledger(self.path)
        ledger.data["jobs"]["job-1"] = {"id": "job-1", "status": "planned", "history": []}
        ledger.move(ledger.jobs["job-1"], "sourced")

        self.assertEqual(ledger.jobs["job-1"]["status"], "sourced")
        self.assertEqual(ledger.jobs["job-1"]["history"][-1]["to"], "sourced")
        self.assertEqual(json.loads(self.path.read_text())["jobs"]["job-1"]["status"], "sourced")

    def test_merge_keeps_the_most_recent_version(self):
        ledger = Ledger(self.path)
        ledger.data["jobs"]["job-1"] = {"id": "job-1", "status": "planned", "created": "2026-01-01T00:00:00+00:00"}
        taken = ledger.merge({"jobs": {"job-1": {"id": "job-1", "status": "published",
                                                 "updated": "2026-02-01T00:00:00+00:00"}}})
        self.assertEqual(taken, 1)
        self.assertEqual(ledger.jobs["job-1"]["status"], "published")


if __name__ == "__main__":
    unittest.main(verbosity=2)
