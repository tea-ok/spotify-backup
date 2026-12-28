import argparse
import contextlib
import fcntl
import re
import sys
import traceback
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import auth, macos, restore, schedule, snapshot
from .api import Spotify, SpotifyError, Tokens
from .config import STALE_AFTER, STATE_DIR, Config
from .library import fetch_library


class Busy(Exception):
    pass


@contextlib.contextmanager
def only_one() -> Iterator[None]:
    """Stop two runs from refreshing the same token or writing at the same time."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with (STATE_DIR / "lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy from None
        yield


def ask_client_id(default: str = "") -> str:
    hint = f" [{default}]" if default else ""
    client_id = input(f"Spotify Client ID{hint}: ").strip() or default
    if not re.fullmatch(r"[0-9a-f]{32}", client_id):
        raise SpotifyError("A Client ID is 32 characters, 0-9 and a-f")
    return client_id


def show_account(me: dict) -> None:
    print("Logged in as:")
    print(f"  Display name: {me.get('display_name')}")
    print(f"  Account ID:   {me['id']}")
    print(f"  Profile:      {me.get('external_urls', {}).get('spotify')}\n")


def cmd_login(args: argparse.Namespace) -> None:
    config = Config.load()
    client_id = ask_client_id(config.client_id)
    logged_in_at = datetime.now(UTC)
    tokens = auth.login(client_id, auth.BACKUP_SCOPES)
    me = Spotify(tokens).me()
    show_account(me)
    if config.account_id and config.account_id != me["id"]:
        print(f"Warning: backups so far used {config.account_name} ({config.account_id}).")
    if input("Back up this account? [y/N] ").strip().lower() not in ("y", "yes"):
        raise SpotifyError("Not confirmed, so nothing was saved")
    with only_one():
        macos.save_refresh_token(tokens.refresh_token)
        config.client_id = client_id
        config.account_id = me["id"]
        config.account_name = me.get("display_name") or me["id"]
        config.logged_in_at = logged_in_at.isoformat(timespec="seconds")
        config.save()
    print(f"Saved. This login lasts until {config.login_expires_at():%Y-%m-%d}.")
    print(f"Backups will go to {config.backup_path}")
    print(f"To change that, edit backup_dir in {STATE_DIR / 'config.json'}")


def cmd_backup(args: argparse.Namespace) -> None:
    config = Config.load()
    now = datetime.now()
    print(f"--- {now:%Y-%m-%d %H:%M:%S} backup{' (if stale)' if args.if_stale else ''}")
    if warning := config.expiry_warning():
        print(warning)
        macos.notify("Spotify backup: log in again", warning)
    if args.if_stale and not snapshot.is_stale(config.backup_path, STALE_AFTER, now):
        print("The last complete backup is recent enough")
        return
    with only_one():
        patience = macos.Patience()
        patience.wait_until_ready()
        now = datetime.now()
        refresh_token = macos.load_refresh_token()
        if not refresh_token or not config.account_id:
            raise SpotifyError("Not logged in. Run: uv run spotify-backup login")
        tokens = Tokens(config.client_id, refresh_token, on_rotate=macos.save_refresh_token)
        spotify = Spotify(tokens, sleep=patience.sleep)
        me = spotify.me()
        if me["id"] != config.account_id:
            raise SpotifyError(f"Expected account {config.account_id} but got {me['id']}")
        library = fetch_library(spotify, me, config.extra_playlist_ids)
        path = snapshot.write(config.backup_path, library, me, now)
        size = sum(f.stat().st_size for f in path.iterdir())
        print(f"Complete: {path} ({size / 1e6:.2f} MB)")
        for playlist in library["same_name_playlists"]:
            print(
                f"Songs not included, owned by another {playlist['owner_name']} "
                f"({playlist['owner_id']}): {playlist['name']} {playlist['uri']}"
            )
        for old in snapshot.prune(config.backup_path, timedelta(days=config.retention_days), now):
            print(f"Removed old snapshot: {old.name}")


def cmd_restore(args: argparse.Namespace) -> None:
    config = Config.load()
    path = args.snapshot
    if path is None:
        available = snapshot.complete_snapshots(config.backup_path)
        if not available:
            raise SpotifyError(f"No complete snapshots in {config.backup_path}")
        path = available[-1]
    path = path.expanduser().resolve()
    manifest, library = snapshot.read(path)
    print(restore.describe(manifest, library))
    if not args.execute:
        print("\nDry run: nothing was written. Add --execute to log in to the new account.")
        return

    print("\nIn the browser, sign in to the account to restore INTO.")
    tokens = auth.login(ask_client_id(config.client_id), auth.RESTORE_SCOPES)
    spotify = Spotify(tokens)
    me = spotify.me()
    show_account(me)
    if me["id"] == manifest["account"]["id"] and not args.same_account:
        raise SpotifyError(
            "This is the account the snapshot came from. Log out of it in the browser first, "
            "or pass --same-account if you mean it."
        )
    name = me.get("display_name") or me["id"]
    if input(f'Type the account name ("{name}") to start writing to it: ').strip() != name:
        raise SpotifyError("The name did not match, so nothing was written")
    progress = STATE_DIR / "restores" / f"{path.name}-to-{me['id']}.json"
    rejected = restore.restore(spotify, library, progress)
    print(f"\nRestore finished. Rejected by Spotify: {len(rejected)}")
    for uri in rejected:
        print(f"  {uri}")


def cmd_status(args: argparse.Namespace) -> None:
    config = Config.load()
    if config.account_id:
        print(f"Account: {config.account_name} ({config.account_id})")
        print(f"Login expires: {config.login_expires_at():%Y-%m-%d}")
    else:
        print("Not logged in")
    snapshots = snapshot.complete_snapshots(config.backup_path)
    print(f"Complete snapshots: {len(snapshots)} in {config.backup_path}")
    if snapshots:
        print(f"Latest: {snapshots[-1].name}")
    print(f"Retention: {config.retention_days} days, plus the last snapshot of each month")
    print(f"Settings: {STATE_DIR / 'config.json'}")


def cmd_schedule(args: argparse.Namespace) -> None:
    if args.remove:
        schedule.uninstall()
        print("Removed the launchd agents")
        return
    at = datetime.strptime(args.at, "%H:%M")
    uv = schedule.install(at.hour, at.minute)
    print(f"Scheduled daily at {args.at}, and at login if stale, using {uv}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="spotify-backup")
    commands = parser.add_subparsers(required=True, metavar="command")

    p = commands.add_parser("login", help="log in to the account to back up")
    p.set_defaults(run=cmd_login)

    p = commands.add_parser("backup", help="write a new snapshot")
    p.add_argument("--if-stale", action="store_true", help="only if the last is over 7 days old")
    p.set_defaults(run=cmd_backup)

    p = commands.add_parser("status", help="show the login, snapshots and retention")
    p.set_defaults(run=cmd_status)

    p = commands.add_parser("schedule", help="install or update the launchd agents")
    p.add_argument("--at", default="12:00", metavar="HH:MM", help="daily time (default 12:00)")
    p.add_argument("--remove", action="store_true", help="remove the launchd agents")
    p.set_defaults(run=cmd_schedule)

    p = commands.add_parser("restore", help="copy a snapshot to a new account (dry run by default)")
    p.add_argument("snapshot", nargs="?", type=Path, help="snapshot folder (default: latest)")
    p.add_argument("--execute", action="store_true", help="log in and write, after confirmation")
    p.add_argument("--same-account", action="store_true", help="allow the original account")
    p.set_defaults(run=cmd_restore)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # keeps the log in order
    try:
        args.run(args)
    except KeyboardInterrupt:
        sys.exit("\nStopped")
    except Busy:
        print("Another run is already in progress")
        sys.exit(0 if args.run is cmd_backup else 1)
    except Exception as error:
        if not isinstance(error, SpotifyError | macos.KeychainError):
            traceback.print_exc()
        print(f"Error: {error}", file=sys.stderr)
        if args.run is cmd_backup:
            macos.notify("Spotify backup failed", str(error) or type(error).__name__)
            sys.exit(schedule.ALREADY_NOTIFIED)
        sys.exit(1)
