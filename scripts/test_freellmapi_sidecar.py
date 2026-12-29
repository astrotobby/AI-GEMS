"""Offline safety tests for the optional FreeLLMAPI GitHub Actions sidecar."""
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from urllib.error import HTTPError
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freellmapi_sidecar as sidecar


class FreeLLMApiSidecarTests(unittest.TestCase):
    def test_repair_models_are_curated_text_ids_not_auto_alias(self):
        self.assertEqual(
            sidecar.DEFAULT_LONGFORM_REPAIR_MODELS,
            (
                "ovh/Mistral-Small-3.2-24B-Instruct-2506",
                "ovh/Meta-Llama-3_3-70B-Instruct",
                "ovh/gpt-oss-20b",
            ),
        )
        self.assertTrue(all(not model.startswith("auto:") for model in sidecar.DEFAULT_LONGFORM_REPAIR_MODELS))

    def test_select_horde_model_prefers_staffed_text_route_with_low_queue(self):
        selected = sidecar.select_horde_model({
            "data": [
                {
                    "id": "slow/huge-model",
                    "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
                    "context_length": 131072,
                    "top_provider": {"max_completion_tokens": 8192},
                    "x_horde": {"workers": 1, "queued": 12000},
                },
                {
                    "id": "koboldcpp/RPBizkit-Gemma4-v2-26B-A4B",
                    "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
                    "context_length": 65536,
                    "top_provider": {"max_completion_tokens": 16384},
                    "x_horde": {"workers": 1, "queued": 0},
                },
                {
                    "id": "unavailable/text-model",
                    "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
                    "context_length": 32768,
                    "top_provider": {"max_completion_tokens": 4096},
                    "x_horde": {"workers": 0, "queued": 0},
                },
                {
                    "id": "vision-only",
                    "architecture": {"input_modalities": ["image"], "output_modalities": ["text"]},
                    "context_length": 32768,
                    "top_provider": {"max_completion_tokens": 4096},
                    "x_horde": {"workers": 5, "queued": 0},
                },
            ]
        })
        self.assertEqual(selected["id"], "koboldcpp/RPBizkit-Gemma4-v2-26B-A4B")

    def test_select_horde_model_fails_when_no_staffed_text_route(self):
        with self.assertRaisesRegex(RuntimeError, "no staffed text model"):
            sidecar.select_horde_model({"data": []})

    def test_free_llmapi_smoke_retries_transient_empty_completion_once(self):
        response = {
            "choices": [{"message": {"content": "READY"}}],
        }
        with patch.object(
            sidecar,
            "request_json",
            side_effect=[
                RuntimeError("FreeLLMAPI returned HTTP 502: empty_completion upstream provider error"),
                response,
            ],
        ) as request:
            with patch.object(sidecar.time, "sleep") as sleep:
                result = sidecar.smoke_test_longform_inference("test-client-key")
        self.assertEqual(result, response)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(request.call_args.kwargs["timeout"], 570)
        self.assertEqual(request.call_args.kwargs["payload"]["max_tokens"], 64)
        sleep.assert_called_once_with(5)

    def test_free_llmapi_smoke_stops_after_three_transient_failures(self):
        failure = RuntimeError("HTTP 502 empty_completion upstream provider errors")
        with patch.object(sidecar, "request_json", side_effect=[failure, failure, failure]) as request:
            with patch.object(sidecar.time, "sleep") as sleep:
                with self.assertRaisesRegex(RuntimeError, "after 3 bounded attempt"):
                    sidecar.smoke_test_longform_inference("test-client-key", attempts=3)
        self.assertEqual(request.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [5, 10])

    def test_bootstrap_uses_only_anonymous_ovh_and_horde_and_disables_kilo(self):
        with tempfile.TemporaryDirectory() as temp:
            github_env = str(Path(temp) / "github_env")
            Path(github_env).write_text("", encoding="utf-8")
            os.environ["RUNNER_TEMP"] = temp
            os.environ["GITHUB_ENV"] = github_env
            github_output = str(Path(temp) / "github_output")
            Path(github_output).write_text("", encoding="utf-8")
            os.environ["GITHUB_OUTPUT"] = github_output
            os.environ["FREELLMAPI_ENABLED"] = "true"

            seen = {}
            horde_model = {
                "id": "koboldcpp/RPBizkit-Gemma4-v2-26B-A4B",
                "context_length": 65536,
                "top_provider": {"max_completion_tokens": 16384},
                "x_horde": {"workers": 1, "queued": 0},
            }

            def fake_request(path, method="GET", payload=None, bearer=None, timeout=15):
                config_path = Path(temp) / "freellmapi-longform" / "config.json"
                if path == "/api/ping":
                    config = json.loads(config_path.read_text(encoding="utf-8"))
                    seen["config"] = config
                    seen["config_mode"] = stat.S_IMODE(config_path.stat().st_mode)
                    return {"status": "ok"}
                if path == "/api/auth/login":
                    return {"token": "session-test-only"}
                if path == "/api/profiles" and method == "GET":
                    self.assertEqual(bearer, "session-test-only")
                    return [{"id": 7, "name": "Default", "type": "default"}]
                if path == "/api/profiles" and method == "POST":
                    self.assertEqual(bearer, "session-test-only")
                    self.assertEqual(payload, {"name": "longform", "empty": True})
                    seen["longform_profile_create"] = payload
                    return {"id": 8, "name": "longform", "type": "custom", "auto_include_new_models": False}
                if path == "/api/profiles/8":
                    self.assertEqual(method, "PUT")
                    self.assertEqual(payload, {
                        "auto_include_new_models": False,
                        "routing_strategy": "reliable",
                    })
                    self.assertEqual(bearer, "session-test-only")
                    seen["profile_update"] = payload
                    return {"id": 8, "auto_include_new_models": False}
                if path == "/api/profiles/active" and method == "POST":
                    self.assertEqual(payload, {"profileId": 8})
                    seen["profile_activated"] = payload
                    return {"activeProfileId": 8}
                if path == "/api/fallback?profile=8" and method == "GET":
                    self.assertEqual(bearer, "session-test-only")
                    enabled = seen.get("selected_enabled", False)
                    return [{
                        "modelDbId": 42,
                        "platform": "aihorde",
                        "modelId": horde_model["id"],
                        "enabled": enabled,
                    }]
                if path == "/api/fallback?profile=8" and method == "PUT":
                    self.assertEqual(bearer, "session-test-only")
                    self.assertEqual(payload, [{"modelDbId": 42, "priority": 1, "enabled": True}])
                    seen["selected_enabled"] = True
                    return {"success": True}
                if path == "/api/models" and method == "POST":
                    self.assertEqual(bearer, "session-test-only")
                    self.assertEqual(payload["platform"], "aihorde")
                    self.assertEqual(payload["modelId"], horde_model["id"])
                    self.assertFalse(payload["supportsTools"])
                    seen["model_registration"] = payload
                    return {"success": True, "id": 42}
                if path == "/api/models" and method == "GET":
                    self.assertEqual(bearer, "session-test-only")
                    seen["admin_catalog_read"] = True
                    return [{
                        "id": 42,
                        "platform": "aihorde",
                        "modelId": horde_model["id"],
                        "enabled": True,
                        "fallbackEnabled": True,
                    }]
                if path == "/api/client-profiles":
                    self.assertEqual(bearer, "session-test-only")
                    return {"key": "sk-cp-test-only"}
                if path == "/v1/chat/completions":
                    self.assertEqual(method, "POST")
                    self.assertEqual(bearer, "sk-cp-test-only")
                    self.assertEqual(payload["model"], "auto:longform")
                    seen["smoke_payload"] = payload
                    seen["smoke_timeout"] = timeout
                    return {"choices": [{"message": {"content": "READY"}}]}
                raise AssertionError(f"Unexpected FreeLLMAPI endpoint: {path}")

            def fake_docker(args, timeout=300):
                if args[:4] == ["run", "--rm", "--entrypoint", "sh"]:
                    return CompletedProcess(args, 0, "1000:1000", "")
                if args and args[0] == "run" and "--detach" in args:
                    env_file = Path(args[args.index("--env-file") + 1])
                    seen["container_env"] = env_file.read_text(encoding="utf-8")
                if args[:2] == ["inspect", "--format"]:
                    return CompletedProcess(args, 0, "running", "")
                return CompletedProcess(args, 0, "container-id", "")

            with patch.object(sidecar, "docker", side_effect=fake_docker) as docker:
                with patch.object(sidecar.subprocess, "run", return_value=CompletedProcess([], 0, "", "")) as chown:
                    with patch.object(sidecar, "request_json", side_effect=fake_request):
                        with patch.object(sidecar, "fetch_horde_model", return_value=horde_model):
                            with patch.object(sidecar.time, "sleep"):
                                with patch("builtins.print"):
                                    self.assertTrue(sidecar.bootstrap())

            keys = seen["config"]["keys"]
            self.assertEqual(
                {(row["platform"], row.get("enabled", True)) for row in keys},
                {("ovh", True), ("aihorde", True), ("kilo", False)},
            )
            horde = next(row for row in keys if row["platform"] == "aihorde")
            self.assertEqual(horde["key"], "0000000000")
            self.assertIsNone(next(row for row in keys if row["platform"] == "ovh").get("key"))
            self.assertNotIn("provider", seen["config"])
            self.assertNotIn("models", seen["config"])
            self.assertEqual(seen["config"]["routing"]["strategy"], "reliable")
            self.assertEqual(seen["longform_profile_create"], {"name": "longform", "empty": True})
            self.assertEqual(seen["profile_update"], {
                "auto_include_new_models": False,
                "routing_strategy": "reliable",
            })
            self.assertFalse(seen["profile_update"]["auto_include_new_models"])
            self.assertEqual(seen["profile_activated"], {"profileId": 8})
            self.assertTrue(seen["selected_enabled"])
            self.assertEqual(seen["model_registration"]["modelId"], horde_model["id"])
            self.assertEqual(seen["model_registration"]["platform"], "aihorde")
            self.assertTrue(seen["admin_catalog_read"])
            self.assertEqual(seen["smoke_payload"]["model"], "auto:longform")

            container_env = seen["container_env"]
            self.assertIn("PROVIDER_TIMEOUT_AIHORDE=540000", container_env)
            self.assertEqual(container_env.count("PROVIDER_TIMEOUT_AIHORDE="), 1)

            written = Path(github_env).read_text(encoding="utf-8")
            self.assertIn("FREELLMAPI_API_KEY=sk-cp-test-only", written)
            self.assertIn("FREELLMAPI_BASE_URL=http://127.0.0.1:3001/v1", written)
            self.assertIn("FREELLMAPI_MODEL=auto:longform", written)
            self.assertIn(
                "FREELLMAPI_REPAIR_MODELS="
                + ",".join(sidecar.DEFAULT_LONGFORM_REPAIR_MODELS),
                written,
            )
            self.assertNotIn("FREELLMAPI_REPAIR_MODELS=auto:longform", written)
            self.assertIn("FREELLMAPI_READY=true", written)
            # A fresh sidecar smoke test writes readiness to both GitHub channels.
            self.assertIn("ready=true", Path(github_output).read_text(encoding="utf-8"))
            self.assertNotIn("ENCRYPTION_KEY", written)
            self.assertNotIn("longform-", written)
            self.assertEqual(seen["smoke_payload"]["max_tokens"], 64)
            self.assertEqual(seen["smoke_timeout"], 570)
            self.assertTrue(sidecar.IMAGE.endswith(":v0.16.88"))
            self.assertEqual(seen["config_mode"], 0o400)
            chown.assert_called_once()
            self.assertEqual(chown.call_args.args[0][:3], ["sudo", "chown", "1000:1000"])
            pull_call = next(call for call in docker.call_args_list if call.args[0][0] == "pull")
            self.assertEqual(pull_call.args[0][1], sidecar.IMAGE)
            inspect_node = next(call for call in docker.call_args_list if call.args[0][:4] == ["run", "--rm", "--entrypoint", "sh"])
            self.assertIn("id -u node", inspect_node.args[0][-1])
            run_call = next(call for call in docker.call_args_list if call.args[0][0] == "run" and "--detach" in call.args[0])
            self.assertIn("127.0.0.1:3001:3001", run_call.args[0])

            for name in ("RUNNER_TEMP", "GITHUB_ENV", "GITHUB_OUTPUT", "FREELLMAPI_ENABLED"):
                os.environ.pop(name, None)

    def test_request_json_exposes_safe_http_error_detail(self):
        error = HTTPError(
            url="http://127.0.0.1:3001/v1/chat/completions",
            code=400,
            msg="Bad Request",
            hdrs={},
            fp=io.BytesIO(b'{"error":{"message":"unknown auto profile auto:smart"}}'),
        )
        with patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaisesRegex(RuntimeError, "unknown auto profile auto:smart"):
                sidecar.request_json("/v1/chat/completions", bearer="sk-test-only")

    def test_container_diagnostics_include_state_and_redact_secrets(self):
        outcomes = [
            CompletedProcess([], 0, "exited|1|", ""),
            CompletedProcess(
                [],
                0,
                "startup failed; password=super-secret; ENCRYPTION_KEY=abc123; first-run setup code: 445566",
                "",
            ),
        ]
        with patch.object(sidecar, "docker", side_effect=outcomes):
            detail = sidecar.container_diagnostics(("super-secret", "abc123", "445566"))
        self.assertIn("exited|1|", detail)
        self.assertIn("startup failed", detail)
        self.assertNotIn("super-secret", detail)
        self.assertNotIn("abc123", detail)
        self.assertNotIn("445566", detail)
        self.assertIn("[REDACTED]", detail)

    def test_horde_catalogue_failure_skips_optional_sidecar_cleanly(self):
        with tempfile.TemporaryDirectory() as temp:
            output_path = Path(temp) / "github_output"
            env_path = Path(temp) / "github_env"
            output_path.write_text("", encoding="utf-8")
            env_path.write_text("", encoding="utf-8")
            previous = {
                "RUNNER_TEMP": os.environ.get("RUNNER_TEMP"),
                "GITHUB_ENV": os.environ.get("GITHUB_ENV"),
                "GITHUB_OUTPUT": os.environ.get("GITHUB_OUTPUT"),
                "FREELLMAPI_ENABLED": os.environ.get("FREELLMAPI_ENABLED"),
            }
            os.environ["RUNNER_TEMP"] = temp
            os.environ["GITHUB_ENV"] = str(env_path)
            os.environ["GITHUB_OUTPUT"] = str(output_path)
            os.environ["FREELLMAPI_ENABLED"] = "true"
            try:
                with patch.object(sidecar, "fetch_horde_model", side_effect=RuntimeError("catalog unavailable")):
                    with patch.object(sidecar, "docker", return_value=CompletedProcess([], 0, "", "")):
                        with patch("builtins.print"):
                            self.assertFalse(sidecar.bootstrap())
                self.assertIn("ready=false", output_path.read_text(encoding="utf-8"))
                self.assertEqual(env_path.read_text(encoding="utf-8"), "")
            finally:
                for name, value in previous.items():
                    if value is None:
                        os.environ.pop(name, None)
                    else:
                        os.environ[name] = value

    def test_disabled_bootstrap_does_not_touch_docker(self):
        with tempfile.TemporaryDirectory() as temp:
            output_path = Path(temp) / "github_output"
            output_path.write_text("", encoding="utf-8")
            previous_output = os.environ.get("GITHUB_OUTPUT")
            os.environ["GITHUB_OUTPUT"] = str(output_path)
            os.environ["FREELLMAPI_ENABLED"] = "false"
            try:
                with patch.object(sidecar, "docker") as docker:
                    self.assertFalse(sidecar.bootstrap())
                    docker.assert_not_called()
                self.assertIn("ready=false", output_path.read_text(encoding="utf-8"))
            finally:
                os.environ.pop("FREELLMAPI_ENABLED", None)
                if previous_output is None:
                    os.environ.pop("GITHUB_OUTPUT", None)
                else:
                    os.environ["GITHUB_OUTPUT"] = previous_output

    def test_cleanup_is_best_effort(self):
        with tempfile.TemporaryDirectory() as temp:
            os.environ["RUNNER_TEMP"] = temp
            target = Path(temp) / "freellmapi-longform"
            target.mkdir()
            (target / "config.json").write_text("{}", encoding="utf-8")
            try:
                with patch.object(sidecar, "docker", side_effect=FileNotFoundError):
                    sidecar.cleanup()
                self.assertFalse(target.exists())
            finally:
                os.environ.pop("RUNNER_TEMP", None)


if __name__ == "__main__":
    unittest.main()
