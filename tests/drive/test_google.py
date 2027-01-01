"""The live client against recorded shapes. No test here opens a connection."""

from __future__ import annotations

import email.message
import io
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from http.client import IncompleteRead
from typing import Any

import pytest

from gefi_model.adapters.drive import source as drive
from gefi_model.adapters.drive.source import (
    DOCUMENT,
    MARKDOWN,
    SHEET,
    DriveGone,
    DriveUnavailable,
    FileMeta,
    GoogleDrive,
)
from gefi_model.contracts.common import Integration
from gefi_model.errors import GefiModelError

TOKEN = "synthetic-token-value"  # noqa: S105 - not a credential
RECORD: dict[str, Any] = {
    "id": "file-00001",
    "name": "Note",
    "mimeType": MARKDOWN,
    "version": "7",
    "headRevisionId": "head-3",
    "parents": ["folder-01"],
    "trashed": False,
    "size": "12",
    "capabilities": {"canDownload": True},
}
DIRECTORY = {**RECORD, "id": "folder-01", "mimeType": drive.FOLDER}
Answer = bytes | dict[str, Any] | Exception


class Server:
    def __init__(self, *answers: Answer) -> None:
        self.answers, self.requests = list(answers), list[urllib.request.Request]()

    def __call__(self, request: urllib.request.Request) -> io.BytesIO:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(answer if isinstance(answer, bytes) else json.dumps(answer).encode())

    def query(self, number: int) -> dict[str, list[str]]:
        return urllib.parse.parse_qs(urllib.parse.urlsplit(self.requests[number].full_url).query)


def client(*answers: Answer) -> tuple[GoogleDrive, Server]:
    server = Server(*answers)
    return GoogleDrive(lambda: TOKEN, fetch=server), server


def http(code: int, body: bytes = b"") -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://www.googleapis.com/x", code, "no", email.message.Message(), io.BytesIO(body))


def test_every_request_is_a_get_to_one_host() -> None:
    reader, server = client(RECORD, DIRECTORY, {"files": [RECORD]}, b"text", b"export", b"export")
    meta = reader.metadata("file-00001")
    assert (meta.revision, meta.size, reader.integration) == ("head-3", 12, Integration.INTEGRATED)
    assert reader.children("folder-01") == [meta]
    assert reader.content(meta) == b"text"
    for kind in (DOCUMENT, SHEET):
        reader.content(drive.FileMeta("file-00001", "Doc", kind, "v7"))
    assert [r.get_method() for r in server.requests] == ["GET"] * 6
    assert {urllib.parse.urlsplit(r.full_url)[:2] for r in server.requests} == {("https", "www.googleapis.com")}
    assert all(r.data is None for r in server.requests)
    assert server.query(4)["mimeType"] == [MARKDOWN]
    assert not any(TOKEN in r.full_url for r in server.requests)


def test_a_google_document_without_a_head_revision_uses_its_version() -> None:
    reader, _ = client({k: v for k, v in RECORD.items() if k not in ("headRevisionId", "size")})
    assert reader.metadata("file-00001").revision == "v7"


def test_listings_follow_pages_and_refuse_a_partial_answer() -> None:
    other = {**RECORD, "id": "file-00002"}
    reader, server = client(DIRECTORY, {"files": [RECORD], "nextPageToken": "p2"}, {"files": [other]})
    assert [m.file_id for m in reader.children("folder-01")] == ["file-00001", "file-00002"]
    assert server.query(2)["pageToken"] == ["p2"]
    reader, _ = client(DIRECTORY, {"files": [], "incompleteSearch": True})
    with pytest.raises(DriveUnavailable):
        reader.children("folder-01")


def test_a_lost_folder_is_not_an_empty_folder() -> None:
    reader, _ = client(http(404), {"files": []})
    with pytest.raises(DriveGone):
        reader.children("folder-01")


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (http(404), DriveGone),
        (http(403, b'{"reason": "insufficientFilePermissions"}'), DriveGone),
        (http(403, b'{"reason": "userRateLimitExceeded"}'), DriveUnavailable),
        (http(403, b'{"error":{"errors":[{"reason":"insufficientPermissions"}]}}'), DriveUnavailable),
        (http(403, b""), DriveUnavailable),
        (http(401), DriveUnavailable),
        (http(302), DriveUnavailable),
        (http(503), DriveUnavailable),
        (TimeoutError(), DriveUnavailable),
        (b"<html>", DriveUnavailable),
        (b"[]", DriveUnavailable),
        ({"id": "file-00001"}, DriveUnavailable),
    ],
    ids=[
        "missing",
        "forbidden",
        "throttled",
        "oauth_scope",
        "unknown_403",
        "token",
        "redirect",
        "server",
        "timeout",
        "html",
        "list",
        "partial",
    ],
)
def test_failures_are_either_gone_or_unavailable_and_never_show_the_token(
    answer: Answer, expected: type[Exception]
) -> None:
    reader, _ = client(answer)
    with pytest.raises(expected) as caught:
        reader.metadata("file-00001")
    assert TOKEN not in repr(caught.value) + str(caught.value)


def test_redirects_are_not_followed() -> None:
    handler = drive._NoRedirect()
    request = urllib.request.Request("https://www.googleapis.com/x")
    # Without a new request, urllib raises the 302 as an HTTPError.
    follow: Callable[..., object] = handler.redirect_request
    assert follow(request, None, 302, "", {}, "https://example.com/") is None


@pytest.mark.parametrize("call", [lambda r, i: r.metadata(i), lambda r, i: r.children(i)])
def test_ids_cannot_change_the_request(call: Callable[[GoogleDrive, str], object]) -> None:
    reader, server = client()
    for bad in ("../files", "a' or 'b' in parents", "", "x" * 200):
        with pytest.raises(GefiModelError, match="not a Drive file ID"):
            call(reader, bad)
    assert not server.requests


def test_an_oversized_answer_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(drive, "MAX_BYTES", 3)
    reader, _ = client(b"four")
    with pytest.raises(GefiModelError) as caught:
        reader.content(drive.FileMeta("file-00001", "Note", MARKDOWN, "r"))
    assert caught.value.code == "source_too_large"


def test_metadata_cannot_substitute_another_file() -> None:
    reader, _ = client({**RECORD, "id": "file-00099"})
    with pytest.raises(DriveUnavailable):
        reader.metadata("file-00001")


def test_a_repeated_page_token_aborts_the_listing() -> None:
    page = {"files": [RECORD], "nextPageToken": "repeat"}
    reader, server = client(DIRECTORY, page, page)
    with pytest.raises(DriveUnavailable):
        reader.children("folder-01")
    assert len(server.requests) == 3


@pytest.mark.parametrize(
    ("code", "detail", "blocker"),
    [
        (401, b"", "drive_credential_rejected"),
        (403, b'{"error":{"errors":[{"reason":"insufficientPermissions"}]}}', "drive_oauth_scope_missing"),
    ],
)
def test_authorization_failures_have_safe_operator_codes(code: int, detail: bytes, blocker: str) -> None:
    reader, _ = client(http(code, detail))
    with pytest.raises(DriveUnavailable) as caught:
        reader.metadata("file-00001")
    assert caught.value.readiness == blocker


def forbidden(*reasons: str) -> urllib.error.HTTPError:
    errors = [{"domain": "global", "reason": reason, "message": "synthetic"} for reason in reasons]
    return http(403, json.dumps({"error": {"code": 403, "message": "synthetic", "errors": errors}}).encode())


@pytest.mark.parametrize(
    ("reason", "code"),
    [
        ("appNotAuthorizedToFile", "source_gone"),
        ("cannotDownloadAbusiveFile", "source_flagged_by_drive"),
        ("exportSizeLimitExceeded", "source_too_large"),
        ("fileNotDownloadable", "source_not_downloadable"),
        ("insufficientFilePermissions", "source_gone"),
    ],
)
def test_a_refused_download_that_is_about_one_file_says_so(reason: str, code: str) -> None:
    reader, server = client(forbidden(reason))
    with pytest.raises(GefiModelError) as caught:
        reader.content(drive.FileMeta("file-00001", "Doc", DOCUMENT, "v7"))
    assert caught.value.code == code
    assert not isinstance(caught.value, DriveUnavailable)
    assert "acknowledgeAbuse" not in server.requests[0].full_url  # Drive's malware warning is never overridden.


@pytest.mark.parametrize(
    "reasons",
    [
        ("downloadQuotaExceeded",),
        ("dailyLimitExceeded",),
        ("rateLimitExceeded",),
        ("domainPolicy",),
        ("insufficientPermissions",),
        ("somethingNew",),
        (),
        ("exportSizeLimitExceeded", "rateLimitExceeded"),
        ("insufficientFilePermissions", "rateLimitExceeded"),
    ],
    ids=lambda reasons: "+".join(reasons) or "none",
)
def test_a_refused_download_for_any_other_reason_is_an_outage(reasons: tuple[str, ...]) -> None:
    reader, _ = client(forbidden(*reasons))
    with pytest.raises(DriveUnavailable):
        reader.content(drive.FileMeta("file-00001", "Doc", DOCUMENT, "v7"))


@pytest.mark.parametrize("reason", ["cannotDownloadAbusiveFile", "exportSizeLimitExceeded", "fileNotDownloadable"])
def test_a_download_reason_on_a_metadata_request_is_not_understood(reason: str) -> None:
    reader, _ = client(forbidden(reason))
    with pytest.raises(DriveUnavailable):
        reader.metadata("file-00001")


@pytest.mark.parametrize(
    ("status", "headers"),
    [
        (200, {"Content-Length": "20"}),
        (206, {"Content-Length": "7"}),
        (200, {"Content-Range": "bytes 0-6/20"}),
        (200, {"Content-Length": "invalid"}),
    ],
)
def test_an_export_with_a_truncation_signal_is_unavailable(status: int, headers: dict[str, str]) -> None:
    class Response(io.BytesIO):
        status: int
        headers: dict[str, str]

    response = Response(b"partial")
    response.status, response.headers = status, headers
    reader = GoogleDrive(lambda: TOKEN, fetch=lambda request: response)
    with pytest.raises(DriveUnavailable):
        reader.content(FileMeta("file-00001", "synthetic", DOCUMENT, "v7"))


def test_an_interrupted_http_body_is_unavailable() -> None:
    reader, _ = client(IncompleteRead(b"partial", 8))
    with pytest.raises(DriveUnavailable, match="IncompleteRead"):
        reader.content(FileMeta("file-00001", "synthetic", DOCUMENT, "v7"))
