"""Which code is canonical, transitional, legacy, experimental, generated or reference content.

The product states this in `service-ownership.csv`, governed by ADR-0001. The file is read at the indexed commit, and
the longest matching prefix wins. Paths it does not list fall back to the rules below; the result always names its rule.
"""

from __future__ import annotations

import csv
import fnmatch
import io
from dataclasses import dataclass

OWNERSHIP = "platform/docs/architecture/service-ownership.csv"
CLASSES = ("canonical", "transitional", "experimental", "content", "legacy", "generated", "unclassified")
RANK = {name: position for position, name in enumerate(CLASSES)}

_DECISIONS = {
    "retain": "canonical",
    "adapt": "transitional",
    "stage": "transitional",
    "maintain-then-retire": "transitional",
    "migrate": "transitional",
    "retain-source": "content",
    "retire-shell": "legacy",
}
_FALLBACK = (
    ("legacy/", "legacy"),
    ("playground/", "experimental"),
    ("research/", "experimental"),
    ("attached_assets/", "content"),
    ("platform/evaluation/", "experimental"),
    ("platform/research/", "experimental"),
    ("platform/", "canonical"),
    (".github/", "canonical"),
    ("infrastructure/", "transitional"),
)
_GENERATED = (
    "*/drizzle/meta/*",
    "*.generated.*",
    "*/generated/*",
    "*/dist/*",
    "*pnpm-lock.yaml",
    "*package-lock.json",
    "*.lock",
)
# Never indexed: credentials, sealed evaluation material and binary-like data. The file list still names them.
WITHHELD = (
    "*.pem", "*.key", "*.p12", "*.pfx", "*id_rsa*", "*.env", "*.env.*", "*/.env", ".env", "*cookies.txt", "*.keystore",
    "*holdout*", "*held-out*", "*heldout*", "*gold-label*", "*sealed*",
)  # fmt: skip


@dataclass(frozen=True)
class Placement:
    """`authority` is where new work belongs when this path is not the canonical owner."""

    kind: str
    owner: str | None = None
    decision: str | None = None
    authority: str | None = None
    rule: str = "none"


class Overlay:
    def __init__(self, ownership: bytes | None) -> None:
        self.rows: dict[str, dict[str, str]] = {}
        self.status = "ownership_file_missing"
        if ownership is None:
            return
        for row in csv.DictReader(io.StringIO(ownership.decode("utf-8", "replace"))):
            path = (row.get("source_path") or "").strip().rstrip("/")
            if path and row.get("decision") in _DECISIONS:
                self.rows[path] = {k: (v or "").strip() for k, v in row.items() if isinstance(k, str)}
        self.status = "ok" if self.rows else "ownership_file_unreadable"

    def place(self, path: str) -> Placement:
        prefix = path
        row = None
        while prefix and row is None:
            row = self.rows.get(prefix)
            if row is None:
                prefix = prefix.rpartition("/")[0]
        generated = next((g for g in _GENERATED if fnmatch.fnmatchcase(path, g)), None)
        if row is not None:
            kind = _DECISIONS[row["decision"]]
            if path.startswith("legacy/"):
                kind = "legacy"  # the CSV says what to do with it (migrate); the directory says what it is
            elif path.startswith("playground/"):
                kind = "experimental"
            return Placement(
                "generated" if generated else kind,
                row["owner"],
                row["decision"],
                row["authority_path"],
                f"csv:{prefix}",
            )
        if generated:
            return Placement("generated", rule=f"generated:{generated}")
        for start, kind in _FALLBACK:
            if path.startswith(start):
                return Placement(kind, rule=f"fallback:{start}")
        return Placement("unclassified")


def withheld(path: str) -> str | None:
    """The pattern that keeps a file's text out of the index, or None."""
    name = path.lower()
    return next((p for p in WITHHELD if fnmatch.fnmatchcase(name, p)), None)


def is_test(path: str) -> bool:
    base = path.rsplit("/", 1)[-1]
    return (
        "/tests/" in f"/{path}"
        or "/__tests__/" in f"/{path}"
        or ".test." in base
        or ".spec." in base
        or ".case." in base
        or (base.startswith("test_") and base.endswith(".py"))
    )
