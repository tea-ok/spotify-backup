"""An in-memory stand-in for the parts of the Spotify API that this project uses."""

import http.server
import json
import re
import threading
import urllib.parse
from typing import Any


def track(n: int, **extra: Any) -> dict[str, Any]:
    return {
        "uri": f"spotify:track:{n}",
        "type": "track",
        "name": f"Söng {n}",
        "artists": [{"name": "A", "uri": "spotify:artist:a"}, {"name": "B", "uri": None}],
        "album": {"name": "Album", "uri": "spotify:album:x"},
        "duration_ms": 1000,
        "external_ids": {"isrc": f"ISRC{n}"},
        **extra,
    }


def playlist(id: str, owner: str, owner_name: str = "Sam", **extra: Any) -> dict[str, Any]:
    return {
        "id": id,
        "uri": f"spotify:playlist:{id}",
        "name": f"List {id}",
        "description": "Rock &amp; roll",
        "public": True,
        "collaborative": False,
        "owner": {"id": owner, "display_name": owner_name},
        "snapshot_id": "s1",
        "external_urls": {"spotify": f"https://open.spotify.com/playlist/{id}"},
        **extra,
    }


class FakeSpotify:
    def __init__(self) -> None:
        self.liked = [{"added_at": "2026-01-01T00:00:00Z", "track": track(n)} for n in range(120)]
        self.albums = [
            {
                "added_at": "2026-01-01T00:00:00Z",
                "album": {
                    "uri": "spotify:album:1",
                    "name": "One",
                    "artists": [],
                    "release_date": "2020",
                    "total_tracks": 9,
                },
            }
        ]
        self.playlists: list[Any] = [
            playlist("mine", "me"),
            playlist("other-sam", "impostor"),
            playlist("friend", "friend", "Friend"),
            None,
        ]
        self.playlist_items = {"mine": [{"added_at": None, "item": track(n)} for n in range(230)]}
        self.access_token = "access-0"
        self.refreshes = 0
        self.faults: list[tuple[int, dict[str, str], Any]] = []  # returned before real replies
        self.requests: list[tuple[str, str]] = []
        self.saved: list[str] = []
        self.created: list[dict[str, Any]] = []
        self.contents: dict[str, list[str]] = {}
        self.bad_uris: set[str] = set()
        self.bad_status = 400
        self.on_request = lambda method, path: None

    def __enter__(self) -> FakeSpotify:
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def handle_any(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                status, headers, payload = fake.reply(
                    self.command, self.path, self.headers, self.rfile.read(length)
                )
                data = b"" if payload is None else json.dumps(payload).encode()
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_PUT = do_POST = handle_any

            def log_message(self, *args: Any) -> None:
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        return self

    def __exit__(self, *args: Any) -> None:
        self.server.shutdown()
        self.server.server_close()

    def reply(self, method: str, target: str, headers: Any, raw: bytes) -> tuple[int, dict, Any]:
        url = urllib.parse.urlsplit(target)
        query = dict(urllib.parse.parse_qsl(url.query))
        path = url.path
        self.requests.append((method, path))
        self.on_request(method, path)
        if self.faults:
            return self.faults.pop(0)
        if path == "/token":
            self.refreshes += 1
            self.access_token = f"access-{self.refreshes}"
            return 200, {}, {"access_token": self.access_token, "refresh_token": "rotated"}
        if headers["Authorization"] != f"Bearer {self.access_token}":
            return 401, {}, {"error": {"status": 401, "message": "expired"}}
        body = json.loads(raw) if raw else {}
        if method == "GET":
            return 200, {}, self.get(path, query)
        return self.write(method, path, query, body)

    def get(self, path: str, query: dict[str, str]) -> Any:
        if path == "/me":
            return {"id": "me", "display_name": "Sam"}
        if match := re.fullmatch(r"/playlists/(.+)/items", path):
            items: list[Any] = self.playlist_items[match[1]]
        else:
            items = {
                "/me/tracks": self.liked,
                "/me/albums": self.albums,
                "/me/playlists": self.playlists,
            }[path]
        offset, limit = int(query["offset"]), int(query["limit"])
        assert limit <= (100 if path.startswith("/playlists") else 50)
        return {"items": items[offset : offset + limit], "total": len(items)}

    def write(self, method: str, path: str, query: dict, body: dict) -> tuple[int, dict, Any]:
        uris = query["uris"].split(",") if "uris" in query else body.get("uris", [])
        if self.bad_uris & set(uris):
            return self.bad_status, {}, {"error": {"status": self.bad_status, "message": "Bad"}}
        if (method, path) == ("PUT", "/me/library"):
            assert 0 < len(uris) <= 40
            self.saved += uris
            return 200, {}, None
        if (method, path) == ("POST", "/me/playlists"):
            self.created.append(body)
            return 201, {}, {"id": f"new{len(self.created)}"}
        id = re.fullmatch(r"/playlists/(.+)/items", path)[1]
        assert len(uris) <= 100
        self.contents[id] = uris if method == "PUT" else self.contents[id] + uris
        return 201, {}, {"snapshot_id": "x"}
