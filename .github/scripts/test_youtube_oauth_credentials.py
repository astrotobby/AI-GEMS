#!/usr/bin/env python3
"""Offline tests for YouTube OAuth credential fallback selection."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import youtube_oauth_credentials as creds
import youtube_oauth_secret_storage as storage


class YoutubeOAuthCredentialTests(unittest.TestCase):
    def test_revoked_durable_token_falls_back_to_environment_token(self):
        with tempfile.TemporaryDirectory() as directory:
            token_dir = Path(directory)
            (token_dir / "ASTRO_TOBBY.json").write_text(json.dumps({
                "client_id": "file-id",
                "client_secret": "file-secret",
                "refresh_token": "revoked-file-token",
                "channel_id": creds.CHANNELS["astrotobby"]["id"],
            }), encoding="utf-8")
            env = {
                "YOUTUBE_REFRESH_TOKEN_ASTRO_TOBBY": "working-env-token",
                "YOUTUBE_CLIENT_ID": "env-id",
                "YOUTUBE_CLIENT_SECRET": "env-secret",
            }

            def refresher(item):
                if item["refresh_token"] == "revoked-file-token":
                    raise creds.CredentialError("invalid_grant")
                if item["refresh_token"] == "working-env-token":
                    return "access-token"
                raise creds.CredentialError("unexpected token")

            with patch.object(creds, "TOKEN_DIR", token_dir), patch.dict(os.environ, env, clear=True):
                selected = creds.select_working_credentials("astrotobby", refresher=refresher)
            self.assertEqual(selected["refresh_token"], "working-env-token")
            self.assertEqual(selected["source"], "env:YOUTUBE_REFRESH_TOKEN_ASTRO_TOBBY")
            self.assertEqual(selected["access_token"], "access-token")

    def test_all_rejected_tokens_fail_closed_with_reauth_guidance(self):
        with tempfile.TemporaryDirectory() as directory:
            token_dir = Path(directory)
            (token_dir / "DIJITOL_NOMAD.json").write_text(json.dumps({
                "client_id": "file-id",
                "client_secret": "file-secret",
                "refresh_token": "revoked-file-token",
                "channel_id": creds.CHANNELS["digital_nomad"]["id"],
            }), encoding="utf-8")

            def refresher(_item):
                raise creds.CredentialError("invalid_grant")

            with patch.object(creds, "TOKEN_DIR", token_dir), patch.dict(os.environ, {}, clear=True):
                with self.assertRaisesRegex(creds.CredentialError, "Re-authorize this channel"):
                    creds.select_working_credentials("digital_nomad", refresher=refresher)

    def test_working_file_token_is_preferred(self):
        with tempfile.TemporaryDirectory() as directory:
            token_dir = Path(directory)
            (token_dir / "ASTRO_TOBBY.json").write_text(json.dumps({
                "client_id": "file-id",
                "client_secret": "file-secret",
                "refresh_token": "working-file-token",
                "channel_id": creds.CHANNELS["astrotobby"]["id"],
            }), encoding="utf-8")
            env = {
                "YOUTUBE_REFRESH_TOKEN_ASTRO_TOBBY": "working-env-token",
                "YOUTUBE_CLIENT_ID": "env-id",
                "YOUTUBE_CLIENT_SECRET": "env-secret",
            }

            def refresher(item):
                return "access-" + item["refresh_token"]

            with patch.object(creds, "TOKEN_DIR", token_dir), patch.dict(os.environ, env, clear=True):
                selected = creds.select_working_credentials("astrotobby", refresher=refresher)
            self.assertEqual(selected["refresh_token"], "working-file-token")
            self.assertEqual(selected["source"], "file:ASTRO_TOBBY.json")

    def test_refresh_captures_rotated_token_with_migration_token(self):
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({
                    "access_token": "access-token",
                    "refresh_token": "rotated-file-token",
                }).encode("utf-8")

        persisted = {}

        def fake_persist(slug, credentials):
            persisted["slug"] = slug
            persisted["refresh_token"] = credentials["refresh_token"]
            return True

        with tempfile.TemporaryDirectory() as directory:
            token_dir = Path(directory)
            (token_dir / "ASTRO_TOBBY.json").write_text(json.dumps({
                "client_id": "file-id",
                "client_secret": "file-secret",
                "refresh_token": "working-file-token",
                "channel_id": creds.CHANNELS["astrotobby"]["id"],
            }), encoding="utf-8")
            credentials = {
                "client_id": "file-id",
                "client_secret": "file-secret",
                "refresh_token": "working-file-token",
                "source": "file:ASTRO_TOBBY.json",
                "channel_key": "astrotobby",
            }
            with patch.object(creds, "TOKEN_DIR", token_dir), patch.object(storage, "TOKEN_DIR", token_dir), patch.dict(os.environ, {"YOUTUBE_SECRETS_MIGRATION_TOKEN": "migration"}, clear=False), patch("urllib.request.urlopen", return_value=FakeResponse()), patch.object(storage, "persist_rotated_token", fake_persist):
                access = creds.refresh_access_token(credentials)
            self.assertEqual(access, "access-token")
            self.assertEqual(credentials["refresh_token"], "rotated-file-token")
            saved = json.loads((token_dir / "ASTRO_TOBBY.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["refresh_token"], "rotated-file-token")
            self.assertEqual(persisted["slug"], "ASTRO_TOBBY")
            self.assertEqual(persisted["refresh_token"], "rotated-file-token")

    def test_refresh_captures_rotated_token_without_migration_token(self):
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({
                    "access_token": "access-token",
                    "refresh_token": "rotated-file-token",
                }).encode("utf-8")

        with tempfile.TemporaryDirectory() as directory:
            token_dir = Path(directory)
            (token_dir / "ASTRO_TOBBY.json").write_text(json.dumps({
                "client_id": "file-id",
                "client_secret": "file-secret",
                "refresh_token": "working-file-token",
                "channel_id": creds.CHANNELS["astrotobby"]["id"],
            }), encoding="utf-8")
            credentials = {
                "client_id": "file-id",
                "client_secret": "file-secret",
                "refresh_token": "working-file-token",
                "source": "file:ASTRO_TOBBY.json",
                "channel_key": "astrotobby",
            }
            with patch.object(creds, "TOKEN_DIR", token_dir), patch.object(storage, "TOKEN_DIR", token_dir), patch.dict(os.environ, {}, clear=True), patch("urllib.request.urlopen", return_value=FakeResponse()):
                access = creds.refresh_access_token(credentials)
            self.assertEqual(access, "access-token")
            saved = json.loads((token_dir / "ASTRO_TOBBY.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["refresh_token"], "rotated-file-token")


if __name__ == "__main__":
    unittest.main(verbosity=2)
