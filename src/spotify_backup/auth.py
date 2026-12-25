"""Authorization Code + PKCE login through the browser."""

import base64
import hashlib
import html
import http.server
import secrets
import threading
import urllib.parse
import webbrowser
from typing import Any

from .api import SpotifyError, Tokens, request_token

AUTHORIZE_URL = "https://accounts.spotify.com/authorize"
PORT = 8888
REDIRECT_URI = f"http://127.0.0.1:{PORT}/callback"
LOGIN_TIMEOUT = 300

BACKUP_SCOPES = "user-library-read playlist-read-private playlist-read-collaborative"
RESTORE_SCOPES = "user-library-modify playlist-modify-public playlist-modify-private"


def login(client_id: str, scopes: str) -> Tokens:
    """Ask for permission in the browser. Nothing is stored; that is up to the caller."""
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    state = secrets.token_urlsafe(16)
    query = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
        "scope": scopes,
        "state": state,
        "code_challenge_method": "S256",
        "code_challenge": challenge.rstrip(b"=").decode(),
        "show_dialog": "true",  # always show which account is signed in
    }
    url = f"{AUTHORIZE_URL}?{urllib.parse.urlencode(query)}"
    code = _wait_for_code(url, state)
    reply = request_token(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "client_id": client_id,
            "code_verifier": verifier,
        }
    )
    missing = set(scopes.split()) - set(reply.get("scope", "").split())
    if missing:
        raise SpotifyError(f"Spotify did not grant: {', '.join(sorted(missing))}")
    return Tokens(client_id, reply["refresh_token"], reply["access_token"])


def _wait_for_code(url: str, state: str) -> str:
    result: dict[str, Any] = {}
    done = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        timeout = 10

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            query = dict(urllib.parse.parse_qsl(parsed.query))
            if parsed.path != "/callback" or query.get("state") != state:
                self.send_error(404)
                return
            result.update(query)
            message = (
                "Done. You can close this tab and go back to the terminal."
                if "code" in query
                else f"Login failed: {query.get('error', 'unknown error')}"
            )
            body = f"<!doctype html><title>spotify-backup</title><p>{html.escape(message)}"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())
            done.set()

        def log_message(self, *args: Any) -> None:
            pass  # the request line contains the authorization code

    try:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError as error:
        raise SpotifyError(f"Port {PORT} is in use, so login cannot start: {error}") from error
    with server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(f"Opening Spotify in your browser. If nothing opens, visit:\n{url}\n")
        webbrowser.open(url)
        finished = done.wait(LOGIN_TIMEOUT)
        server.shutdown()
    if not finished:
        raise SpotifyError("Timed out waiting for the Spotify login")
    if "code" not in result:
        raise SpotifyError(f"Spotify login failed: {result.get('error', 'unknown error')}")
    return result["code"]
