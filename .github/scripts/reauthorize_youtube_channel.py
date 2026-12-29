#!/usr/bin/env python3
"""Exchange a one-time Google OAuth code and persist a verified channel token."""
import base64, json, os, sys, urllib.error, urllib.parse, urllib.request
from nacl.public import PublicKey, SealedBox

CHANNELS = {
    "astrotobby": ("Astro Tobby", "UCxndvpcFaVhN1bJxgWIjG_A", "YOUTUBE_OAUTH_ASTRO_TOBBY_JSON"),
    "digital_nomad": ("DIJITOL NOMAD", "UCE_cklDludc6nkU1_4K6JzA", "YOUTUBE_OAUTH_DIJITOL_NOMAD_JSON"),
}
def extract_authorization_code(value):
    """Accept either a bare OAuth code or the full localhost callback URL."""
    raw = value.strip()
    if not raw:
        raise SystemExit("Missing authorization code or callback URL.")
    if "://" in raw:
        parsed = urllib.parse.urlsplit(raw)
        if parsed.scheme != "http" or parsed.hostname not in ("localhost", "127.0.0.1"):
            raise SystemExit("Callback URL must use the Google http://localhost callback.")
        query = urllib.parse.parse_qs(parsed.query)
        if query.get("error"):
            raise SystemExit("Google callback returned an OAuth error; approve consent and retry.")
        values = query.get("code", [])
        if len(values) != 1 or not values[0].strip():
            raise SystemExit("Callback URL does not contain exactly one authorization code.")
        return values[0].strip()
    if raw.startswith("?") or raw.startswith("code="):
        query = urllib.parse.parse_qs(raw.lstrip("?"))
        values = query.get("code", [])
        if len(values) != 1 or not values[0].strip():
            raise SystemExit("Input does not contain exactly one authorization code.")
        return values[0].strip()
    return raw


def request(url, stage, method="GET", data=None, headers=None):
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    h = {"Accept":"application/json", **(headers or {})}
    if body: h["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            payload = {}
        error = str(payload.get("error") or payload.get("message") or "provider_error")[:120]
        description = "".join(
            ch for ch in str(payload.get("error_description", "")) if ch.isprintable()
        )[:240]
        suffix = f": {description}" if description else ""
        raise RuntimeError(f"{stage} failed (HTTP {e.code}; {error}){suffix}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"{stage} failed (network error: {type(e.reason).__name__}).") from None
    except Exception as e:
        raise RuntimeError(f"{stage} failed ({type(e).__name__}).") from None

def main():
    channel = os.environ.get("CHANNEL", "")
    if channel not in CHANNELS:
        raise SystemExit("Unknown channel selection.")
    label, expected_id, secret_name = CHANNELS[channel]
    client_id = os.environ.get("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET", "").strip()
    migration_token = os.environ.get("YOUTUBE_SECRETS_MIGRATION_TOKEN", "").strip()
    if not all((client_id, client_secret, migration_token)):
        raise SystemExit("Missing required Google OAuth or GitHub secret-management credentials.")

    # Validate BOTH authentication and Secrets: write permission before exchanging
    # Google's single-use code. Re-saving the exact same migration token is a
    # non-destructive write probe; this also catches read-only tokens before
    # they burn a fresh OAuth code.
    api = "https://api.github.com/repos/astrotobby/AI-GEMS"
    h = {"Authorization":"Bearer "+migration_token,"Accept":"application/vnd.github+json",
         "X-GitHub-Api-Version":"2022-11-28","User-Agent":"AI-GEMS-YouTube-OAuth-Reauth"}
    key = request(api+"/actions/secrets/public-key", "GitHub Actions secret access preflight", headers=h)
    encrypted_probe = SealedBox(PublicKey(base64.b64decode(key["key"]))).encrypt(migration_token.encode())
    probe_payload = {"encrypted_value":base64.b64encode(encrypted_probe).decode(),"key_id":key["key_id"]}
    probe_req = urllib.request.Request(api+"/actions/secrets/YOUTUBE_SECRETS_MIGRATION_TOKEN",
        data=json.dumps(probe_payload).encode(),
        headers={**h,"Content-Type":"application/json"},method="PUT")
    try:
        with urllib.request.urlopen(probe_req, timeout=40) as response:
            if response.status not in (201,204):
                raise RuntimeError("GitHub did not confirm secret-write preflight.")
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            payload = {}
        message = "".join(ch for ch in str(payload.get("message", "")) if ch.isprintable())[:200]
        detail = f": {message}" if message else ""
        raise SystemExit(f"GitHub Secrets: write preflight failed (HTTP {e.code}){detail}") from None

    # Only consume the one-time Google code after GitHub secret writes are proven.
    code = extract_authorization_code(os.environ.get("GOOGLE_AUTH_CODE", ""))
    token = request("https://oauth2.googleapis.com/token", "Google OAuth token exchange",
        method="POST", data={
            "code": code, "client_id": client_id, "client_secret": client_secret,
            "redirect_uri": "http://localhost", "grant_type": "authorization_code",
        })
    access = token.get("access_token")
    refresh = token.get("refresh_token")
    if not access or not refresh:
        raise SystemExit("Google did not return both access and refresh tokens. Re-authorize with consent.")
    info = request("https://oauth2.googleapis.com/tokeninfo?" + urllib.parse.urlencode({"access_token":access}), "Google OAuth token validation")
    scopes = set(str(info.get("scope","")).split())
    if "https://www.googleapis.com/auth/youtube" not in scopes and "https://www.googleapis.com/auth/youtube.force-ssl" not in scopes:
        raise SystemExit("The Google grant lacks full YouTube management scope.")
    identity = request("https://www.googleapis.com/youtube/v3/channels?part=id,snippet&mine=true",
        "YouTube channel ownership verification", headers={"Authorization":"Bearer "+access})
    matches = [x for x in identity.get("items",[]) if x.get("id")==expected_id]
    if not matches:
        raise SystemExit(f"Signed-in Google account does not own the configured {label} channel.")
    credentials = {
        "client_id":client_id, "client_secret":client_secret, "refresh_token":refresh,
        "channel":label, "channel_id":expected_id, "youtube_title":label,
    }
    encrypted=SealedBox(PublicKey(base64.b64decode(key["key"]))).encrypt(
        json.dumps(credentials,separators=(",",":"),sort_keys=True).encode())
    payload={"encrypted_value":base64.b64encode(encrypted).decode(),"key_id":key["key_id"]}
    req=urllib.request.Request(api+"/actions/secrets/"+secret_name,data=json.dumps(payload).encode(),
        headers={**h,"Content-Type":"application/json"},method="PUT")
    try:
        with urllib.request.urlopen(req,timeout=40) as r:
            if r.status not in (201,204): raise RuntimeError("GitHub did not confirm encrypted secret storage.")
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            payload = {}
        message = "".join(ch for ch in str(payload.get("message", "")) if ch.isprintable())[:200]
        detail = f": {message}" if message else ""
        raise SystemExit(f"GitHub Actions secret write failed (HTTP {e.code}){detail}") from None
    except Exception as e:
        raise SystemExit(f"Encrypted GitHub secret update failed ({type(e).__name__}).") from None
    print(f"REAUTHORIZED_AND_STORED channel={label} channel_id={expected_id} scope=YouTube-management")

if __name__=="__main__":
    try: main()
    except Exception as e:
        print(f"REAUTH_FAILED: {e}",file=sys.stderr)
        raise SystemExit(1)
