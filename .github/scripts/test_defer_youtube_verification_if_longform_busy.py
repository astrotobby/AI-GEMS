from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from defer_youtube_verification_if_longform_busy import (
    writer_runs_in_progress,
    write_output,
)


class DeferVerificationTests(unittest.TestCase):
    def test_in_progress_longform_writer_is_busy(self):
        def fake_fetch(path, token):
            if "longform-youtube.yml" in path:
                return {"workflow_runs": [{"id": 11, "status": "in_progress"}]}
            return {"workflow_runs": []}

        busy = writer_runs_in_progress("token", fetch=fake_fetch)
        self.assertEqual(busy, [{"workflow": "longform-youtube.yml", "id": 11, "status": "in_progress"}])

    def test_pending_or_completed_writers_are_not_busy(self):
        def fake_fetch(path, token):
            return {"workflow_runs": [{"id": 12, "status": "pending"}]}

        self.assertEqual(writer_runs_in_progress("token", fetch=fake_fetch), [])

    def test_write_output_records_busy_flag(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "github_output"
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}):
                write_output(True)
            self.assertEqual(output.read_text(encoding="utf-8"), "busy=true\n")


if __name__ == "__main__":
    unittest.main()
