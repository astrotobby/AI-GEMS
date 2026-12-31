import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def step(workflow, name):
    data = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))
    for job in data["jobs"].values():
        for item in job.get("steps", []):
            if item.get("name") == name:
                return item
    raise AssertionError(name)


class LongformVoiceWorkflowTests(unittest.TestCase):
    def run_quota(self, mode):
        script = step("longform-youtube.yml", "Run end-to-end long-form pipeline")["run"]
        start = script.index('if [ "$DRY_RUN" != "true" ]')
        end = script.index('python ../astro-blog/scripts/longform_pipeline.py')
        block = script[start:end]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / ".github" / "scripts"
            scripts.mkdir(parents=True)
            if mode == "error":
                quota = "raise RuntimeError('quota unavailable')\n"
            else:
                quota = f"def slot_allowed(*args):\n    return ({mode == 'allow'!r}, 'quota decision')\n"
            (scripts / "youtube_quota.py").write_text(quota)
            (scripts / "record_quota_deferral.py").write_text("raise SystemExit(23)\n")
            bindir = root / "bin"
            bindir.mkdir()
            python_shim = bindir / "python"
            if not python_shim.exists():
                python_shim.symlink_to(sys.executable)
            env = dict(os.environ)
            env.update({
                "PATH": str(bindir) + os.pathsep + str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", ""),
                "GITHUB_WORKSPACE": str(root),
                "DRY_RUN": "false",
                "QUALITY_CHECK_ONLY": "false",
                "CHANNEL": "astrotobby",
                "SLOT": "10:00",
            })
            return subprocess.run(
                ["bash", "-c", "set -euo pipefail\n" + block + "\necho PIPELINE_REACHED\n"],
                cwd=root, env=env, text=True, capture_output=True,
            )

    def test_quota_check_allows_available_slot(self):
        result = self.run_quota("allow")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("quota decision", result.stdout)
        self.assertIn("PIPELINE_REACHED", result.stdout)
        self.assertNotIn("IndentationError", result.stderr)

    def test_quota_check_error_stops_rendering(self):
        result = self.run_quota("error")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("PIPELINE_REACHED", result.stdout)
        self.assertIn("quota unavailable", result.stderr)

    def test_exhausted_quota_does_not_render(self):
        result = self.run_quota("deny")
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertNotIn("PIPELINE_REACHED", result.stdout)

    def test_parallel_workers_preserve_approved_voice(self):
        main = yaml.safe_load((WORKFLOWS / "longform-youtube.yml").read_text())
        worker = yaml.safe_load((WORKFLOWS / "parallel-voice-clone.yml").read_text())
        parent = main["jobs"]["render-and-publish"]
        child = worker["jobs"]["synthesize"]
        self.assertEqual(main["permissions"]["actions"], "write")
        self.assertEqual(parent["env"]["CHATTERBOX_PARALLEL_ENABLED"], "true")
        self.assertEqual(parent["env"]["CHATTERBOX_JOB_TIMEOUT_MINUTES"], str(parent["timeout-minutes"]))
        self.assertEqual(parent["env"]["CHATTERBOX_RENDER_RESERVE_MINUTES"], "45")
        self.assertEqual(parent["env"]["REQUIRE_CLONED_VOICE"], "true")
        self.assertLessEqual(parent["timeout-minutes"], 360)
        for key in (
            "REQUIRE_CLONED_VOICE", "CHATTERBOX_MODEL", "CHATTERBOX_CFG_WEIGHT",
            "CHATTERBOX_EXAGGERATION", "CHATTERBOX_TEMPERATURE",
        ):
            self.assertEqual(parent["env"][key], child["env"][key])
        self.assertEqual(child["env"]["REQUIRE_CLONED_VOICE"], "true")
        self.assertEqual(child["env"]["CHATTERBOX_MODEL"], "standard")
        self.assertEqual(child["runs-on"], "ubuntu-24.04")
        self.assertEqual(
            {k: v for k, v in parent["env"].items() if k.startswith("VOICE_CLONE_REF_B64")},
            {k: v for k, v in child["env"].items() if k.startswith("VOICE_CLONE_REF_B64")},
        )
        save = step("longform-youtube.yml", "Save completed Chatterbox narration chunks")
        self.assertTrue(save["if"].startswith("always()"))
        pipeline = step("longform-youtube.yml", "Run end-to-end long-form pipeline")
        self.assertIn("CHATTERBOX_GITHUB_TOKEN", pipeline["env"])

    def test_parallel_workers_install_ffmpeg_before_decoding_owner_reference(self):
        main = yaml.safe_load((WORKFLOWS / "longform-youtube.yml").read_text())
        worker = yaml.safe_load((WORKFLOWS / "parallel-voice-clone.yml").read_text())
        parent_steps = [item.get("name") for item in main["jobs"]["render-and-publish"]["steps"]]
        child_steps = [item.get("name") for item in worker["jobs"]["synthesize"]["steps"]]
        synthesize = "Synthesize and checkpoint assigned narration chunks"
        require_ffmpeg = "Require FFmpeg before decoding the owner voice reference"

        self.assertEqual(worker["jobs"]["synthesize"]["runs-on"], "ubuntu-24.04")
        self.assertEqual(worker["jobs"]["synthesize"]["env"]["REQUIRE_CLONED_VOICE"], "true")
        self.assertEqual(worker["jobs"]["synthesize"]["env"]["CHATTERBOX_MODEL"], "standard")
        self.assertIn("Restore cached FFmpeg packages", parent_steps)
        self.assertIn("Install FFmpeg", parent_steps)
        self.assertIn("Restore cached FFmpeg packages", child_steps)
        self.assertIn("Install FFmpeg", child_steps)
        self.assertIn(require_ffmpeg, child_steps)
        self.assertLess(child_steps.index("Install FFmpeg"), child_steps.index(require_ffmpeg))
        self.assertLess(child_steps.index(require_ffmpeg), child_steps.index(synthesize))

        parent_cache = step("longform-youtube.yml", "Restore cached FFmpeg packages")
        child_cache = step("parallel-voice-clone.yml", "Restore cached FFmpeg packages")
        self.assertEqual(parent_cache["uses"], child_cache["uses"])
        self.assertEqual(parent_cache["with"], child_cache["with"])

        parent_install = step("longform-youtube.yml", "Install FFmpeg")["run"]
        child_install = step("parallel-voice-clone.yml", "Install FFmpeg")["run"]
        self.assertEqual(parent_install, child_install)
        for needle in (
            "apt-get install -y",
            "--no-install-recommends ffmpeg",
            "ffmpeg -version",
            "ffprobe -version",
        ):
            self.assertIn(needle, child_install)

        require = step("parallel-voice-clone.yml", require_ffmpeg)["run"]
        self.assertIn("command -v ffmpeg", require)
        self.assertIn("command -v ffprobe", require)

        worker_text = (WORKFLOWS / "parallel-voice-clone.yml").read_text(encoding="utf-8")
        for forbidden in ("edge-tts", "Edge TTS", "gTTS", "NARRATOR: edge", "macos-", "windows-", "self-hosted"):
            self.assertNotIn(forbidden, worker_text)


if __name__ == "__main__":
    unittest.main()
