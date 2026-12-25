"""Copy a snapshot into another Spotify account. Only ever adds; never deletes a library item."""

import html
import json
from collections.abc import Callable
from itertools import batched
from pathlib import Path
from typing import Any

from .api import ApiError, Spotify
from .config import write_json_atomic

LIBRARY_BATCH = 40  # PUT /me/library
PLAYLIST_BATCH = 100  # POST /playlists/{id}/items


def restorable(items: list[dict[str, Any]]) -> list[str]:
    """URIs the API can add. Local files and songs Spotify has removed cannot be restored."""
    return [
        item["uri"]
        for item in items
        if (item["uri"] or "").startswith(("spotify:track:", "spotify:episode:"))
    ]


def describe(manifest: dict[str, Any], library: dict[str, Any]) -> str:
    lines = [
        f"Snapshot from {manifest['created_at']}, account {manifest['account']['display_name']} "
        f"({manifest['account']['id']})",
        f"  Liked songs:  {len(library['liked_songs'])}",
        f"  Saved albums: {len(library['saved_albums'])}",
        f"  Playlists:    {len(library['playlists'])}",
    ]
    for playlist in library["playlists"]:
        total, usable = len(playlist["items"]), len(restorable(playlist["items"]))
        skipped = f", {total - usable} cannot be restored" if usable < total else ""
        lines.append(f"    {playlist['name']}: {total} items{skipped}")
    lines.append(f"  Playlists to follow: {len(library['followed_playlists'])}")
    for playlist in library["followed_playlists"]:
        lines.append(f"    {playlist['name']} (by {playlist['owner_name']})")
    lines.append("Spotify sets new 'date added' values; the originals stay in the snapshot.")
    return "\n".join(lines)


def restore(
    spotify: Spotify,
    library: dict[str, Any],
    progress_file: Path,
    log: Callable[[str], None] = print,
) -> list[str]:
    """Write the snapshot to the account and return the URIs Spotify rejected.

    Progress is saved so that running it again continues instead of creating duplicates.
    """
    progress: dict[str, Any] = {"library": False, "created": {}, "done": [], "followed": False}
    if progress_file.exists():
        progress = json.loads(progress_file.read_text())
    rejected: list[str] = []

    if not progress["library"]:
        # Oldest first, so that the new account ends up in roughly the same order.
        for name in ("liked_songs", "saved_albums"):
            uris = [item["uri"] for item in reversed(library[name]) if item["uri"]]
            for batch in batched(uris, LIBRARY_BATCH, strict=False):
                rejected += _add(
                    list(batch),
                    lambda uris: spotify.call("PUT", "/me/library", {"uris": ",".join(uris)}),
                )
            log(f"{name.replace('_', ' ').capitalize()}: {len(uris)} sent")
        progress["library"] = True
        write_json_atomic(progress_file, progress)

    # New playlists appear at the top, so create the last one first.
    for playlist in reversed(library["playlists"]):
        source = playlist["uri"]
        if source in progress["done"]:
            continue
        if source not in progress["created"]:
            progress["created"][source] = _create_playlist(spotify, playlist)
            write_json_atomic(progress_file, progress)
        path = f"/playlists/{progress['created'][source]}/items"
        # Clear what an interrupted run may have added to this new playlist.
        spotify.call("PUT", path, body={"uris": []})
        uris = restorable(playlist["items"])
        for batch in batched(uris, PLAYLIST_BATCH, strict=False):
            rejected += _add(
                list(batch), lambda uris, path=path: spotify.call("POST", path, body={"uris": uris})
            )
        progress["done"].append(source)
        write_json_atomic(progress_file, progress)
        log(f"Playlist {playlist['name']}: {len(uris)} sent")

    if not progress["followed"]:
        # Last, so that a playlist that is now private or gone cannot hold up anything else.
        uris = [playlist["uri"] for playlist in reversed(library["followed_playlists"])]
        for batch in batched(uris, LIBRARY_BATCH, strict=False):
            rejected += _add(
                list(batch),
                lambda uris: spotify.call("PUT", "/me/library", {"uris": ",".join(uris)}),
                skip=(400, 403, 404),
            )
        progress["followed"] = True
        write_json_atomic(progress_file, progress)
        log(f"Followed playlists: {len(uris)} sent")
    return rejected


def _create_playlist(spotify: Spotify, playlist: dict[str, Any]) -> str:
    collaborative = playlist["collaborative"]
    body = {
        "name": playlist["name"],
        # Spotify requires collaborative playlists to be non-public.
        "public": bool(playlist["public"]) and not collaborative,
        "collaborative": collaborative,
    }
    if playlist["description"]:
        # Spotify returns descriptions HTML-escaped but expects plain text.
        body["description"] = html.unescape(playlist["description"])
    return spotify.call("POST", "/me/playlists", body=body)["id"]


def _add(
    uris: list[str], send: Callable[[list[str]], Any], skip: tuple[int, ...] = (400, 404)
) -> list[str]:
    """Send a batch. If Spotify rejects it, split it to find and skip only the bad URIs."""
    try:
        send(uris)
        return []
    except ApiError as error:
        if error.status not in skip:
            raise
        if len(uris) == 1:
            return uris
        middle = len(uris) // 2
        return _add(uris[:middle], send, skip) + _add(uris[middle:], send, skip)
