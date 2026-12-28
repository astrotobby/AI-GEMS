import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from guardrail_lab.storage import ChanzeraStore


class StorageAndSchedulerTests(unittest.TestCase):
    def test_set_get_and_get_all_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ChanzeraStore(db_path=Path(tmp) / "chanzera.db")
            store.set_key("notebooks", [{"name": "Test", "path": "C:/temp"}])
            self.assertEqual(store.get_key("notebooks"), [{"name": "Test", "path": "C:/temp"}])
            all_state = store.get_all()
            self.assertIn("notebooks", all_state)
            with self.assertRaises(ValueError):
                store.set_key("disallowed_key", {})

    def test_server_side_scheduler_runs_due_tasks_and_records_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ChanzeraStore(db_path=Path(tmp) / "chanzera.db")
            past = time.time() - 60
            store.set_key("schedules", [
                {
                    "id": "s1",
                    "title": "Morning check",
                    "prompt": "Summarize status",
                    "nextRun": past,
                    "frequency": "once",
                    "enabled": True,
                }
            ])
            fake_router = MagicMock()
            fake_router.chat_completion.return_value = "All systems green."
            ran = store.run_due_schedules(fake_router)
            self.assertEqual(len(ran), 1)
            self.assertEqual(ran[0]["status"], "ok")
            self.assertEqual(ran[0]["output"], "All systems green.")
            self.assertEqual(len(store.list_schedule_runs()), 1)
            updated = store.get_key("schedules")
            self.assertFalse(updated[0]["enabled"])


if __name__ == "__main__":
    unittest.main()
