"""Keychain and notifications, through the tools that ship with macOS."""

import re
import subprocess
import sys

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
