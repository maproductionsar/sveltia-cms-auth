"""Connect your TikTok account - run once on the Mac (and again if TikTok ever asks you to sign in again).

    .venv/bin/python mac/tiktok_auth.py

Needs TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET in .env, and this redirect URI registered in your TikTok app's
Login Kit settings:  http://127.0.0.1:8723/callback/
Opens your browser; you log in to TikTok and approve. The sign-in is saved straight into .env (never printed).
Follows TikTok's Login Kit for Desktop: PKCE with a hex-encoded SHA256 code challenge.
"""

import hashlib
import http.server
import json
import secrets
import string
import sys
import time
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

ENV = Path(__file__).resolve().parent.parent / ".env"
PORT = 8723
REDIRECT = f"http://127.0.0.1:{PORT}/callback/"
SCOPES = "user.info.basic,video.upload"


def read_env() -> dict:
    out = {}
    if ENV.exists():
        for line in ENV.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, _, v = line.partition("=")
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def write_env(values: dict) -> None:
    lines = ENV.read_text().splitlines() if ENV.exists() else []
    for key, value in values.items():
        for i, line in enumerate(lines):
            if line.split("=", 1)[0].strip() == key:
                lines[i] = f"{key}={value}"
                break
        else:
            lines.append(f"{key}={value}")
    ENV.write_text("\n".join(lines) + "\n")


def pkce_pair() -> tuple[str, str]:
    alphabet = string.ascii_letters + string.digits + "-._~"
    verifier = "".join(secrets.choice(alphabet) for _ in range(64))  # 43-128 chars of unreserved characters
    challenge = hashlib.sha256(verifier.encode()).hexdigest()  # TikTok desktop: hex-encoded SHA256
    return verifier, challenge


def main() -> None:
    env = read_env()
    key, secret = env.get("TIKTOK_CLIENT_KEY"), env.get("TIKTOK_CLIENT_SECRET")
    if not key or not secret:
        sys.exit(f"Put TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET in {ENV} first, then run this again.")
    state = secrets.token_urlsafe(24)
    verifier, challenge = pkce_pair()
    result: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            u = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(u.query)
            if not u.path.startswith("/callback") or q.get("state", [""])[0] != state:
                self.send_response(400)
                self.end_headers()
                return
            result["code"] = q.get("code", [None])[0]
            result["error"] = q.get("error_description", q.get("error", [None]))[0]
            result["scopes"] = q.get("scopes", [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            msg = "Done - you can close this tab." if result["code"] else f"Failed: {result['error']}"
            self.wfile.write(f"<h2 style='font-family:system-ui'>{msg}</h2>".encode())

        def log_message(self, *args):
            pass

    try:
        server = http.server.HTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        sys.exit(f"Port {PORT} is busy - close whatever is using it and try again.")
    url = "https://www.tiktok.com/v2/auth/authorize/?" + urllib.parse.urlencode({
        "client_key": key, "response_type": "code", "scope": SCOPES, "redirect_uri": REDIRECT,
        "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})
    print("Opening your browser. Log in to the TikTok account you want clips sent to, then approve.")
    print(f"If nothing opens, paste this into your browser:\n{url}\n")
    webbrowser.open(url)
    while "code" not in result:
        server.handle_request()
    if not result["code"]:
        sys.exit(f"TikTok said: {result['error']}")
    if "video.upload" not in (result.get("scopes") or ""):
        print("Warning: TikTok didn't grant video.upload - check the Content Posting API is added to your app.")

    data = urllib.parse.urlencode({
        "client_key": key, "client_secret": secret, "code": result["code"], "grant_type": "authorization_code",
        "redirect_uri": REDIRECT, "code_verifier": verifier}).encode()
    req = urllib.request.Request("https://open.tiktokapis.com/v2/oauth/token/", data=data,
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            tokens = json.load(r)
    except urllib.error.HTTPError as exc:
        sys.exit(f"Token exchange failed: {exc.read().decode()[:300]}")
    if "refresh_token" not in tokens:
        sys.exit(f"TikTok returned no refresh token: {tokens.get('error_description') or tokens.get('error')}")
    write_env({"TIKTOK_REFRESH_TOKEN": tokens["refresh_token"], "TIKTOK_OPEN_ID": tokens.get("open_id", ""),
               "TIKTOK_TOKEN_SAVED_AT": str(time.time())})
    print(f"Saved your TikTok sign-in to {ENV}. Run ./mac/install.sh to restart StreamClipper.")


if __name__ == "__main__":
    main()
