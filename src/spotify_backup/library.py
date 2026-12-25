"""Read the library from Spotify and reduce it to the fields worth keeping."""

from collections.abc import Callable, Collection
from typing import Any

from .api import Spotify, SpotifyError


def fetch_library(
    spotify: Spotify,
    me: dict[str, Any],
    extra_playlist_ids: Collection[str] = (),
    log: Callable[[str], None] = print,
) -> dict[str, Any]:
    liked = [
        {"added_at": entry["added_at"], **_track(entry["track"])}
        for entry in spotify.fetch_all("/me/tracks", 50, key=lambda e: e["track"]["uri"])
    ]
    liked.sort(key=lambda song: song["added_at"], reverse=True)
    log(f"Liked songs: {len(liked)}")
    albums = [
        {"added_at": entry["added_at"], **_album(entry["album"])}
        for entry in spotify.fetch_all("/me/albums", 50, key=lambda e: e["album"]["uri"])
    ]
    albums.sort(key=lambda album: album["added_at"], reverse=True)
    log(f"Saved albums: {len(albums)}")
    playlists, followed, same_name = _fetch_playlists(spotify, me, extra_playlist_ids, log)
    log(f"Playlists: {len(playlists)}, with {sum(len(p['items']) for p in playlists)} items")
    log(f"Followed playlists: {len(followed)}")
    return {
        "liked_songs": liked,
        "saved_albums": albums,
        "playlists": playlists,
        "followed_playlists": followed,
        "same_name_playlists": same_name,
    }


def _fetch_playlists(
    spotify: Spotify, me: dict[str, Any], extra_ids: Collection[str], log: Callable[[str], None]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (owned playlists with items, followed playlists, followed ones sharing my name).

    Owned playlists that change during the backup are fetched again.
    """
    items: dict[str, tuple[str, list[dict[str, Any]]]] = {}
    for _ in range(4):
        # Entries can be null, which must not count as duplicates of each other.
        everything = spotify.fetch_all(
            "/me/playlists", 50, key=lambda p: p["id"] if p else object()
        )
        listed = [p for p in everything if p]
        chosen = [p for p in listed if p["owner"]["id"] == me["id"] or p["id"] in extra_ids]
        changed = [p for p in chosen if items.get(p["id"], ("",))[0] != p["snapshot_id"]]
        if not changed:
            break
        for p in changed:
            entries = spotify.fetch_all(
                f"/playlists/{p['id']}/items", 100, additional_types="track,episode"
            )
            items[p["id"]] = (
                p["snapshot_id"],
                [_playlist_item(n, entry) for n, entry in enumerate(entries, 1)],
            )
    else:
        raise SpotifyError("Playlists kept changing while they were being backed up")

    missing = set(extra_ids) - {p["id"] for p in chosen}
    if missing:
        raise SpotifyError(f"Extra playlists not found in the library: {', '.join(missing)}")
    if len(listed) < len(everything):
        log(f"Playlists Spotify returned no details for: {len(everything) - len(listed)}")
    followed = [p for p in listed if p not in chosen]
    my_name = _name(me)
    same_name = [_playlist(p) for p in followed if my_name and _name(p["owner"]) == my_name]
    return (
        [{**_playlist(p), "items": items[p["id"]][1]} for p in chosen],
        [_followed(p) for p in followed],
        same_name,
    )


def _name(user: dict[str, Any]) -> str:
    return (user.get("display_name") or "").strip().casefold()


def _playlist(p: dict[str, Any]) -> dict[str, Any]:
    return {
        "uri": p["uri"],
        "name": p["name"],
        "description": p.get("description"),
        "public": p.get("public"),
        "collaborative": p["collaborative"],
        "owner_id": p["owner"]["id"],
        "owner_name": p["owner"].get("display_name"),
        "snapshot_id": p["snapshot_id"],
    }


def _followed(p: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": p["name"],
        "owner_name": p["owner"].get("display_name"),
        "url": (p.get("external_urls") or {}).get("spotify"),
        "uri": p["uri"],
        "owner_id": p["owner"]["id"],
        "description": p.get("description"),
    }


def _playlist_item(position: int, entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "position": position,
        "added_at": entry.get("added_at"),
        "added_by": (entry.get("added_by") or {}).get("id"),
        "is_local": entry.get("is_local", False),
        **_track(entry["item"]),
    }


def _track(item: dict[str, Any] | None) -> dict[str, Any]:
    """Describe a track or podcast episode. Spotify returns null for ones it has removed."""
    item = item or {}
    album = item.get("album") or item.get("show") or {}
    return {
        "uri": item.get("uri"),
        "type": item.get("type"),
        "name": item.get("name"),
        "artists": _artists(item),
        "album": album.get("name"),
        "album_uri": album.get("uri"),
        "duration_ms": item.get("duration_ms"),
        "isrc": (item.get("external_ids") or {}).get("isrc"),
    }


def _album(album: dict[str, Any]) -> dict[str, Any]:
    return {
        "uri": album["uri"],
        "name": album["name"],
        "artists": _artists(album),
        "release_date": album.get("release_date"),
        "total_tracks": album.get("total_tracks"),
        "upc": (album.get("external_ids") or {}).get("upc"),
    }


def _artists(item: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"name": a.get("name"), "uri": a.get("uri")} for a in item.get("artists") or []]
