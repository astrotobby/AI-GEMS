"""Guard workflow bash steps against shell syntax errors before they reach production."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / "workflows"


def _run_blocks(text: str):
    """Yield (line_number, script) for every bash `run: |` block without needing PyYAML.

    GitHub strips the common leading indentation of a literal block, so the
    extracted script matches what bash receives on the runner.
    """
    lines = text.split("\n")
    index = 0
    current_shell = "bash"
    while index < len(lines):
        stripped = lines[index].strip()
        if stripped.startswith("- "):
            current_shell = "bash"
        if stripped.startswith("shell:"):
            current_shell = stripped.split(":", 1)[1].strip()
        if stripped in ("run: |", "run: |-", "run: |+") or stripped.startswith("- run: |"):
            key_indent = len(lines[index]) - len(lines[index].lstrip())
            body: list[str] = []
            cursor = index + 1
            while cursor < len(lines):
                line = lines[cursor]
                if line.strip() and (len(line) - len(line.lstrip())) <= key_indent:
                    break
                body.append(line)
                cursor += 1
            index = cursor
            if current_shell not in ("bash", "sh"):
                continue
            indents = [len(b) - len(b.lstrip()) for b in body if b.strip()]
            cut = min(indents) if indents else 0
            yield cursor, "\n".join(b[cut:] if b.strip() else "" for b in body) + "\n"
            continue
        index += 1


@unittest.skipUnless(shutil.which("bash"), "bash is required")
class WorkflowShellSyntaxTests(unittest.TestCase):
    def test_every_literal_run_block_parses_with_bash(self):
        failures = []
        checked = 0
        for workflow in sorted(WORKFLOWS.glob("*.yml")):
            for line_number, script in _run_blocks(workflow.read_text(encoding="utf-8")):
                checked += 1
                result = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True)
                if result.returncode:
                    failures.append(f"{workflow.name}:{line_number}: {result.stderr.strip()}")
        self.assertGreater(checked, 0)
        self.assertEqual(failures, [], "\n".join(failures))

    def test_longform_quota_heredoc_terminator_is_not_indented(self):
        text = (WORKFLOWS / "longform-youtube.yml").read_text(encoding="utf-8")
        self.assertIn("QUOTA_REASON=\"$(python - <<'PY'", text)
        self.assertIn("\n          PY\n            )\"\n", text)

    def test_remote_registry_snapshot_keeps_gzip_suffix(self):
        text = (WORKFLOWS / "longform-youtube.yml").read_text(encoding="utf-8")
        self.assertIn('remote-visual-registry.json.gz"', text)
        self.assertNotIn('remote-visual-registry.json"', text)


if __name__ == "__main__":
    unittest.main()
