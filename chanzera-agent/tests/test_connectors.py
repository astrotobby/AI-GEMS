import json
import tempfile
import unittest
from pathlib import Path

from guardrail_lab.connectors import ConnectorError, ConnectorManager


class FakeOpenCode:
    def __init__(self):
        self.calls = []
        self.status_rows = [
            {"name": "gmail", "status": {"status": "connected"}},
            {"name": "github", "status": {"status": "needs_auth", "error": "Unauthorized"}},
        ]

    @staticmethod
    def _data(payload):
        return payload.get("data", payload) if isinstance(payload, dict) else payload

    def _request(self, method, path, payload=None, timeout=25):
        self.calls.append((method, path, payload))
        if method == "GET" and path == "/api/mcp":
            return {"location": {"directory": "C:\\Projects"}, "data": self.status_rows}
        return None


class ConnectorManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config = Path(self.temp.name) / "opencode.json"
        self.config.write_text(json.dumps({
            "model": "keep-this-model",
            "mcp": {"servers": {"existing": {"type": "remote", "url": "https://example.test/mcp"}}},
        }), encoding="utf-8")
        self.client = FakeOpenCode()
        self.manager = ConnectorManager(self.client, self.config)

    def tearDown(self):
        self.temp.cleanup()

    def test_catalog_exposes_github_and_google_workspace(self):
        data = self.manager.list_connectors()
        ids = {item["id"] for item in data["connectors"]}
        self.assertTrue({"github", "gmail", "drive", "docs", "sheets", "calendar"} <= ids)

    def test_live_status_distinguishes_connected_from_needs_auth(self):
        data = self.manager.list_connectors()
        by_id = {item["id"]: item for item in data["connectors"]}
        self.assertEqual(by_id["gmail"]["status"], "connected")
        self.assertEqual(by_id["github"]["status"], "needs_auth")
        self.assertTrue(by_id["gmail"]["connected"])
        self.assertTrue(by_id["github"]["needs_auth"])

    def test_add_remote_provider_preserves_other_opencode_settings(self):
        self.manager.add("drive")
        data = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(data["model"], "keep-this-model")
        self.assertEqual(data["mcp"]["servers"]["drive"]["url"], "https://drivemcp.googleapis.com/mcp/v1")
        self.assertIn(("PUT", "/api/experimental/mcp/drive", {
            "type": "remote", "url": "https://drivemcp.googleapis.com/mcp/v1"
        }), self.client.calls)

    def test_custom_remote_requires_https(self):
        with self.assertRaises(ConnectorError):
            self.manager.add("custom-api", "http://example.com/mcp")

    def test_custom_local_endpoint_allows_loopback_http(self):
        self.manager.add("local-test", "http://127.0.0.1:8765/mcp")
        data = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(data["mcp"]["servers"]["local-test"]["url"], "http://127.0.0.1:8765/mcp")

    def test_custom_endpoint_rejects_embedded_credentials(self):
        with self.assertRaises(ConnectorError):
            self.manager.add("unsafe", "https://user:password@example.com/mcp")

    def test_remove_protects_existing_desktop_connectors(self):
        with self.assertRaises(ConnectorError):
            self.manager.remove("computer-use")


if __name__ == "__main__":
    unittest.main()
