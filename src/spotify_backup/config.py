"""Local, non-secret settings. The refresh token is in the Keychain, not here."""

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

DEFAULT_BACKUP_DIR = "~/Library/Mobile Documents/com~apple~CloudDocs/spotify-backup"
STATE_DIR = Path.home() / "Library" / "Application Support" / "spotify-backup"
LOG_FILE = Path.home() / "Library" / "Logs" / "spotify-backup.log"

STALE_AFTER = timedelta(days=7)
# Spotify counts this from the login itself; refreshing the token does not extend it.
LOGIN_LIFETIME = timedelta(days=180)
WARN_BEFORE_EXPIRY = timedelta(days=14)


@dataclass
class Config:
    client_id: str = ""
    account_id: str = ""
    account_name: str = ""
    logged_in_at: str = ""
    # Where snapshots go. The default is the top level of iCloud Drive.
    backup_dir: str = DEFAULT_BACKUP_DIR
    # Older snapshots are removed after a successful backup, except the last of each month.
    retention_days: int = 30
    # Playlists owned by a different account to include anyway.
    extra_playlist_ids: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, state_dir: Path = STATE_DIR) -> Config:
        try:
            return cls(**json.loads((state_dir / "config.json").read_text()))
        except FileNotFoundError:
            return cls()

    def save(self, state_dir: Path = STATE_DIR) -> None:
        write_json_atomic(state_dir / "config.json", asdict(self))

    @property
    def backup_path(self) -> Path:
        return Path(self.backup_dir).expanduser()

    def login_expires_at(self) -> datetime | None:
        if not self.logged_in_at:
            return None
        return datetime.fromisoformat(self.logged_in_at) + LOGIN_LIFETIME

    def expiry_warning(self, now: datetime | None = None) -> str | None:
        expires = self.login_expires_at()
        if expires is None:
            return None
        left = expires - (now or datetime.now(UTC))
        if left > WARN_BEFORE_EXPIRY:
            return None
        when = expires.astimezone().strftime("%-d %B %Y")
        if left <= timedelta(0):
            return f"Spotify login expired on {when}. Run: uv run spotify-backup login"
        return f"Spotify login expires on {when}. Run: uv run spotify-backup login"


def write_json_atomic(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with open(fd, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)
