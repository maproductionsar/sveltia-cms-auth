"""Get a YouTube refresh token and save it into .env - run once on the Mac.

    .venv/bin/python mac/youtube_auth.py

Needs YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET in .env first (OAuth client of type "Desktop app").
Opens your browser, you pick the channel's Google account and click Allow, and the token is written
straight into .env. It is never printed.
"""

import http.server
import json
import secrets
import sys
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

ENV = Path(__file__).resolve().parent.parent / ".env"
SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]


def read_env() -> dict:
    out = {}
    if ENV.exists():
        for line in ENV.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, _, v = line.partition("=")
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def write_env_value(key: str, value: str) -> None:
    lines = ENV.read_text().splitlines() if ENV.exists() else []
    for i, line in enumerate(lines):
        if line.split("=", 1)[0].strip() == key:
            lines[i] = f"{key}={value}"
            break
    else:
        lines.append(f"{key}={value}")
    ENV.write_text("\n".join(lines) + "\n")


def main() -> None:
    env = read_env()
    client_id, client_secret = env.get("YOUTUBE_CLIENT_ID"), env.get("YOUTUBE_CLIENT_SECRET")
    if not client_id or not client_secret:
        sys.exit(f"Put YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET in {ENV} first, then run this again.")

    state = secrets.token_urlsafe(16)
    result: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [""])[0] != state:
                self.send_response(400)
                self.end_headers()
                return
            result["code"] = q.get("code", [None])[0]
            result["error"] = q.get("error", [None])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            msg = "Done - you can close this tab." if result["code"] else f"Failed: {result['error']}"
            self.wfile.write(f"<h2 style='font-family:system-ui'>{msg}</h2>".encode())

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    redirect = f"http://127.0.0.1:{server.server_port}"
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect, "response_type": "code",
        "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent", "state": state,
    })
    print("Opening your browser. Choose the Google account that owns the channel, then click Allow.")
    print(f"If nothing opens, paste this into your browser:\n{url}\n")
    webbrowser.open(url)
    while "code" not in result:
        server.handle_request()
    if not result["code"]:
        sys.exit(f"Google said: {result['error']}")

    data = urllib.parse.urlencode({
        "code": result["code"], "client_id": client_id, "client_secret": client_secret,
        "redirect_uri": redirect, "grant_type": "authorization_code",
    }).encode()
    try:
        with urllib.request.urlopen("https://oauth2.googleapis.com/token", data=data, timeout=30) as r:
            tokens = json.load(r)
    except urllib.error.HTTPError as exc:
        sys.exit(f"Token exchange failed: {exc.read().decode()[:300]}")
    if "refresh_token" not in tokens:
        sys.exit("Google returned no refresh token. Remove the app's access at "
                 "https://myaccount.google.com/permissions and run this again.")
    write_env_value("YOUTUBE_REFRESH_TOKEN", tokens["refresh_token"])
    print(f"Saved YOUTUBE_REFRESH_TOKEN to {ENV}. Run ./mac/install.sh to restart StreamClipper.")


if __name__ == "__main__":
    main()
