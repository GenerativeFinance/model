"""A GET-only GitHub client. The transport interface has no method, body or header argument to misuse."""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from gefi_model.errors import GefiModelError, ReasonCode

HOST = "api.github.com"
MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_PAGES = 20
MAX_TRIES = 3
MAX_WAIT_SECONDS = 60
_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")


@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str] = field(default_factory=dict)
    """Header names in lower case."""
    body: bytes = b""


class Transport(Protocol):
    def get(self, path: str, query: Mapping[str, str]) -> Response: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class HttpsTransport:
    """Unauthenticated HTTPS to api.github.com. Public repositories need no credential, so it accepts none."""

    def __init__(self, timeout: float = 30) -> None:
        self._opener = urllib.request.build_opener(_NoRedirect)
        self._timeout = timeout

    def get(self, path: str, query: Mapping[str, str]) -> Response:
        url = urllib.parse.urlunsplit(("https", HOST, path, urllib.parse.urlencode(query), ""))
        request = urllib.request.Request(  # noqa: S310 - scheme and host are fixed above
            url, method="GET", headers={"Accept": "application/vnd.github+json", "User-Agent": "gefi-model"}
        )
        try:
            with self._opener.open(request, timeout=self._timeout) as reply:
                return self._read(reply.status, reply.headers, reply)
        except urllib.error.HTTPError as reply:
            with reply:
                return self._read(reply.code, reply.headers, reply)
        except (OSError, http.client.HTTPException) as error:
            raise GefiModelError(ReasonCode.UNAVAILABLE, f"GitHub is unreachable: {type(error).__name__}") from None

    @staticmethod
    def _read(status: int, headers: Any, reply: Any) -> Response:
        return Response(status, {k.lower(): v for k, v in headers.items()}, reply.read(MAX_BODY_BYTES + 1))


class GitHubReader:
    def __init__(
        self,
        transport: Transport,
        allowed_repos: tuple[str, ...],
        *,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._transport = transport
        self._allowed = {name.casefold() for name in allowed_repos}
        self._sleep = sleep
        self._now = now

    def check_repo(self, repo: str) -> str:
        if not _REPO.fullmatch(repo) or repo.casefold() not in self._allowed:
            raise GefiModelError(ReasonCode.REPOSITORY_DENIED, "repository is not allowed", detail={"repo": repo[:140]})
        return repo

    def get(self, repo: str, path: str, query: Mapping[str, str] | None = None) -> Any:
        return self._get(repo, path, query or {})[0]

    def pages(self, repo: str, path: str) -> list[Any]:
        """Every item of a list. Too many pages is an error, because a partial list could hide something."""
        items: list[Any] = []
        for page in range(1, MAX_PAGES + 1):
            value, more = self._get(repo, path, {"per_page": "100", "page": str(page)})
            if not isinstance(value, list):
                raise GefiModelError("unexpected_response", "GitHub did not return a list")
            items += value
            if not more:
                return items
        raise GefiModelError("too_many_pages", f"more than {MAX_PAGES} pages", detail={"path": path})

    def _get(self, repo: str, path: str, query: Mapping[str, str]) -> tuple[Any, bool]:
        self.check_repo(repo)
        for attempt in range(1, MAX_TRIES + 1):
            response = self._transport.get(f"/repos/{repo}/{path}", query)
            wait = self._wait(response)
            if wait is None:
                break
            if attempt == MAX_TRIES or wait > MAX_WAIT_SECONDS:
                raise GefiModelError("throttled", "GitHub is limiting requests", detail={"retry_after": wait})
            self._sleep(wait)
        if response.status == 404:
            raise GefiModelError(ReasonCode.NOT_FOUND, "GitHub has no such item", detail={"path": path})
        if response.status != 200:
            raise GefiModelError("unexpected_response", f"GitHub answered {response.status}", detail={"path": path})
        if len(response.body) > MAX_BODY_BYTES:
            raise GefiModelError("unexpected_response", "GitHub sent too much data", detail={"path": path})
        try:
            value = json.loads(response.body)
        except (ValueError, RecursionError):
            raise GefiModelError("unexpected_response", "GitHub sent malformed JSON", detail={"path": path}) from None
        # Only the presence of a next page matters. The URL in the header is never followed.
        return value, 'rel="next"' in response.headers.get("link", "")

    def _wait(self, response: Response) -> int | None:
        """Seconds to wait before another try, or None if the answer is final."""
        headers = response.headers
        limited = response.status == 429 or (
            response.status == 403 and ("retry-after" in headers or headers.get("x-ratelimit-remaining") == "0")
        )
        if not limited:
            return 1 if response.status in (500, 502, 503, 504) else None
        if (after := headers.get("retry-after", "")).isdecimal():
            return int(after)
        if (reset := headers.get("x-ratelimit-reset", "")).isdecimal():
            return max(1, int(int(reset) - self._now()) + 1)
        return MAX_WAIT_SECONDS
