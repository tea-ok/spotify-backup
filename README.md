# spotify-backup

Backs up your Spotify library on a Mac every day, as plain JSON and CSV files:

- liked songs, with the date you added each one
- saved albums
- playlists you own, with their songs in order
- a list of the playlists you follow, so you can follow them again

Backups go to iCloud Drive by default, or any folder you choose. Access to your account is
read-only. A separate `restore` command can copy a backup into another account.

## Requirements

- macOS
- [uv](https://docs.astral.sh/uv/), which installs the right Python version for you
- A Spotify account with Premium, which Spotify requires to create an app for its API

## Setup

1. Get the code. Keep the folder somewhere permanent, because the daily job runs from it.

   ```bash
   git clone https://github.com/tea-ok/spotify-backup.git
   cd spotify-backup
   ```

2. Create an app in the [Spotify dashboard](https://developer.spotify.com/dashboard). Select the
   Web API, add the redirect URI `http://127.0.0.1:8888/callback` exactly as written, and copy the
   Client ID. You don't need the client secret.

3. Log in. This asks for the Client ID, opens your browser, and shows the account for you to
   confirm.

   ```bash
   uv run spotify-backup login
   ```

4. Optional: to store backups somewhere other than the `spotify-backup` folder in iCloud Drive,
   change `backup_dir` in the [settings](#settings).

5. Make the first backup. A library with thousands of songs takes a few minutes.

   ```bash
   uv run spotify-backup backup
   ```

6. Schedule it daily, at a time you choose.

   ```bash
   uv run spotify-backup schedule --at 12:00
   ```

`uv run spotify-backup status` shows the account, when the login expires, and the latest backup.

## Backups

Each run writes a new folder named after the date and time, such as `2026-01-31_120000`:

| File | Contents |
| --- | --- |
| `liked_songs.json`, `.csv` | Liked songs with the date added |
| `saved_albums.json`, `.csv` | Saved albums with the date added |
| `playlists.json` | Playlists with their items in order |
| `playlists.csv`, `playlist_items.csv` | The same, one row per playlist and per item |
| `followed_playlists.json`, `.csv` | Playlists you follow: name, owner and link, without their songs |
| `manifest.json` | Account, counts and checksums |

Every song, album and playlist includes its Spotify URI. A folder is named `….partial` until
everything has been written, so any folder without that suffix is complete.

After each successful backup, folders older than `retention_days` (30 by default) are deleted, except
the last complete backup of each month, which is kept forever. For scale, a library of 5,500 songs and
2,800 albums takes about 6 MB per backup.

### Which playlists are included

Playlists owned by your account ID are saved with all their songs. For playlists you follow, only the
name, owner and link are saved, and a restore follows them again.

If a playlist you follow belongs to a different account with the same display name as yours, such as an
old account, the backup points it out. To save its songs too, add its ID to `extra_playlist_ids`. A
restore then makes your own copy of it instead of following it.

Spotify's API does not provide playlist folders or the audio of local files.

## Settings

Settings are in `~/Library/Application Support/spotify-backup/config.json`, which `login` creates.

| Setting | Default | Meaning |
| --- | --- | --- |
| `backup_dir` | `spotify-backup` in iCloud Drive | Where backups are written. The folder that contains it must already exist. |
| `retention_days` | `30` | How many days of backups to keep, besides the monthly ones |
| `extra_playlist_ids` | `[]` | Followed playlists to save with their songs, for example `["playlist-id"]`. The ID is the last part of the playlist's URI |

The other values are filled in by `login`. The refresh token is not in this file; it is in the login
Keychain as `spotify-backup`.

## Schedule

`schedule` installs two launchd agents:

- `spotify-backup.daily` runs every day at the time you set. If the Mac is asleep or offline
  then, the backup waits until it is awake and online. It gives up after 30 minutes awake without a
  connection.
- `spotify-backup.login` runs when you log in to the Mac, and makes a backup only if the last
  complete one is over 7 days old.

Run `schedule` again to change the time, or if you move this folder or `uv`. To stop the backups, run
`uv run spotify-backup schedule --remove`.

You get a notification when a backup fails. Spotify also requires a new login every 180 days, and
from 14 days before that, every run reminds you to run `login` again. macOS shows these notifications
as coming from Script Editor, so allow notifications for it in System Settings if none appear.

The log is `~/Library/Logs/spotify-backup.log`.

## Restore

```bash
uv run spotify-backup restore                  # show what the latest backup would restore
uv run spotify-backup restore path/to/backup   # the same, for a specific backup
uv run spotify-backup restore --execute        # log in to the new account and write to it
```

Nothing is written without `--execute`. It uses its own login with write access, which is not stored,
and asks you to type the account name before it starts. It refuses to write to the account the backup
came from unless you add `--same-account`.

The new account has to be added to your app under User Management in the dashboard, or use its own
app's Client ID. If a restore is interrupted, run it again to continue where it stopped.

### If you lost access to the old account

A restore needs only the backup files, not the old account. The app you created for backups belongs to
the account that made it, so create a new one:

1. Get Premium on the new account, which Spotify requires to create an app.
2. Signed in to the new account, create an app in the
   [Spotify dashboard](https://developer.spotify.com/dashboard) as in [Setup](#setup), with the same
   redirect URI.
3. Run `uv run spotify-backup restore` to check what will be restored. On a different Mac, get the code
   first and add the path to the backup folder to this command and the next.
4. Run `uv run spotify-backup restore --execute`. When asked for the Client ID, paste the new one.
   Pressing Enter would use the old one, if this Mac has it saved.
5. Check the account it shows, then type its name to start.

To back up the new account from then on, run `uv run spotify-backup login` with the new Client ID.

### What is not restored

- The original "date added" values. Spotify sets new ones, but the originals stay in the backup. Songs
  and albums are added oldest first, so their order is roughly the same.
- Playlists you follow that have since been deleted or made private.
- Custom playlist covers, which are not in the backup.
- Local files, and songs Spotify has removed.

Anything Spotify rejects is listed at the end.

## Development

There are no runtime dependencies. Tests run against a fake Spotify server and need no account.

```bash
uv run python -m unittest
uv run ruff check
uv run ruff format --check
```

## License

[MIT](LICENSE)
