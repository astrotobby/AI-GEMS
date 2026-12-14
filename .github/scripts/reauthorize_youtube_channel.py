#!/usr/bin/env python3
"""Exchange a one-time Google OAuth code and persist a verified channel token."""
import base64, json, os, sys, urllib.parse, urllib.request
from nacl.public import PublicKey, SealedBox

CHANNELS = {
    "astrotobby": ("Astro Tobby", "UCxndvpcFaVhN1bJxgWIjG_A", "YOUTUBE_OAUTH_ASTRO_TOBBY_JSON"),
    "digital_nomad": ("DIJITOL NOMAD", "UCE_cklDludc6nkU1_4K6JzA", "YOUTUBE_OAUTH_DIJITOL_NOMAD_JSON"),
}
def request(url, method="GET", data=None, headers=None):
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    h = {"Accept":"application/json", **(headers or {})}
    if body: h["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except Exception as e:
        # Never print the authorization code, tokens, or provider response body.
        raise RuntimeError(f"OAuth/API request failed ({type(e).__name__}).") from None

def main():
    channel = os.environ["CHANNEL"]
    label, expected_id, secret_name = CHANNELS[channel]
    code = os.environ["GOOGLE_AUTH_CODE"].strip()
    client_id = os.environ["YOUTUBE_CLIENT_ID"].strip()
    client_secret = os.environ["YOUTUBE_CLIENT_SECRET"].strip()
    migration_token = os.environ["YOUTUBE_SECRETS_MIGRATION_TOKEN"].strip()
    if not all((code, client_id, client_secret, migration_token)):
        raise SystemExit("Missing auth code or required GitHub OAuth secrets.")
    token = request("https://oauth2.googleapis.com/token", "POST", {
        "code": code, "client_id": client_id, "client_secret": client_secret,
        "redirect_uri": "http://localhost", "grant_type": "authorization_code",
    })
    access = token.get("access_token")
    refresh = token.get("refresh_token")
    if not access or not refresh:
        raise SystemExit("Google did not return both access and refresh tokens. Re-authorize with consent.")
    info = request("https://oauth2.googleapis.com/tokeninfo?" + urllib.parse.urlencode({"access_token":access}))
    scopes = set(str(info.get("scope","")).split())
    if "https://www.googleapis.com/auth/youtube" not in scopes and "https://www.googleapis.com/auth/youtube.force-ssl" not in scopes:
        raise SystemExit("The Google grant lacks full YouTube management scope.")
    identity = request("https://www.googleapis.com/youtube/v3/channels?part=id,snippet&mine=true",
        headers={"Authorization":"Bearer "+access})
    matches = [x for x in identity.get("items",[]) if x.get("id")==expected_id]
    if not matches:
        raise SystemExit(f"Signed-in Google account does not own the configured {label} channel.")
    credentials = {
        "client_id":client_id, "client_secret":client_secret, "refresh_token":refresh,
        "channel":label, "channel_id":expected_id, "youtube_title":label,
    }
    api="https://api.github.com/repos/astrotobby/AI-GEMS"
    h={"Authorization":"Bearer "+migration_token,"Accept":"application/vnd.github+json",
       "X-GitHub-Api-Version":"2022-11-28","User-Agent":"AI-GEMS-YouTube-OAuth-Reauth"}
    key=request(api+"/actions/secrets/public-key",headers=h)
    encrypted=SealedBox(PublicKey(base64.b64decode(key["key"]))).encrypt(
        json.dumps(credentials,separators=(",",":"),sort_keys=True).encode())
    payload={"encrypted_value":base64.b64encode(encrypted).decode(),"key_id":key["key_id"]}
    req=urllib.request.Request(api+"/actions/secrets/"+secret_name,data=json.dumps(payload).encode(),
        headers={**h,"Content-Type":"application/json"},method="PUT")
    try:
        with urllib.request.urlopen(req,timeout=40) as r:
            if r.status not in (201,204): raise RuntimeError("GitHub did not confirm encrypted secret storage.")
    except Exception as e:
        raise SystemExit(f"Encrypted GitHub secret update failed ({type(e).__name__}).") from None
    print(f"REAUTHORIZED_AND_STORED channel={label} channel_id={expected_id} scope=YouTube-management")

if __name__=="__main__":
    try: main()
    except Exception as e:
        print(f"REAUTH_FAILED: {e}",file=sys.stderr)
        raise SystemExit(1)
