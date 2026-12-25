"""Read access to Drive. There is no method here that could change a file, a folder or a permission."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Protocol

from gefi_model.contracts.common import Integration
from gefi_model.errors import GefiModelError

FOLDER = "application/vnd.google-apps.folder"
SHORTCUT = "application/vnd.google-apps.shortcut"
DOCUMENT = "application/vnd.google-apps.document"
SHEET = "application/vnd.google-apps.spreadsheet"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PDF, MARKDOWN, CSV = "application/pdf", "text/markdown", "text/csv"

# What each accepted type is read as. Google's own formats have no bytes and must be exported.
READ_AS = {DOCUMENT: MARKDOWN, SHEET: XLSX, DOCX: DOCX, XLSX: XLSX, PDF: PDF, MARKDOWN: MARKDOWN, CSV: CSV}
MAX_BYTES = 20 * 1024 * 1024
FILE_ID = re.compile(r"[A-Za-z0-9_-]{8,120}")


class DriveUnavailable(GefiModelError):
    """Drive cannot answer now. The last import stays in place until it is too old."""

    def __init__(self, message: str) -> None:
        super().__init__("drive_unavailable", message)


class DriveGone(GefiModelError):
    """The file is deleted, or this reader may no longer see it. Its content must be withdrawn."""

    def __init__(self) -> None:
        super().__init__("source_gone", "the file is missing or access was withdrawn")


@dataclass(frozen=True)
class FileMeta:
    file_id: str
    name: str
    media_type: str
    revision: str
    parents: tuple[str, ...] = ()
    trashed: bool = False
    can_download: bool = True
    size: int | None = None
    sha256: str | None = None
    shortcut_target: str | None = None

    @property
    def url(self) -> str:
        return f"https://drive.google.com/open?id={self.file_id}"


class DriveReader(Protocol):
    @property
    def integration(self) -> Integration: ...

    def metadata(self, file_id: str) -> FileMeta: ...

    def children(self, folder_id: str) -> list[FileMeta]: ...

    def content(self, meta: FileMeta) -> bytes: ...


@dataclass
class FixtureDrive:
    """A synthetic Drive for tests and dry runs. Files are plain values that a test can change between calls."""

    files: dict[str, FileMeta] = field(default_factory=dict)
    bodies: dict[str, bytes] = field(default_factory=dict)
    available: bool = True
    calls: list[tuple[str, str]] = field(default_factory=list)
    integration: Integration = Integration.MOCK

    @classmethod
    def load(cls, directory: Path) -> FixtureDrive:
        """Read `drive.json`, a list of file records. A record's `body` names a file beside it."""
        drive, names = cls(), {f.name for f in fields(FileMeta)}
        for record in json.loads((directory / "drive.json").read_text(encoding="utf-8")):
            values = {key: value for key, value in record.items() if key in names}
            meta = FileMeta(**{**values, "parents": tuple(record.get("parents", ()))})
            drive.files[meta.file_id] = meta
            if "body" in record:
                drive.bodies[meta.file_id] = (directory / Path(record["body"]).name).read_bytes()
        return drive

    def _record(self, operation: str, file_id: str) -> None:
        self.calls.append((operation, file_id))
        if not self.available:
            raise DriveUnavailable("synthetic outage")

    def metadata(self, file_id: str) -> FileMeta:
        self._record("metadata", file_id)
        if file_id not in self.files:
            raise DriveGone
        return self.files[file_id]

    def children(self, folder_id: str) -> list[FileMeta]:
        self.metadata(folder_id)
        return [meta for meta in self.files.values() if folder_id in meta.parents and not meta.trashed]

    def content(self, meta: FileMeta) -> bytes:
        self._record("content", meta.file_id)
        if not self.metadata(meta.file_id).can_download:
            raise DriveGone
        return self.bodies[meta.file_id]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could carry the token to another host."""

    def redirect_request(self, *_: Any) -> None:
        return None


Fetch = Callable[[urllib.request.Request], Any]
_HOST = "https://www.googleapis.com/drive/v3/files"
_FIELDS = (
    "id,name,mimeType,version,headRevisionId,parents,trashed,size,sha256Checksum,"
    "capabilities/canDownload,shortcutDetails/targetId"
)


def _open(request: urllib.request.Request) -> Any:
    return urllib.request.build_opener(_NoRedirect).open(request, timeout=30)


class GoogleDrive:
    """Drive API v3 with GET requests only. Give it a token whose scope is `drive.readonly`.

    The token comes from a callable at each request and is never stored, logged or put in an error.
    """

    integration = Integration.INTEGRATED

    def __init__(self, token: Callable[[], str], *, fetch: Fetch = _open) -> None:
        self._token, self._fetch = token, fetch

    def _get(self, path: str, query: dict[str, str], limit: int) -> bytes:
        url = f"{_HOST}{path}?{urllib.parse.urlencode({**query, 'supportsAllDrives': 'true'})}"
        # The scheme and host are constants above; only the path and query vary.
        request = urllib.request.Request(url, method="GET", headers={"Authorization": f"Bearer {self._token()}"})  # noqa: S310
        try:
            with self._fetch(request) as response:
                raw: bytes = response.read(limit + 1)
        except urllib.error.HTTPError as error:
            throttled = error.code == 403 and b"ateLimitExceeded" in error.read(65_536)
            if error.code == 404 or (error.code == 403 and not throttled):
                raise DriveGone from None
            raise DriveUnavailable(f"HTTP {error.code}") from None
        except OSError as error:
            raise DriveUnavailable(type(error).__name__) from None
        if len(raw) > limit:
            raise GefiModelError("source_too_large", "the response is larger than the limit")
        return raw

    def _json(self, path: str, query: dict[str, str]) -> dict[str, Any]:
        try:
            value = json.loads(self._get(path, query, 4 * 1024 * 1024))
        except ValueError:
            raise DriveUnavailable("the response is not JSON") from None
        if not isinstance(value, dict):
            raise DriveUnavailable("the response is not an object")
        return value

    @staticmethod
    def _meta(raw: dict[str, Any]) -> FileMeta:
        try:
            # Google's own formats have no revision of their content here. `version` grows with every change.
            return FileMeta(
                file_id=raw["id"],
                name=raw["name"],
                media_type=raw["mimeType"],
                revision=raw.get("headRevisionId") or f"v{raw['version']}",
                parents=tuple(raw.get("parents", ())),
                trashed=raw["trashed"],
                can_download=raw["capabilities"]["canDownload"],
                size=int(raw["size"]) if "size" in raw else None,
                sha256=raw.get("sha256Checksum"),
                shortcut_target=raw.get("shortcutDetails", {}).get("targetId"),
            )
        except (KeyError, TypeError, ValueError):
            raise DriveUnavailable("the file record is incomplete") from None

    @staticmethod
    def _id(file_id: str) -> str:
        if not FILE_ID.fullmatch(file_id):
            raise GefiModelError("file_id_invalid", "not a Drive file ID")
        return file_id

    def metadata(self, file_id: str) -> FileMeta:
        return self._meta(self._json(f"/{self._id(file_id)}", {"fields": _FIELDS}))

    def children(self, folder_id: str) -> list[FileMeta]:
        # An empty listing looks the same for an empty folder and a lost permission, so ask for the folder first.
        self.metadata(folder_id)
        found: list[FileMeta] = []
        query = {
            "q": f"'{self._id(folder_id)}' in parents and trashed = false",
            "fields": f"nextPageToken,incompleteSearch,files({_FIELDS})",
            "pageSize": "1000",
            "includeItemsFromAllDrives": "true",
        }
        while True:
            page = self._json("", query)
            if page.get("incompleteSearch"):
                raise DriveUnavailable("the listing is incomplete")
            found += [self._meta(item) for item in page.get("files", [])]
            if not page.get("nextPageToken"):
                return found
            query["pageToken"] = page["nextPageToken"]

    def content(self, meta: FileMeta) -> bytes:
        path = f"/{self._id(meta.file_id)}"
        if meta.media_type in (DOCUMENT, SHEET):
            return self._get(f"{path}/export", {"mimeType": READ_AS[meta.media_type]}, MAX_BYTES)
        return self._get(path, {"alt": "media"}, MAX_BYTES)
