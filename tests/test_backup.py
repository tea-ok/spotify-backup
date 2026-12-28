import csv
import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from spotify_backup import api, macos, restore, snapshot
from spotify_backup.config import Config
from spotify_backup.library import fetch_library

from .fake_spotify import FakeSpotify, playlist, track

NOW = datetime(2026, 12, 25, 12, 0, 0)
ME = {"id": "me", "display_name": "Sam"}


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = self.enterContext(FakeSpotify())
        self.enterContext(mock.patch.object(api, "TOKEN_URL", self.fake.url + "/token"))
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "backups"
        self.sleeps: list[float] = []
        self.rotated: list[str] = []
        self.tokens = api.Tokens("client", "original", on_rotate=self.rotated.append)
        self.spotify = api.Spotify(self.tokens, self.fake.url, self.sleeps.append)

    def fetch(self, **kwargs):
        return fetch_library(self.spotify, ME, log=lambda _: None, **kwargs)


class BackupTests(Case):
    def test_fetches_everything_in_order(self) -> None:
        library = self.fetch()
        self.assertEqual(
            [t["uri"] for t in library["liked_songs"]], [f"spotify:track:{n}" for n in range(120)]
        )
        self.assertEqual([p["uri"] for p in library["playlists"]], ["spotify:playlist:mine"])
        items = library["playlists"][0]["items"]
        self.assertEqual([i["uri"] for i in items], [f"spotify:track:{n}" for n in range(230)])
        self.assertEqual([i["position"] for i in items], list(range(1, 231)))

    def test_same_display_name_is_listed_but_not_included(self) -> None:
        library = self.fetch()
        self.assertEqual([p["owner_id"] for p in library["same_name_playlists"]], ["impostor"])
        self.fake.playlist_items["other-sam"] = []
        library = self.fetch(extra_playlist_ids=["other-sam"])
        self.assertEqual(len(library["playlists"]), 2)
        self.assertEqual(library["same_name_playlists"], [])

    def test_followed_playlists_are_listed_without_fetching_items(self) -> None:
        followed = self.fetch()["followed_playlists"]
        self.assertEqual([p["name"] for p in followed], ["List other-sam", "List friend"])
        self.assertEqual(followed[1]["url"], "https://open.spotify.com/playlist/friend")
        self.assertNotIn(("GET", "/playlists/friend/items"), self.fake.requests)

    def test_removed_local_and_episode_items_keep_their_position(self) -> None:
        self.fake.playlist_items["mine"] = [
            {"added_at": None, "item": None},
            {
                "is_local": True,
                "item": {
                    "uri": "spotify:local:a:b:c:1",
                    "type": "track",
                    "name": "c",
                    "artists": [],
                    "album": {"name": "b"},
                },
            },
            {
                "item": {
                    "uri": "spotify:episode:e",
                    "type": "episode",
                    "name": "Pod",
                    "show": {"name": "Show", "uri": "spotify:show:s"},
                }
            },
        ]
        items = self.fetch()["playlists"][0]["items"]
        self.assertEqual(
            [i["uri"] for i in items], [None, "spotify:local:a:b:c:1", "spotify:episode:e"]
        )
        self.assertEqual(items[2]["album"], "Show")
        self.assertEqual(restore.restorable(items), ["spotify:episode:e"])

    def test_restarts_when_library_changes_during_paging(self) -> None:
        def add_song(method, path):
            if path == "/me/tracks" and self.fake.requests.count((method, path)) == 2:
                self.fake.liked.insert(0, {"added_at": "x", "track": track(999)})

        self.fake.on_request = add_song
        uris = [t["uri"] for t in self.fetch()["liked_songs"]]
        self.assertEqual(len(uris), 121)
        self.assertEqual(len(set(uris)), 121)

    def test_unstable_order_between_pages_loses_nothing(self) -> None:
        expected = {f"spotify:track:{n}" for n in range(120)}
        for passes_affected in (1, 5):
            with self.subTest(passes_affected=passes_affected):
                self.fake.requests.clear()

                def swap(method, path, passes=passes_affected):
                    count = self.fake.requests.count((method, "/me/tracks"))
                    # Before the second of three pages, so that one song repeats, one is missed.
                    if path == "/me/tracks" and count % 3 == 2 and count <= 3 * passes:
                        liked = self.fake.liked
                        liked[0], liked[60] = liked[60], liked[0]

                self.fake.on_request = swap
                uris = [t["uri"] for t in self.fetch()["liked_songs"]]
                self.assertEqual(len(uris), 120)
                self.assertEqual(set(uris), expected)
                self.assertEqual(self.fake.requests.count(("GET", "/me/tracks")), 6)

    def test_refetches_a_playlist_edited_during_the_backup(self) -> None:
        def edit(method, path):
            if path.endswith("/mine/items") and self.fake.playlists[0]["snapshot_id"] == "s1":
                self.fake.playlists[0] = playlist("mine", "me", snapshot_id="s2")

        self.fake.on_request = edit
        self.assertEqual(self.fetch()["playlists"][0]["snapshot_id"], "s2")
        self.assertEqual(self.fake.requests.count(("GET", "/playlists/mine/items")), 6)

    def test_retries_rate_limits_and_server_errors(self) -> None:
        self.tokens.get()
        self.fake.faults = [(429, {"Retry-After": "7"}, None), (503, {}, None)]
        self.assertEqual(self.spotify.me()["id"], "me")
        self.assertEqual(self.sleeps, [8, 10])

    def test_quota_errors_are_not_retried(self) -> None:
        self.tokens.get()
        error = {"error": {"status": 429, "message": "x", "reason": "QUOTA_EXCEEDED"}}
        self.fake.faults = [(429, {"Retry-After": "7200"}, error)]
        with self.assertRaisesRegex(api.SpotifyError, "120 minutes"):
            self.spotify.me()
        self.assertEqual(self.sleeps, [])

    def test_saves_rotated_token_and_refreshes_after_401(self) -> None:
        self.spotify.me()
        self.assertEqual(self.rotated, ["rotated"])
        self.fake.access_token = "something else"
        self.assertEqual(self.spotify.me()["id"], "me")

    def test_expired_login(self) -> None:
        self.fake.faults = [(400, {}, {"error": "invalid_grant", "error_description": "x"})]
        with self.assertRaises(api.LoginExpired):
            self.spotify.me()


class SnapshotTests(Case):
    def test_round_trip_and_csv(self) -> None:
        library = self.fetch()
        path = snapshot.write(self.root, library, ME, NOW)
        self.assertEqual(path.name, "2026-12-25_120000")
        manifest, loaded = snapshot.read(path)
        self.assertEqual(manifest["counts"]["playlist_items"], 230)
        self.assertEqual(loaded["playlists"], library["playlists"])
        with (path / "liked_songs.csv").open(newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(rows[5]["name"], "Söng 5")
        self.assertEqual(rows[5]["artists"], "A; B")
        with (path / "playlist_items.csv").open(newline="") as f:
            self.assertEqual(len(list(csv.DictReader(f))), 230)
        with self.assertRaisesRegex(api.SpotifyError, "already exists"):
            snapshot.write(self.root, library, ME, NOW)

    def test_reads_snapshots_from_before_followed_playlists(self) -> None:
        path = snapshot.write(self.root, self.fetch(), ME, NOW)
        manifest = json.loads((path / "manifest.json").read_text())
        for name in ("followed_playlists.json", "followed_playlists.csv"):
            (path / name).unlink()
            del manifest["sha256"][name]
        (path / "manifest.json").write_text(json.dumps(manifest))
        manifest, library = snapshot.read(path)
        self.assertEqual(library["followed_playlists"], [])
        self.assertIn("Playlists to follow: 0", restore.describe(manifest, library))

    def test_interrupted_write_is_not_complete(self) -> None:
        with (
            mock.patch.object(snapshot, "_verify", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            snapshot.write(self.root, self.fetch(), ME, NOW)
        self.assertEqual(snapshot.complete_snapshots(self.root), [])
        self.assertTrue(snapshot.is_stale(self.root, timedelta(days=7), NOW))
        with self.assertRaises(api.SpotifyError):
            snapshot.read(self.root / "2026-12-25_120000.partial")

    def test_damaged_snapshot_is_refused(self) -> None:
        path = snapshot.write(self.root, self.fetch(), ME, NOW)
        (path / "liked_songs.json").write_text("[]")
        with self.assertRaisesRegex(api.SpotifyError, "checksum"):
            snapshot.read(path)

    def make(self, *names: str) -> None:
        for name in names:
            (self.root / name).mkdir(parents=True)

    def names(self) -> list[str]:
        return sorted(path.name for path in self.root.iterdir())

    def test_prune_keeps_recent_monthly_and_unrelated_folders(self) -> None:
        kept = [
            "2026-01-01 notes",
            "2026-09-28_120000",  # last of its month, although not on the last day
            "2026-10-31_120000",
            "2026-10-31_120000 2",
            "2026-11-25_120000",  # exactly 30 days old
            "2026-12-25_110000",
        ]
        old = [
            "2026-09-27_120000",
            "2026-09-30_120000.partial",  # incomplete, so it cannot stand for its month
            "2026-10-31_110000",
            "2026-11-25_115959",
        ]
        self.make(*kept, *old)
        removed = snapshot.prune(self.root, timedelta(days=30), NOW)
        self.assertEqual([path.name for path in removed], old)
        self.assertEqual(self.names(), kept)

    def test_newest_survives_a_long_gap(self) -> None:
        self.make("2026-12-24_120000", "2026-12-25_120000")
        snapshot.prune(self.root, timedelta(days=30), NOW + timedelta(days=300))
        self.assertEqual(self.names(), ["2026-12-25_120000"])

    def test_daily_backups_over_more_than_a_year(self) -> None:
        start = datetime(2027, 1, 1, 12)
        for day in range(410):  # until 14 February 2028
            now = start + timedelta(days=day)
            self.make(now.strftime(snapshot.NAME_FORMAT))
            snapshot.prune(self.root, timedelta(days=30), now)
        recent = {now - timedelta(days=n) for n in range(31)}
        month_ends = {datetime(2027, m, 1, 12) - timedelta(days=1) for m in range(2, 13)}
        month_ends |= {datetime(2027, 12, 31, 12), datetime(2028, 1, 31, 12)}
        expected = sorted(day.strftime(snapshot.NAME_FORMAT) for day in recent | month_ends)
        self.assertEqual(self.names(), expected)


FOLLOWED = ["spotify:playlist:friend", "spotify:playlist:other-sam"]


class RestoreTests(Case):
    def restore(self) -> list[str]:
        library = self.fetch()
        return restore.restore(self.spotify, library, self.tmp / "progress.json", lambda _: None)

    def test_restores_in_order_and_skips_rejected(self) -> None:
        self.fake.bad_uris = {"spotify:track:57"}
        self.assertEqual(self.restore(), ["spotify:track:57", "spotify:track:57"])
        expected = [f"spotify:track:{n}" for n in range(230) if n != 57]
        self.assertEqual(self.fake.contents, {"new1": expected})
        liked = [f"spotify:track:{n}" for n in reversed(range(120)) if n != 57]
        self.assertEqual(self.fake.saved, [*liked, "spotify:album:1", *FOLLOWED])
        self.assertEqual(
            self.fake.created,
            [
                {
                    "name": "List mine",
                    "public": True,
                    "collaborative": False,
                    "description": "Rock & roll",
                }
            ],
        )

    def test_a_followed_playlist_that_became_private_is_skipped(self) -> None:
        self.fake.bad_uris = {FOLLOWED[0]}
        self.fake.bad_status = 403
        self.assertEqual(self.restore(), [FOLLOWED[0]])
        self.assertEqual(self.fake.saved[-1], FOLLOWED[1])

    def test_resumes_without_duplicates(self) -> None:
        def fail_second_batch(method, path):
            if (
                method == "POST"
                and self.fake.requests.count(("POST", "/playlists/new1/items")) == 2
            ):
                self.fake.faults = [(500, {}, None)]

        self.fake.on_request = fail_second_batch
        with self.assertRaises(api.ApiError):
            self.restore()
        self.assertEqual(len(self.fake.contents["new1"]), 100)
        self.fake.on_request = lambda method, path: None
        self.restore()
        self.assertEqual(len(self.fake.created), 1)
        self.assertEqual(len(self.fake.contents["new1"]), 230)
        self.assertEqual(len(self.fake.saved), 123)


class PatienceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = 0.0
        self.enterContext(mock.patch("builtins.print"))
        self.enterContext(mock.patch.object(macos.time, "monotonic", lambda: self.clock))
        self.enterContext(mock.patch.object(macos.time, "sleep", self.advance))

    def advance(self, seconds: float) -> None:
        self.clock += seconds

    def test_waits_until_ready(self) -> None:
        with mock.patch.object(macos, "ready", lambda: self.clock >= 60):
            macos.Patience().wait_until_ready()
        self.assertEqual(self.clock, 60)

    def test_total_wait_is_limited_across_retries(self) -> None:
        patience = macos.Patience(seconds=600)
        with mock.patch.object(macos, "ready", lambda: False):
            patience.wait_until_ready()
            patience.sleep(5)
        self.assertEqual(self.clock, 605)

    def test_brief_wake_during_sleep_is_not_ready(self) -> None:
        for capabilities, expected in (
            ("CPU Network", False),
            ("CPU Graphics Audio Network", True),
        ):
            output = f"Current System Capabilities are: {capabilities} \n"
            with (
                mock.patch.object(macos.subprocess, "run", return_value=mock.Mock(stdout=output)),
                mock.patch.object(macos.socket, "create_connection"),
            ):
                self.assertEqual(macos.ready(), expected)


class ExpiryTests(unittest.TestCase):
    def test_warns_two_weeks_before_180_days(self) -> None:
        login = datetime(2026, 1, 1, tzinfo=UTC)
        config = Config(logged_in_at=login.isoformat())
        self.assertIsNone(config.expiry_warning(login + timedelta(days=165)))
        self.assertIn("expires on", config.expiry_warning(login + timedelta(days=166)))
        self.assertIn("expired on", config.expiry_warning(login + timedelta(days=180)))

    def test_config_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Config(client_id="x", extra_playlist_ids=["y"]).save(Path(tmp))
            self.assertEqual(Config.load(Path(tmp)).extra_playlist_ids, ["y"])
            self.assertEqual(json.loads((Path(tmp) / "config.json").read_text())["client_id"], "x")
