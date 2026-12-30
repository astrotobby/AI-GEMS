#!/usr/bin/env python3
"""Offline tests for the YouTube OAuth health issue reporter."""
import unittest

import report_youtube_oauth_health as health


class FakeGitHub:
    def __init__(self, issues=None, label_exists=True):
        self.issues = list(issues or [])
        self.label_exists = label_exists
        self.calls = []

    def __call__(self, url, token, method="GET", payload=None):
        self.calls.append((method, url, payload))
        if url.endswith("/labels/youtube-oauth") and method == "GET":
            if not self.label_exists:
                raise health.HealthError("GitHub API GET failed with HTTP 404: missing")
            return 200, {"name": "youtube-oauth"}
        if url.endswith("/labels") and method == "POST":
            self.label_exists = True
            return 201, payload
        if "/issues?" in url and method == "GET":
            return 200, list(self.issues)
        if url.endswith("/issues") and method == "POST":
            created = {"number": 41, **payload}
            self.issues.append(created)
            return 201, created
        if "/comments" in url and method == "POST":
            return 201, payload
        if "/issues/" in url and method == "PATCH":
            return 200, payload
        raise AssertionError(f"unexpected request {method} {url}")


FAILURE = {
    "ok": False,
    "channels": [{
        "title": "Astro Tobby",
        "ok": False,
        "error": 'YouTube token refresh failed: {"error":"invalid_grant"}',
    }],
}


class YoutubeOAuthHealthReportTests(unittest.TestCase):
    def test_failure_opens_one_labelled_issue_with_fix_steps(self):
        github = FakeGitHub()
        result = health.report(FAILURE, "astrotobby/AI-GEMS", "token", requester=github)
        self.assertEqual(result, "opened")
        created = [call for call in github.calls if call[0] == "POST" and call[1].endswith("/issues")]
        self.assertEqual(len(created), 1)
        body = created[0][2]["body"]
        self.assertEqual(created[0][2]["labels"], ["youtube-oauth"])
        self.assertIn("Astro Tobby", body)
        self.assertIn("invalid_grant", body)
        self.assertIn("https://console.cloud.google.com/auth/audience", body)
        self.assertIn("generate-youtube-auth-links.yml", body)
        self.assertIn("reauthorize-youtube-channel.yml", body)
        self.assertNotIn("1//", body)

    def test_failure_updates_existing_issue_instead_of_opening_another(self):
        github = FakeGitHub(issues=[{"number": 7, "title": health.TITLE}])
        result = health.report(FAILURE, "astrotobby/AI-GEMS", "token", requester=github)
        self.assertEqual(result, "updated")
        patches = [call for call in github.calls if call[0] == "PATCH"]
        self.assertEqual(len(patches), 1)
        self.assertTrue(patches[0][1].endswith("/issues/7"))
        self.assertIn("Astro Tobby", patches[0][2]["body"])
        created = [call for call in github.calls if call[0] == "POST" and call[1].endswith("/issues")]
        self.assertEqual(created, [])

    def test_success_closes_open_youtube_oauth_issue(self):
        github = FakeGitHub(issues=[{"number": 7, "title": health.TITLE}])
        result = health.report({"ok": True, "channels": []}, "astrotobby/AI-GEMS", "token", requester=github)
        self.assertEqual(result, "closed")
        patches = [call for call in github.calls if call[0] == "PATCH"]
        self.assertEqual(patches[0][2]["state"], "closed")

    def test_scope_and_identity_failures_are_alert_worthy(self):
        self.assertTrue(health.should_alert({
            "ok": False,
            "channels": [{"title": "DIJITOL NOMAD", "ok": False, "error": "YouTube OAuth token is upload-only or read-only."}],
        }))
        self.assertTrue(health.should_alert({
            "ok": False,
            "channels": [{"title": "Astro Tobby", "ok": False, "error": "authenticated channel ID is 'UCother'"}],
        }))
        self.assertFalse(health.should_alert({"ok": True, "channels": []}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
