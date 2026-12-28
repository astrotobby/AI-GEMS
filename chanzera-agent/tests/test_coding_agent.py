from pathlib import Path
import tempfile
import unittest

from guardrail_lab.coding_agent import OpenCodeAgent


class CodingAgentValidationTests(unittest.TestCase):
    def test_workspace_accepts_existing_absolute_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            result = OpenCodeAgent.validate_workspace(directory)
            self.assertEqual(result, Path(directory).resolve())

    def test_workspace_rejects_relative_path(self):
        with self.assertRaises(ValueError):
            OpenCodeAgent.validate_workspace("relative/project")

    def test_workspace_rejects_missing_path(self):
        with self.assertRaises(ValueError):
            OpenCodeAgent.validate_workspace(str(Path(tempfile.gettempdir()) / "chanzera-missing-workspace"))

    def test_workspace_rejects_file_path(self):
        with tempfile.NamedTemporaryFile() as handle:
            with self.assertRaises(ValueError):
                OpenCodeAgent.validate_workspace(handle.name)

    def test_session_id_accepts_opencode_ids(self):
        self.assertEqual(
            OpenCodeAgent._validate_session_id("ses_d4281be23ffefuXbb904Rk3GnZ"),
            "ses_d4281be23ffefuXbb904Rk3GnZ",
        )

    def test_session_id_rejects_path_characters(self):
        with self.assertRaises(ValueError):
            OpenCodeAgent._validate_session_id("../../other-session")

    def test_session_id_rejects_empty_id(self):
        with self.assertRaises(ValueError):
            OpenCodeAgent._validate_session_id("")

    def test_data_unwraps_v2_response(self):
        payload = {"data": [{"type": "assistant", "content": []}]}
        self.assertEqual(OpenCodeAgent._data(payload), payload["data"])


if __name__ == "__main__":
    unittest.main()
