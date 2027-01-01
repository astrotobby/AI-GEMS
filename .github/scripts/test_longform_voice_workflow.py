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

    def test_longform_uses_committed_f5_tts_master_voice(self):
        main = yaml.safe_load((WORKFLOWS / "longform-youtube.yml").read_text())
        parent = main["jobs"]["render-and-publish"]
        workflow = (WORKFLOWS / "longform-youtube.yml").read_text(encoding="utf-8")
        self.assertEqual(parent["env"]["REQUIRE_F5_TTS_MASTER_VOICE"], "true")
        self.assertEqual(parent["env"]["NARRATOR"], "f5-tts")
        self.assertEqual(parent["env"]["F5_TTS_MODEL"], "F5TTS_v1_Base")
        self.assertEqual(parent["env"]["F5_TTS_SPEED"], "1.12")
        self.assertEqual(parent["env"]["F5_TTS_NFE_STEP"], "48")
        self.assertEqual(parent["env"]["F5_TTS_CFG_STRENGTH"], "2.5")
        self.assertEqual(parent["env"]["F5_TTS_SEED"], "42")
        self.assertEqual(parent["env"]["F5_TTS_REMOVE_SILENCE"], "true")
        self.assertEqual(parent["env"]["F5_TTS_REF_AUDIO"], "assets/voice_reference/ref_66.70_76.95.wav")
        verify = step("longform-youtube.yml", "Verify committed F5-TTS master voice for both channels")["run"]
        self.assertIn('"speed": 1.12', verify)
        self.assertIn('"remove_silence": True', verify)
        self.assertIn('"model": "F5TTS_v1_Base"', verify)
        self.assertIn('"nfe_step": 48', verify)
        self.assertIn('"cfg_strength": 2.5', verify)
        self.assertIn("assets/voice_reference/ref_66.70_76.95.wav", verify)
        self.assertIn("zero pitch/EQ filters", verify)
        self.assertNotIn('"speed": 1.10', verify)
        self.assertNotIn('"remove_silence": False', verify)
        self.assertGreaterEqual(int(parent["env"]["F5_TTS_TIMEOUT"]), 14400)
        self.assertEqual(parent["timeout-minutes"], 360)
        self.assertGreaterEqual(int(parent["env"]["F5_TTS_TIMEOUT"]) // 60, 180)
        setup = step("longform-youtube.yml", "Set up required F5-TTS CPU master-voice runtime")
        self.assertEqual(setup["run"], "bash scripts/setup_f5_tts.sh")
        self.assertGreaterEqual(setup["timeout-minutes"], 30)
        pipeline = step("longform-youtube.yml", "Run end-to-end long-form pipeline")
        self.assertGreaterEqual(pipeline["timeout-minutes"], 300)
        repair = step("longform-youtube.yml", "Repair existing video using its saved topic and narration")
        self.assertGreaterEqual(repair["timeout-minutes"], 300)
        for forbidden in (
            "VOICE_CLONE_REF_B64",
            "setup_chatterbox.sh",
            "CHATTERBOX_PARALLEL_ENABLED",
            "CHATTERBOX_GITHUB_TOKEN",
            ".venv-chatterbox",
        ):
            self.assertNotIn(forbidden, workflow)

    def test_repair_and_retired_parallel_worker_do_not_use_clone_secrets(self):
        repair = (WORKFLOWS / "repair-duplicate-longform-visuals.yml").read_text(encoding="utf-8")
        worker = yaml.safe_load((WORKFLOWS / "parallel-voice-clone.yml").read_text())
        worker_text = (WORKFLOWS / "parallel-voice-clone.yml").read_text(encoding="utf-8")
        facebook = (WORKFLOWS / "facebook-reels.yml").read_text(encoding="utf-8")
        self.assertIn("bash scripts/setup_f5_tts.sh", repair)
        self.assertNotIn("VOICE_CLONE_REF_B64", repair)
        self.assertNotIn("setup_chatterbox.sh", repair)
        repair_env = yaml.safe_load(repair)["jobs"]["repair"]["env"]
        self.assertEqual(repair_env["F5_TTS_SPEED"], "1.12")
        self.assertEqual(repair_env["F5_TTS_REMOVE_SILENCE"], "true")
        repair_verify = step("repair-duplicate-longform-visuals.yml", "Verify committed F5-TTS master voice for both channels")["run"]
        self.assertIn('"speed": 1.12', repair_verify)
        self.assertIn('"remove_silence": True', repair_verify)
        self.assertIn("assets/voice_reference/ref_66.70_76.95.wav", repair_verify)
        self.assertIn("zero pitch/EQ filters", repair_verify)
        self.assertEqual(worker["jobs"]["synthesize"]["runs-on"], "ubuntu-24.04")
        self.assertEqual(worker["jobs"]["synthesize"]["timeout-minutes"], 360)
        self.assertEqual(worker["jobs"]["synthesize"]["env"]["F5_TTS_MODEL"], "F5TTS_v1_Base")
        self.assertEqual(worker["jobs"]["synthesize"]["env"]["F5_TTS_SPEED"], "1.12")
        self.assertEqual(worker["jobs"]["synthesize"]["env"]["F5_TTS_REMOVE_SILENCE"], "true")
        self.assertIn("bash scripts/setup_f5_tts.sh", worker_text)
        self.assertNotIn("VOICE_CLONE_REF_B64", worker_text)
        self.assertNotIn("setup_chatterbox.sh", worker_text)
        self.assertIn("VOICE_CLONE_REF_B64", facebook)
        self.assertIn("bash scripts/setup_chatterbox.sh", facebook)
        for forbidden in ("edge-tts", "Edge TTS", "gTTS", "NARRATOR: edge", "macos-", "windows-", "self-hosted"):
            self.assertNotIn(forbidden, worker_text)

    def test_parallel_workers_install_ffmpeg_before_decoding_owner_reference(self):
        main = yaml.safe_load((WORKFLOWS / "longform-youtube.yml").read_text())
        worker = yaml.safe_load((WORKFLOWS / "parallel-voice-clone.yml").read_text())
        parent_steps = [item.get("name") for item in main["jobs"]["render-and-publish"]["steps"]]
        child_steps = [item.get("name") for item in worker["jobs"]["synthesize"]["steps"]]
        setup = "Set up required F5-TTS CPU master-voice runtime"
        require_ffmpeg = "Require FFmpeg before decoding the owner voice reference"

        self.assertEqual(worker["jobs"]["synthesize"]["runs-on"], "ubuntu-24.04")
        self.assertIn("Restore cached FFmpeg packages", parent_steps)
        self.assertIn("Install FFmpeg", parent_steps)
        self.assertIn("Restore cached FFmpeg packages", child_steps)
        self.assertIn("Install FFmpeg", child_steps)
        self.assertIn(require_ffmpeg, child_steps)
        self.assertLess(child_steps.index("Install FFmpeg"), child_steps.index(require_ffmpeg))
        self.assertLess(child_steps.index(require_ffmpeg), child_steps.index(setup))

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


if __name__ == "__main__":
    unittest.main()
