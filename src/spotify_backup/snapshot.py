"""Dated snapshot folders.

A snapshot is written to `<name>.partial` and renamed once every file is in place, so a folder
without that suffix is always complete. Checking this needs only folder names, which matters
because iCloud may have moved the contents of older snapshots off this Mac.
"""

import csv
import hashlib
import io
import json
import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .api import SpotifyError

NAME_FORMAT = "%Y-%m-%d_%H%M%S"
PARTIAL = ".partial"
NAME_PATTERN = re.compile(r"(\d{4}-\d\d-\d\d_\d{6})(\.partial)?")
DATA_FILES = ("liked_songs", "saved_albums", "playlists", "followed_playlists")


def write(root: Path, library: dict[str, Any], account: dict[str, Any], now: datetime) -> Path:
    if not root.parent.is_dir():
        raise SpotifyError(f"{root.parent} does not exist, so there is nowhere to write backups")
    root.mkdir(exist_ok=True)
    final = root / now.strftime(NAME_FORMAT)
    if final.exists():
        raise SpotifyError(f"{final} already exists")
    partial = final.with_name(final.name + PARTIAL)
    partial.mkdir()

    playlists = library["playlists"]
    files = {f"{name}.json": _json(library[name]) for name in DATA_FILES}
    files["liked_songs.csv"] = _csv(library["liked_songs"])
    files["saved_albums.csv"] = _csv(library["saved_albums"])
    files["followed_playlists.csv"] = _csv(library["followed_playlists"])
    files["playlists.csv"] = _csv(
        [{**p, "items": len(p["items"])} for p in playlists],
    )
    files["playlist_items.csv"] = _csv(
        [
            {"playlist_name": p["name"], "playlist_uri": p["uri"], **item}
            for p in playlists
            for item in p["items"]
        ]
    )
    for name, data in files.items():
        (partial / name).write_bytes(data)

    manifest = {
        "complete": True,
        "created_at": now.astimezone().isoformat(timespec="seconds"),
        "account": {"id": account["id"], "display_name": account.get("display_name")},
        "counts": counts(library),
        # Followed playlists owned by another account with the same display name.
        "same_name_playlists": library["same_name_playlists"],
        "sha256": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    }
    _verify(partial, manifest["sha256"])
    (partial / "manifest.json").write_bytes(_json(manifest))
    partial.rename(final)
    return final


def counts(library: dict[str, Any]) -> dict[str, int]:
    return {
        "liked_songs": len(library["liked_songs"]),
        "saved_albums": len(library["saved_albums"]),
        "playlists": len(library["playlists"]),
        "playlist_items": sum(len(p["items"]) for p in library["playlists"]),
        "followed_playlists": len(library["followed_playlists"]),
    }


def read(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (manifest, library) after checking that the snapshot is complete and intact."""
    try:
        manifest = json.loads((path / "manifest.json").read_text())
    except (OSError, ValueError) as error:
        raise SpotifyError(f"{path} is not a readable snapshot: {error}") from error
    if manifest.get("complete") is not True or path.name.endswith(PARTIAL):
        raise SpotifyError(f"{path} is not a complete snapshot")
    _verify(path, manifest["sha256"])
    library = {
        # Snapshots from before a file was introduced do not have it.
        name: json.loads((path / f"{name}.json").read_text())
        if f"{name}.json" in manifest["sha256"]
        else []
        for name in DATA_FILES
    }
    return manifest, library


def _verify(path: Path, checksums: dict[str, str]) -> None:
    for name, expected in checksums.items():
        if hashlib.sha256((path / name).read_bytes()).hexdigest() != expected:
            raise SpotifyError(f"{path / name} does not match its checksum")


def complete_snapshots(root: Path) -> list[Path]:
    """Complete snapshots, oldest first."""
    return [path for path, _, partial in _snapshots(root) if not partial]


def taken_at(path: Path) -> datetime:
    return datetime.strptime(path.name, NAME_FORMAT)


def is_stale(root: Path, max_age: timedelta, now: datetime) -> bool:
    snapshots = complete_snapshots(root)
    return not snapshots or now - taken_at(snapshots[-1]) > max_age


def expired(root: Path, retention: timedelta, now: datetime) -> list[Path]:
    """Snapshots past the retention period, except the last complete one of each month.

    Those monthly ones are kept forever, which also means the newest snapshot never expires.
    """
    monthly = {
        (taken_at(path).year, taken_at(path).month): path for path in complete_snapshots(root)
    }
    keep = set(monthly.values())
    return [
        path for path, taken, _ in _snapshots(root) if now - taken > retention and path not in keep
    ]


def prune(root: Path, retention: timedelta, now: datetime) -> list[Path]:
    """Delete expired snapshots and return them."""
    old = expired(root, retention, now)
    for path in old:
        shutil.rmtree(path)
    return old


def _snapshots(root: Path) -> list[tuple[Path, datetime, bool]]:
    found = []
    for path in root.iterdir() if root.is_dir() else ():
        match = NAME_PATTERN.fullmatch(path.name)
        if match and path.is_dir() and not path.is_symlink():
            found.append((path, datetime.strptime(match[1], NAME_FORMAT), bool(match[2])))
    return sorted(found)


def _json(data: Any) -> bytes:
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode()


def _csv(rows: list[dict[str, Any]]) -> bytes:
    out = io.StringIO(newline="")
    if rows:
        flat = [_flatten(row) for row in rows]
        writer = csv.DictWriter(out, fieldnames=list(flat[0]))
        writer.writeheader()
        writer.writerows(flat)
    return out.getvalue().encode()


def _flatten(row: dict[str, Any]) -> dict[str, Any]:
    flat = {}
    for key, value in row.items():
        if key == "artists":
            flat["artists"] = "; ".join(a["name"] or "" for a in value)
            flat["artist_uris"] = "; ".join(a["uri"] or "" for a in value)
        else:
            flat[key] = value
    return flat
