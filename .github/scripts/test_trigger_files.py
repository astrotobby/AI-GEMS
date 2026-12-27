"""Consistency guards for the committed trigger files.

`.github/triggers/*.json` are one-use switches: pushing a change to one of them is
what starts a workflow run. Two failure modes are silent and expensive —

* a workflow references a trigger file that no longer exists (the run never
  starts, and nothing reports it), and
* a trigger file exists that no workflow references (a switch that looks armed
  but cannot fire).

Both are checked here statically, without PyYAML, so the guard runs anywhere.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
TRIGGERS = ROOT / ".github" / "triggers"

TRIGGER_IN_WORKFLOW = re.compile(r'\.github/triggers/([A-Za-z0-9._-]+)')


def trigger_references() -> dict[str, set[str]]:
    """Map referenced trigger filename -> workflows that mention it."""
    refs: dict[str, set[str]] = {}
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for name in TRIGGER_IN_WORKFLOW.findall(path.read_text(encoding="utf-8")):
            refs.setdefault(name, set()).add(path.name)
    return refs


class TriggerFileConsistencyTests(unittest.TestCase):
    def test_every_referenced_trigger_file_exists(self):
        missing = {
            name: sorted(workflows)
            for name, workflows in trigger_references().items()
            if not (TRIGGERS / name).is_file()
        }
        self.assertEqual(missing, {}, f"workflows reference missing trigger files: {missing}")

    def test_no_orphaned_trigger_files(self):
        referenced = set(trigger_references())
        orphans = sorted(p.name for p in TRIGGERS.glob("*.json") if p.name not in referenced)
        self.assertEqual(
            orphans,
            [],
            "trigger files that no workflow references (they look armed but cannot fire): "
            f"{orphans}",
        )

    def test_triggers_are_valid_json_objects(self):
        import json

        for path in sorted(TRIGGERS.glob("*.json")):
            with self.subTest(trigger=path.name):
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertIsInstance(data, dict)

    def test_longform_private_qa_trigger_can_only_upload_privately(self):
        import json

        path = TRIGGERS / "longform-private-qa.json"
        if not path.is_file():
            self.skipTest("private QA trigger is not present in this revision")
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data.get("dry_run"), False)
        self.assertEqual(data.get("publish_now"), False)
        self.assertEqual(data.get("quality_check_only"), True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
