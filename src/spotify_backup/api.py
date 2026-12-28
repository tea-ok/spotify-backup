"""Small Spotify Web API client: retries, rate limits, token refresh, pagination."""

import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

API_URL = "https://api.spotify.com/v1"
TOKEN_URL = "https://accounts.spotify.com/api/token"
MAX_RETRIES = 5
MAX_RETRY_AFTER = 600  # seconds; give up rather than hang on anything longer


class SpotifyError(Exception):
    """A failure with a message fit to show to the user."""


class LoginExpired(SpotifyError):
    pass


class ApiError(SpotifyError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"Spotify returned HTTP {status}: {message}")
        self.status = status


def send(
    request: urllib.request.Request, *, idempotent: bool = True, sleep: Callable = time.sleep
) -> Any:
    """Send a request and return the decoded JSON body (None if empty).

    Rate limits are always retried. Network and server errors leave it unclear whether the
    request took effect, so they are retried only when repeating it is harmless.
    """
    for attempt in range(MAX_RETRIES + 1):
        last = attempt == MAX_RETRIES
        backoff = 5 * 2**attempt
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                body = response.read()
            return json.loads(body) if body.strip() else None
        except urllib.error.HTTPError as error:
            message, reason = _error_details(error)
            if error.code == 429:
                wait = _retry_after(error, default=backoff)
                if reason == "QUOTA_EXCEEDED":
                    raise SpotifyError(
                        f"Spotify API quota used up; try again in {_duration(wait)}"
                    ) from error
                if last or wait > MAX_RETRY_AFTER:
                    raise SpotifyError(
                        f"Rate limited by Spotify; try again in {_duration(wait)}"
                    ) from error
                sleep(wait + 1)
            elif error.code >= 500 and idempotent and not last:
                sleep(backoff)
            else:
                raise ApiError(error.code, message) from error
        except (OSError, http.client.HTTPException) as error:
            if last or not idempotent:
                reason = getattr(error, "reason", error)
                raise SpotifyError(f"Could not reach Spotify: {reason}") from error
            sleep(backoff)
    raise AssertionError("unreachable")


def _error_details(error: urllib.error.HTTPError) -> tuple[str, str | None]:
    """Read both error shapes: the Web API's object and the token endpoint's string."""
    try:
        with error:
            payload = json.loads(error.read())
        detail = payload["error"]
    except ValueError, KeyError, TypeError, OSError, http.client.HTTPException:
        return str(error.reason), None
    if isinstance(detail, dict):
        return str(detail.get("message", error.reason)), detail.get("reason")
    return f"{detail}: {payload.get('error_description', '')}", None


def _retry_after(error: urllib.error.HTTPError, default: int) -> int:
    try:
        return max(0, int(error.headers["Retry-After"]))
    except TypeError, ValueError:
        return default


def _duration(seconds: int) -> str:
    return f"{seconds} seconds" if seconds < 120 else f"{round(seconds / 60)} minutes"


def request_token(form: dict[str, str], sleep: Callable = time.sleep) -> dict[str, Any]:
    data = urllib.parse.urlencode(form).encode()
    try:
        return send(urllib.request.Request(TOKEN_URL, data=data), sleep=sleep)
    except ApiError as error:
        if "invalid_grant" in str(error):
            raise LoginExpired(
                "Spotify login expired or was revoked. Run: uv run spotify-backup login"
            ) from error
        raise


class Tokens:
    """Holds the access token and refreshes it. on_rotate stores a replaced refresh token."""

    def __init__(
        self,
        client_id: str,
        refresh_token: str,
        access_token: str | None = None,
        on_rotate: Callable[[str], None] | None = None,
    ) -> None:
        self.client_id = client_id
        self.refresh_token = refresh_token
        self.access_token = access_token
        self.on_rotate = on_rotate

    def get(self) -> str:
        return self.access_token or self.refresh()

    def refresh(self) -> str:
        reply = request_token(
            {
                "grant_type": "refresh_token",
                "refresh_token": self.refresh_token,
                "client_id": self.client_id,
            }
        )
        new = reply.get("refresh_token")
        if new and new != self.refresh_token:
            # The old token is now dead, so store the new one before doing anything else.
            self.refresh_token = new
            if self.on_rotate:
                self.on_rotate(new)
        self.access_token = reply["access_token"]
        return self.access_token


class Spotify:
    def __init__(
        self, tokens: Tokens, base_url: str = API_URL, sleep: Callable = time.sleep
    ) -> None:
        self.tokens = tokens
        self.base_url = base_url
        self.sleep = sleep

    def call(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = None if body is None else json.dumps(body).encode()

        def attempt(token: str) -> Any:
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            request = urllib.request.Request(url, data=data, headers=headers, method=method)
            return send(request, idempotent=method != "POST", sleep=self.sleep)

        try:
            return attempt(self.tokens.get())
        except ApiError as error:
            if error.status != 401:
                raise
            return attempt(self.tokens.refresh())

    def me(self) -> dict[str, Any]:
        return self.call("GET", "/me")

    def fetch_all(
        self,
        path: str,
        limit: int,
        key: Callable[[Any], Any] | None = None,
        **params: Any,
    ) -> list[Any]:
        """Fetch every page, starting over if the list changes size while being read.

        Spotify's order is not stable for items saved in the same second, so pages can repeat
        some items and leave out others while the count still matches. For lists without
        duplicates, pass a key: passes are then merged until every item has been seen.
        """
        seen: dict[Any, Any] = {}
        for _ in range(5):
            items, totals = self._fetch_pages(path, limit, params)
            if totals != {len(items)}:
                seen = {}
                continue
            if key is None:
                return items
            unique = {key(item): item for item in items}
            if len(unique) == len(items):
                return items
            seen |= unique
            if len(seen) == len(items):
                return list(seen.values())
            if len(seen) > len(items):  # something was swapped between passes
                seen = unique
        raise SpotifyError(f"{path}: could not read a complete list of {sorted(totals)} items")

    def _fetch_pages(
        self, path: str, limit: int, params: dict[str, Any]
    ) -> tuple[list[Any], set[int]]:
        items: list[Any] = []
        totals = set()
        offset = 0
        while True:
            page = self.call("GET", path, {**params, "limit": limit, "offset": offset})
            items += page["items"]
            totals.add(page["total"])
            offset += limit
            if offset >= page["total"]:
                return items, totals
