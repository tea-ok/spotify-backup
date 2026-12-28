"""Keychain, notifications and sleep, through the tools that ship with macOS."""

import re
import socket
import subprocess
import sys
import time

KEYCHAIN_SERVICE = "spotify-backup"
KEYCHAIN_ACCOUNT = "refresh-token"


class KeychainError(Exception):
    pass


def load_refresh_token() -> str | None:
    command = ["/usr/bin/security", "find-generic-password", "-w"]
    command += ["-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode == 44:  # errSecItemNotFound
        return None
    if result.returncode != 0:
        raise KeychainError(f"Could not read the Keychain: {result.stderr.strip()}")
    return result.stdout.strip()


def save_refresh_token(token: str) -> None:
    if not re.fullmatch(r"[\w.~+/=-]+", token, re.ASCII):
        raise KeychainError("Spotify returned a refresh token in an unexpected format")
    # Sent on stdin so that the token never shows up in the process list.
    command = (
        f"add-generic-password -U -s {KEYCHAIN_SERVICE} -a {KEYCHAIN_ACCOUNT} "
        f'-l "Spotify backup refresh token" -w {token}\n'
    )
    subprocess.run(["/usr/bin/security", "-i"], input=command, capture_output=True, text=True)
    # `security -i` does not report failures reliably, so read the value back.
    if load_refresh_token() != token:
        raise KeychainError("Could not save the refresh token in the Keychain")


def notify(title: str, message: str) -> None:
    script = (
        "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
    )
    result = subprocess.run(
        ["/usr/bin/osascript", "-e", script, title, message], capture_output=True, text=True
    )
    if result.returncode != 0:
        print(f"Could not show a notification: {result.stderr.strip()}", file=sys.stderr)


def ready() -> bool:
    """Whether the Mac is properly awake and can reach Spotify.

    While asleep, macOS wakes for a few seconds at a time and may start launchd jobs then. The
    network often does not work, and a request can be cut off halfway. Graphics are off in those
    wakes, which tells them apart.
    """
    state = subprocess.run(["/usr/bin/pmset", "-g", "systemstate"], capture_output=True, text=True)
    if "Capabilities" in state.stdout and "Graphics" not in state.stdout:
        return False
    try:
        socket.create_connection(("accounts.spotify.com", 443), timeout=5).close()
    except OSError:
        return False
    return True


class Patience:
    """Waits for the Mac to be ready, up to a total that is shared by a whole run.

    time.monotonic stands still while the Mac sleeps, so only time awake counts.
    """

    def __init__(self, seconds: float = 30 * 60) -> None:
        self.left = seconds

    def wait_until_ready(self) -> None:
        """Return once ready, or when patience runs out; the next request then reports why."""
        if ready():
            return
        print("Waiting for the Mac to be awake and online")
        while self.left > 0:
            start = time.monotonic()
            time.sleep(10)
            if ready():
                return
            self.left -= time.monotonic() - start

    def sleep(self, seconds: float) -> None:
        """Stand in for time.sleep between retries."""
        time.sleep(seconds)
        self.wait_until_ready()
