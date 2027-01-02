"""One-time helper to generate YOUTUBE_REFRESH_TOKEN for full YouTube API access."""

from __future__ import annotations

import json
import sys
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

import requests

SCOPES = "https://www.googleapis.com/auth/youtube"
REDIRECT_PORT = 8765
REDIRECT_URI = f"http://localhost:{REDIRECT_PORT}/callback"


def main() -> int:
    print("=== YouTube OAuth Refresh Token Generator ===")
    client_id = input("Enter YOUTUBE_CLIENT_ID: ").strip()
    client_secret = input("Enter YOUTUBE_CLIENT_SECRET: ").strip()
    if not client_id or not client_secret:
        print("Error: Client ID and Client Secret are required.", file=sys.stderr)
        return 1

    auth_params = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "redirect_uri": REDIRECT_URI,
            "response_type": "code",
            "scope": SCOPES,
            "access_type": "offline",
            "prompt": "consent",
        }
    )
    auth_url = f"https://accounts.google.com/o/oauth2/v2/auth?{auth_params}"
    code_holder: dict[str, str | None] = {"code": None}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            code_holder["code"] = (qs.get("code") or [None])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<h2>Authorization complete! You can return to your terminal.</h2>")

        def log_message(self, *_args: object) -> None:
            return

    print("\n1) Open this URL in your browser and allow YouTube access:\n")
    print(auth_url)
    print("\nWaiting for browser redirect on", REDIRECT_URI, "(or paste the full redirected URL if on Termux/phone):")

    try:
        webbrowser.open(auth_url)
    except Exception:
        pass

    try:
        server = HTTPServer(("127.0.0.1", REDIRECT_PORT), Handler)
        server.timeout = 120
        server.handle_request()
        server.server_close()
    except OSError:
        pass

    code = code_holder["code"]
    if not code:
        pasted = input("Paste the full URL (or ?code=... value) after login: ").strip()
        if "code=" in pasted:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(pasted).query)
            code = (qs.get("code") or [pasted])[0]
        else:
            code = pasted

    resp = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": REDIRECT_URI,
            "grant_type": "authorization_code",
        },
        timeout=20,
    )
    data = resp.json()
    if not resp.ok or not data.get("refresh_token"):
        print("Failed to exchange token:", json.dumps(data, indent=2), file=sys.stderr)
        return 1

    print("\nSUCCESS! Add these 3 secrets to GitHub Settings -> Secrets and variables -> Actions:\n")
    print(f"YOUTUBE_CLIENT_ID     = {client_id}")
    print(f"YOUTUBE_CLIENT_SECRET = {client_secret}")
    print(f"YOUTUBE_REFRESH_TOKEN = {data['refresh_token']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
