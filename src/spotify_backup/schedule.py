"""Install the launchd agents: one daily, one at login that only acts on a stale backup."""

import os
import plistlib
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .api import SpotifyError
from .config import LOG_FILE

PROJECT_DIR = Path(__file__).resolve().parents[2]
AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"
DAILY = "spotify-backup.daily"
AT_LOGIN = "spotify-backup.login"
ALREADY_NOTIFIED = 3

# Runs "uv run ..." as given. The backup reports its own failures and exits with 3; any other
# failure means uv or Python did not start, which would otherwise go unnoticed.
WRAPPER = f"""\
"$0" "$@"
status=$?
if [ $status -ne 0 ] && [ $status -ne {ALREADY_NOTIFIED} ]; then
  /usr/bin/osascript -e 'display notification "The backup could not start. See \
~/Library/Logs/spotify-backup.log" with title "Spotify backup failed"'
fi
exit $status
"""


def agent(label: str, uv: str, *arguments: str, **trigger: Any) -> dict[str, Any]:
    command = [uv, "run", "--frozen", "--project", str(PROJECT_DIR), "spotify-backup"]
    return {
        "Label": label,
        "ProgramArguments": ["/bin/sh", "-c", WRAPPER, *command, *arguments],
        "StandardOutPath": str(LOG_FILE),
        "StandardErrorPath": str(LOG_FILE),
        **trigger,
    }


def install(hour: int, minute: int) -> str:
    uv = shutil.which("uv")
    if not uv:
        raise SpotifyError("uv was not found on PATH")
    uv = os.path.abspath(uv)
    daily = {"StartCalendarInterval": {"Hour": hour, "Minute": minute}}
    agents = [
        agent(DAILY, uv, "backup", **daily),
        agent(AT_LOGIN, uv, "backup", "--if-stale", RunAtLoad=True),
    ]
    AGENTS_DIR.mkdir(exist_ok=True)
    for definition in agents:
        label = definition["Label"]
        path = AGENTS_DIR / f"{label}.plist"
        path.write_bytes(plistlib.dumps(definition, sort_keys=False))
        _launchctl("bootout", f"{_domain()}/{label}", check=False)
        _launchctl("bootstrap", _domain(), str(path))
    return uv


def uninstall() -> None:
    for label in (DAILY, AT_LOGIN):
        _launchctl("bootout", f"{_domain()}/{label}", check=False)
        (AGENTS_DIR / f"{label}.plist").unlink(missing_ok=True)


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _launchctl(*arguments: str, check: bool = True) -> None:
    result = subprocess.run(["/bin/launchctl", *arguments], capture_output=True, text=True)
    if check and result.returncode != 0:
        raise SpotifyError(f"launchctl {arguments[0]} failed: {result.stderr.strip()}")
