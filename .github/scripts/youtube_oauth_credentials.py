#!/usr/bin/env python3
"""Select a working YouTube OAuth credential set without logging secrets.

Durable per-channel JSON files are preferred, but a revoked durable refresh
token must not hide a still-valid legacy environment token for the same channel.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOKEN_DIR = ROOT / "whop-clipper" / "work" / "yt_tokens"
CHANNELS = {
    "astrotobby": {
        "title": "Astro Tobby",
        "id": "UCxndvpcFaVhN1bJxgWIjG_A",
        "file": "ASTRO_TOBBY.json",
        "slug": "ASTRO_TOBBY",
        "refresh_envs": (
            "YOUTUBE_REFRESH_TOKEN_ASTRO_TOBBY",
            "YOUTUBE_REFRESH_TOKEN",
        ),
    },
    "digital_nomad": {
        "title": "DIJITOL NOMAD",
        "id": "UCE_cklDludc6nkU1_4K6JzA",
        "file": "DIJITOL_NOMAD.json",
        "slug": "DIJITOL_NOMAD",
        "refresh_envs": (
            "YOUTUBE_REFRESH_TOKEN_DIJITOL_NOMAD",
            "REFRESHTOKEN_DIJITOLNOMAD",
            "YOUTUBE_REFRESH_TOKEN_DIGITAL_NOMAD",
            "YOUTUBE_REFRESH_TOKEN",
        ),
    },
}
CLIENT_ID_ENVS = ("YOUTUBE_CLIENT_ID", "CLIENT_ID", "YOUTUBECLIENT_ID")
CLIENT_SECRET_ENVS = ("YOUTUBE_CLIENT_SECRET", "CLIENT_SECRET", "YOUTUBECLIENT_SECRET", "YOUTUBECLIENT_SECTRET")


class CredentialError(RuntimeError):
    pass


def _strip(value: str | None) -> str:
    return str(value or "").strip()


def _client_pairs() -> list[tuple[str, str]]:
    ids = [_strip(os.environ.get(name)) for name in CLIENT_ID_ENVS]
    secrets = [_strip(os.environ.get(name)) for name in CLIENT_SECRET_ENVS]
    pairs: list[tuple[str, str]] = []
    for client_id in ids:
        if not client_id:
            continue
        if client_id.startswith("{"):
            try:
                payload = json.loads(client_id)
                nested = payload.get("installed") or payload.get("web") or payload
                cid = _strip(nested.get("client_id"))
                secret = _strip(nested.get("client_secret"))
                if cid and secret and (cid, secret) not in pairs:
                    pairs.append((cid, secret))
            except json.JSONDecodeError:
                pass
            continue
        for secret in secrets:
            if secret and (client_id, secret) not in pairs:
                pairs.append((client_id, secret))
    return pairs


def _file_credentials(channel: str) -> dict | None:
    spec = CHANNELS[channel]
    path = TOKEN_DIR / spec["file"]
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    client_id = _strip(raw.get("client_id"))
    client_secret = _strip(raw.get("client_secret"))
    refresh = _strip(raw.get("refresh_token"))
    if not (client_id and client_secret and refresh):
        return None
    if raw.get("channel_id") and raw.get("channel_id") != spec["id"]:
        raise CredentialError(f"OAuth credential file is assigned to the wrong YouTube channel for {spec['title']}")
    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh,
        "source": f"file:{spec['file']}",
    }


def _env_credentials(channel: str) -> list[dict]:
    spec = CHANNELS[channel]
    pairs = _client_pairs()
    found: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for env_name in spec["refresh_envs"]:
        refresh = _strip(os.environ.get(env_name))
        if not refresh:
            continue
        if refresh.startswith("{") or refresh.startswith("["):
            try:
                payload = json.loads(refresh)
            except json.JSONDecodeError:
                payload = None
            tokens = []
            if isinstance(payload, dict) and payload.get("refresh_token"):
                tokens.append((
                    _strip(payload.get("client_id")),
                    _strip(payload.get("client_secret")),
                    _strip(payload.get("refresh_token")),
                ))
            elif isinstance(payload, dict):
                for account in payload.get("accounts") or []:
                    if not isinstance(account, dict):
                        continue
                    label = _strip(account.get("channel") or account.get("name"))
                    if label and label.casefold() != spec["title"].casefold():
                        continue
                    tokens.append((
                        _strip(payload.get("client_id")),
                        _strip(payload.get("client_secret")),
                        _strip(account.get("refresh_token")),
                    ))
            for client_id, client_secret, token in tokens:
                if not token:
                    continue
                candidates = [(client_id, client_secret)] if client_id and client_secret else pairs
                for cid, secret in candidates:
                    key = (cid, secret, token)
                    if cid and secret and key not in seen:
                        seen.add(key)
                        found.append({
                            "client_id": cid,
                            "client_secret": secret,
                            "refresh_token": token,
                            "source": f"env:{env_name}",
                        })
            continue
        for cid, secret in pairs:
            key = (cid, secret, refresh)
            if key not in seen:
                seen.add(key)
                found.append({
                    "client_id": cid,
                    "client_secret": secret,
                    "refresh_token": refresh,
                    "source": f"env:{env_name}",
                })
    return found


def candidate_credentials(channel: str) -> list[dict]:
    if channel not in CHANNELS:
        raise CredentialError(f"Unknown YouTube channel key: {channel}")
    ordered: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    file_creds = _file_credentials(channel)
    if file_creds:
        file_creds["channel_key"] = channel
        ordered.append(file_creds)
        seen.add((file_creds["client_id"], file_creds["client_secret"], file_creds["refresh_token"]))
    for item in _env_credentials(channel):
        key = (item["client_id"], item["client_secret"], item["refresh_token"])
        if key not in seen:
            seen.add(key)
            item["channel_key"] = channel
            ordered.append(item)
    return ordered


def _channel_key_for_credentials(credentials: dict) -> str | None:
    channel_key = _strip(credentials.get("channel_key"))
    if channel_key in CHANNELS:
        return channel_key
    source = _strip(credentials.get("source"))
    if source.startswith("file:"):
        filename = source.split(":", 1)[1]
        for key, spec in CHANNELS.items():
            if spec["file"] == filename:
                return key
    refresh = _strip(credentials.get("refresh_token"))
    client_id = _strip(credentials.get("client_id"))
    for key, spec in CHANNELS.items():
        path = TOKEN_DIR / spec["file"]
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if _strip(raw.get("refresh_token")) == refresh and (
            not client_id or _strip(raw.get("client_id")) == client_id
        ):
            return key
    channel_id = _strip(credentials.get("channel_id"))
    for key, spec in CHANNELS.items():
        if channel_id and channel_id == spec["id"]:
            return key
    return None


def _persist_rotated_credentials(credentials: dict) -> None:
    channel = _channel_key_for_credentials(credentials)
    if not channel:
        return
    persist_working_file(channel, credentials)
    try:
        from youtube_oauth_secret_storage import persist_rotated_token
        persist_rotated_token(CHANNELS[channel]["slug"], credentials)
    except Exception as exc:
        print(
            "::warning::Rotated YouTube refresh token for "
            + CHANNELS[channel]["title"]
            + " was kept locally ("
            + type(exc).__name__
            + ")."
        )


def refresh_access_token(credentials: dict) -> str:
    body = urllib.parse.urlencode({
        "client_id": credentials["client_id"],
        "client_secret": credentials["client_secret"],
        "refresh_token": credentials["refresh_token"],
        "grant_type": "refresh_token",
    }).encode()
    request = urllib.request.Request("https://oauth2.googleapis.com/token", data=body)
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:240]
        raise CredentialError(f"YouTube token refresh failed: {detail}") from None
    except urllib.error.URLError as exc:
        raise CredentialError(f"YouTube token refresh connection failed ({type(exc.reason).__name__})") from None
    access = _strip(payload.get("access_token"))
    if not access:
        raise CredentialError("Google token refresh returned no access token")
    rotated = _strip(payload.get("refresh_token"))
    if rotated and rotated != _strip(credentials.get("refresh_token")):
        credentials["refresh_token"] = rotated
        _persist_rotated_credentials(credentials)
    return access


def select_working_credentials(channel: str, refresher=refresh_access_token) -> dict:
    """Return the first credential set Google still accepts for this channel."""
    spec = CHANNELS[channel]
    candidates = candidate_credentials(channel)
    if not candidates:
        raise CredentialError(
            f"No YouTube OAuth credentials are configured for {spec['title']}. "
            "Restore YOUTUBE_OAUTH_*_JSON or the channel refresh-token secrets."
        )
    failures: list[str] = []
    for item in candidates:
        try:
            access = refresher(item)
        except CredentialError as exc:
            failures.append(f"{item['source']}: {exc}")
            continue
        selected = dict(item)
        selected["access_token"] = access
        return selected
    raise CredentialError(
        f"All configured YouTube refresh tokens for {spec['title']} were rejected. "
        "Re-authorize this channel with Actions > Re-authorize a YouTube channel securely "
        "or YouTube auth, then store the new refresh token. "
        + " | ".join(failures[:4])
    )


def persist_working_file(channel: str, credentials: dict) -> Path:
    spec = CHANNELS[channel]
    TOKEN_DIR.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        TOKEN_DIR.chmod(0o700)
    path = TOKEN_DIR / spec["file"]
    payload = {
        "client_id": credentials["client_id"],
        "client_secret": credentials["client_secret"],
        "refresh_token": credentials["refresh_token"],
        "channel": spec["title"],
        "channel_id": spec["id"],
        "youtube_title": spec["title"],
    }
    path.write_text(json.dumps(payload, separators=(",", ":"), sort_keys=True), encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o600)
    return path
