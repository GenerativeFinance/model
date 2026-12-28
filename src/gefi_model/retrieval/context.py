"""Put together what one kind of engineer needs for one task, within a size limit, from one commit.

A package holds places and no opinion: each item names the commit, blob, lines and digest of the bytes it stands for,
why it is there and how sure the link is. Nothing is cut. An item that does not fit is listed with its identity, so the
reader can ask for it. `coverage` says for each thing the profile wants whether it was found, and `missing` names what a
person or another service still has to bring. Text that seems to instruct an agent is named and left out.

`sources` gives the items in the form that the specialist runtime of Session 6 takes. `recheck` says which items still
hold at a later commit.
"""

from __future__ import annotations

import hashlib
import posixpath
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, fields, replace
from datetime import UTC, datetime
from typing import Any, Literal

from gefi_model.adapters.repo.changes import check_citation
from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.overlay import is_test, withheld
from gefi_model.adapters.repo.query import Index, QueryError
from gefi_model.adapters.repo.questions import Desk
from gefi_model.canonical import canonical_bytes, digest, strict_loads
from gefi_model.contracts.common import format_timestamp, parse_timestamp
from gefi_model.contracts.evidence import GitLocator
from gefi_model.errors import GefiModelError
from gefi_model.retrieval.answer import commit_time
from gefi_model.retrieval.research import Library, Scope
from gefi_model.retrieval.search import Retriever
from gefi_model.retrieval.untrusted import suspicion

Role = Literal[
    "target", "dependency", "dependent", "test", "route", "contract", "manifest", "configuration", "decision",
    "runbook", "inventory", "research",
]  # fmt: skip
Kind = Literal["code", "decision-record", "runbook", "inventory", "research"]
_KIND: dict[str, Kind] = {
    "decision": "decision-record", "runbook": "runbook", "inventory": "inventory", "research": "research",
}  # fmt: skip
MAX_BYTES = 200_000
MAX_ITEMS = 64
DRAFT = "gefi.model.context-package.draft"


class ContextError(GefiModelError):
    """A package that cannot be made, or one whose bytes do not match."""


@dataclass(frozen=True)
class Profile:
    """What one kind of work wants. `needs` must be there; `wants` is reported when it is not."""

    name: str
    languages: tuple[str, ...]
    needs: tuple[Role, ...]
    wants: tuple[Role, ...]
    manifests: tuple[str, ...] = ()
    checks: tuple[str, ...] = ()
    """What has to be run or read elsewhere. This package cannot know the result, so it is always missing here."""


PROFILES: dict[str, Profile] = {
    p.name: p
    for p in (
        Profile(
            "general", (), ("target",), ("dependency", "dependent", "test", "decision", "manifest"),
            ("package.json", "pyproject.toml", "Cargo.toml"), ("test_output",),
        ),
        Profile(
            "typescript", ("typescript", "javascript"), ("target",),
            ("dependency", "dependent", "test", "route", "manifest"), ("package.json", "tsconfig.json"),
            ("test_output",),
        ),
        Profile(
            "quantitative_python", ("python",), ("target", "test"), ("dependency", "dependent", "contract", "manifest"),
            ("pyproject.toml", "requirements.txt"), ("test_output",),
        ),
        Profile(
            "rust_federation", ("rust",), ("target",), ("dependency", "dependent", "test", "route", "manifest"),
            ("Cargo.toml", "rust-toolchain.toml"), ("test_output",),
        ),
        Profile(
            "cloudflare", (), ("target", "configuration", "inventory"), ("dependency", "dependent", "test", "runbook"),
            ("package.json",), (),
        ),
        Profile("financial_research", (), ("research",), ("target", "contract"), (), ()),
    )
}  # fmt: skip


@dataclass(frozen=True)
class Outside:
    """Evidence that another component read and allowed: an inventory record or a research statement."""

    source_id: str
    role: Literal["inventory", "research"]
    text: str
    sha256: str
    as_of: str
    data_class: Literal["public", "internal", "restricted"]
    integration: Literal["mock", "integrated"]
    locator: Mapping[str, Any]
    valid_until: str | None = None
    """An inventory record has to say this. Its age cannot be judged otherwise."""
    project: str | None = None
    """Whose evidence it is, in the words of its owner. `sources` refuses it for any other project, or without one."""


@dataclass(frozen=True)
class Gap:
    """What the owner of the evidence could not give. One that blocks keeps the package from being `ready`."""

    code: str
    detail: str
    blocks: bool = True


Bring = Callable[[str, str], Iterable[Outside | Gap]]
"""Called with the task and the time of the package. The owner of the evidence decides what may be shown, each time."""


RECORDS = "gefi.cloudflare.context-records.draft3"


def records(data: bytes) -> Bring:
    """Inventory records that the connector wrote for this caller. The content is data and is checked like any other.

    A subject without a record, or one whose record says that it is not usable, is a gap that blocks.
    """
    gaps: list[Gap] = []
    try:
        document = strict_loads(data)
        rows = document["records"] if document["contract"] == RECORDS else None
        made = [Outside(**row) for row in rows or ()]
        whole = all(
            isinstance(
                getattr(item, field.name),
                dict if field.name == "locator" else str | None if field.name == "valid_until" else str,
            )
            for item in made
            for field in fields(Outside)
        )
        if rows is not None and whole:
            for lost in document["missing"]:
                gaps.append(Gap("inventory_not_recorded", f"{lost['resource']}: {', '.join(lost['reasons'])}"))
            for item in made:
                said = strict_loads(item.text.encode())
                if said["usable"] is not True:
                    gaps.append(Gap("inventory_not_usable", f"{item.source_id}: {', '.join(said['reasons'])}"))
    except (GefiModelError, ValueError, KeyError, TypeError) as error:
        raise ContextError("records_malformed", "not a file of inventory records") from error
    if (
        rows is None
        or not whole
        or any(
            item.role != "inventory"
            or item.data_class not in {"public", "internal", "restricted"}
            or item.integration not in {"mock", "integrated"}
            for item in made
        )
    ):
        raise ContextError("records_malformed", "not a file of inventory records")
    return lambda task, now: (*made, *gaps)


def research(
    library: Library,
    scope: Scope,
    *,
    data_class: Literal["internal", "restricted"] = "restricted",
    project: str | None = None,
) -> Bring:
    """The cited brief on the task, as evidence. The library checks the right to read each source at every call.

    The library does not record how confidential a source is, so its statements are `restricted` unless the host knows
    better. Conflicts and limits of the brief go along as gaps that do not block. Rights count at the time of the
    package, and `scope.now` is not used: a reader may live longer than a right. `project` is the one that the host
    assigned to this workspace. The library does not know it.
    """

    def bring(task: str, now: str) -> list[Outside | Gap]:
        brief = library.brief(task, replace(scope, now=now))
        rows = [(s, s["citation"], s["known_at"]) for s in brief["source_statements"]]
        rows += [(v, {k: v[k] for k in ("run_id", "field", "run_sha256")}, scope.as_of) for v in brief["run_values"]]
        out: list[Outside | Gap] = []
        for said, place, known in rows:
            text = canonical_bytes(said).decode()
            name = "research-" + digest(place).removeprefix("sha256:")[:32]
            out.append(
                Outside(
                    name, "research", text, hashlib.sha256(text.encode()).hexdigest(), known, data_class,
                    brief["integration"], place, project=project,
                )
            )  # fmt: skip
        out += [Gap("research_conflict", str(c["subject"]), blocks=False) for c in brief["conflicts"]]
        return out + [Gap("research_limitation", text, blocks=False) for text in brief["limitations"]]

    return bring


class Assembler:
    def __init__(self, desk: Desk, *, inventory: Bring | None = None, research: Bring | None = None) -> None:
        self.desk, self.index = desk, desk.index
        self.outside: dict[str, Bring | None] = {"inventory": inventory, "research": research}

    def package(
        self, profile: str, task: str, targets: Iterable[str] = (), *, max_bytes: int = 60_000, now: str | None = None
    ) -> dict[str, Any]:
        """`targets` are paths, `path#symbol`, routes, tables or model ids. Without one the task is searched for.

        `now` is the time of the package, by default the clock. Evidence that has run out by then is a gap.
        """
        now = now or format_timestamp(datetime.now(UTC))
        want = PROFILES.get(profile)
        if want is None:
            raise ContextError("profile_unknown", profile)
        if not 1 <= max_bytes <= MAX_BYTES:
            raise ContextError("budget_invalid", str(max_bytes))
        box = _Box(self.index, max_bytes, want.needs)
        starts, models = self._targets(want, task, list(targets), box)
        for path, symbol, certainty, found_by in starts:
            box.add("target", path, self._span(path, symbol), symbol, certainty, found_by)
        wanted: tuple[Role, ...] = (*want.needs, *want.wants)
        for role in _ORDER[1:]:
            if role not in wanted:
                continue
            if role == "inventory" or role == "research":
                self._bring(role, task, box, now)
            else:
                getattr(self, f"_{role}")(want, starts, models, box)
        coverage: dict[str, dict[str, Any]] = {}
        for role in wanted:
            kept = sum(i["role"] == role for i in box.items)
            cut = sum(i["role"] == role for i in box.omitted)
            coverage[role] = {
                "state": "included" if kept and not cut else "partial" if kept else "omitted" if cut else "none_known",
                "included": kept, "omitted": cut, "required": role in want.needs,
            }  # fmt: skip
        for role in want.needs:
            itself = role == "configuration" and any(
                i["role"] == "target" and posixpath.basename(i["path"]).startswith("wrangler.") for i in box.items
            )
            if itself:
                # The target is the configuration. It is in the package once, as the target.
                coverage[role]["state"] = "is_the_target"
            elif not coverage[role]["included"]:
                box.lack(f"{role}_missing", "required by this profile")
        for check in want.checks:
            box.lack(f"{check}_not_run", "this package reads a commit; nothing was executed")
        required = box.blocked or any(m["code"].removesuffix("_missing") in want.needs for m in box.missing)
        body = {
            "contract": DRAFT,
            "profile": profile,
            "task_sha256": hashlib.sha256(task.encode()).hexdigest(),
            "repository": self.index.repo,
            "commit": self.index.commit,
            "commit_time": commit_time(self.index.git, self.index.commit),
            "index_digest": self.index.meta["digest"],
            "status": "incomplete" if required else "ready",
            "budget": {"max_bytes": max_bytes, "used_bytes": box.used, "items": len(box.items)},
            "items": box.items,
            "omitted": box.omitted,
            "coverage": coverage,
            "missing": box.missing,
            "integration": "mock" if any(i["integration"] == "mock" for i in box.items) else "integrated",
        }
        return {**body, "package_sha256": digest(body)}

    # -- targets -------------------------------------------------------------------------------------------------

    def _targets(
        self, want: Profile, task: str, named: list[str], box: _Box
    ) -> tuple[list[tuple[str, str | None, str, str]], list[str]]:
        models, out = [], []
        for name in named:
            try:
                found = self.desk.about(name, ())
            except QueryError as error:
                box.lack(error.code, name)
                continue
            if found["model"]:
                models.append(found["model"]["id"])
                if not found["starts"]:
                    box.lack("calculation_not_found", found["model"]["id"])
            out += [(s["path"], s["symbol"], "named", "target") for s in found["starts"]]
        if not named and (model := self.desk.model(task)):
            models.append(model)
            out = [(s["path"], s["symbol"], "named", "model") for s in self.desk.about(model, ())["starts"]]
        if not named and not out and want.name != "financial_research":
            found_text = Retriever(self.index).find(task, limit=6)
            if found_text.status != "ok":
                box.lack(found_text.status, found_text.detail or "no place matches the task")
            for span in found_text.spans:
                if not want.languages or self._language(span.path) in want.languages:
                    symbol = span.name if span.kind not in ("module", "section", "config", "file") else None
                    out.append((span.path, symbol, "searched", "text"))
                    if symbol is None:
                        box.spans[(span.path, None)] = (span.start, span.end)
            out = [o for o in out if not is_test(o[0])][:3]
        elsewhere = [o for o in out if want.languages and self._language(o[0]) not in want.languages]
        for path, *_ in elsewhere:
            box.lack("target_of_another_language", path)
        return list(dict.fromkeys(out)), models

    def _language(self, path: str) -> str | None:
        row = self.index.db.execute("SELECT language FROM files WHERE path=?", (path,)).fetchone()
        return row[0] if row else None

    def _span(self, path: str, symbol: str | None) -> tuple[int, int] | None:
        place = self.desk.place(path, symbol)
        return (place["line_start"], place["line_end"]) if "line_start" in place else None

    # -- what belongs to a target --------------------------------------------------------------------------------

    def _dependency(self, want: Profile, starts: list[Any], models: list[str], box: _Box) -> None:
        for path, symbol, *_ in starts:
            if symbol is None or symbol.startswith("route "):
                continue
            for f in self.desk.links.functions(path, symbol)[1:]:
                certainty = "possible" if f["basis"] == "names" else "proven"
                box.add("dependency", f["path"], (f["line_start"], f["line_end"]), f["symbol"], certainty, f["basis"])

    def _dependent(self, want: Profile, starts: list[Any], models: list[str], box: _Box) -> None:
        for path, symbol, *_ in starts:
            for item in self._affected(path, symbol, 2):
                if not item["test"]:
                    span = self._span(item["path"], item["symbol"]) or (item["line"], item["line"])
                    box.add("dependent", item["path"], span, item["symbol"], item["certainty"], item["chain"][-1])

    def _affected(self, path: str, symbol: str | None, depth: int) -> list[dict[str, Any]]:
        if symbol and symbol.startswith("route "):
            target = symbol.replace("route ", "route:", 1)
        else:
            target = f"{path}#{symbol}" if symbol else path
        return [i for i in self.index.impact(target, depth=depth).affected if i["certainty"] != "possible"]

    def _test(self, want: Profile, starts: list[Any], models: list[str], box: _Box) -> None:
        for path, symbol, *_ in starts:
            for item in self._affected(path, symbol, 3):
                if item["test"]:
                    span = self._span(item["path"], item["symbol"]) if item["symbol"] else None
                    box.add("test", item["path"], span, item["symbol"], item["certainty"], item["chain"][-1])

    def _route(self, want: Profile, starts: list[Any], models: list[str], box: _Box) -> None:
        for path, symbol, *_ in starts:
            for r in self.desk.links.routes(path, symbol):
                name = f"route {r['method']} {r['path']}"
                box.add("route", r["file"], self._span(r["file"], name), name, r["certainty"], "route")
        for end in self.desk.links.endpoints():
            if any(end["file"] == path for path, *_ in starts):
                name = f"{end['method']} {end['path']}"
                box.add("route", end["file"], (end["line_start"], end["line_end"]), name, "proven", "endpoint")

    def _contract(self, want: Profile, starts: list[Any], models: list[str], box: _Box) -> None:
        for model in models:
            row = self.desk.model_graph(model)
            for contract in row["contracts"]:
                if contract["declaration"] and contract["declaration"]["check"] != "missing":
                    certainty = "proven" if contract["declaration"]["check"] == "same" else "likely"
                    box.add("contract", contract["declaration"]["path"], None, contract["version"], certainty, "record")
            if not row["contracts"]:
                box.lack("declaration_missing", model)

    def _manifest(self, want: Profile, starts: list[Any], models: list[str], box: _Box) -> None:
        for path, *_ in starts:
            for name in want.manifests:
                folder = posixpath.dirname(path)
                while True:
                    at = posixpath.join(folder, name)
                    if self.index.db.execute("SELECT 1 FROM files WHERE path=?", (at,)).fetchone():
                        box.add("manifest", at, None, None, "proven", "nearest_above")
                        break
                    if not folder:
                        break
                    folder = posixpath.dirname(folder)

    def _configuration(self, want: Profile, starts: list[Any], models: list[str], box: _Box) -> None:
        """The Wrangler or image file that declares where the target runs. It is intent, not the live state."""
        for path, *_ in starts:
            if posixpath.basename(path).startswith("wrangler."):
                box.add("configuration", path, None, None, "proven", "target")
            for host in self.desk.links.hosts(path):
                box.add("configuration", host["declared_in"], None, host["name"], "proven", host["basis"])

    def _decision(self, want: Profile, starts: list[Any], models: list[str], box: _Box) -> None:
        self._documents("decision", starts, box, decisions=True)

    def _runbook(self, want: Profile, starts: list[Any], models: list[str], box: _Box) -> None:
        self._documents("runbook", starts, box, decisions=False)

    def _documents(self, role: Role, starts: list[Any], box: _Box, *, decisions: bool) -> None:
        records = {p for (p,) in self.index.db.execute("SELECT path FROM decisions")}
        for path, *_ in starts:
            for doc in self.index.documents(path):
                if doc["kind"] == "doc-ref" and (doc["path"] in records) == decisions and doc["path"].endswith(".md"):
                    box.add(
                        role, doc["path"], self._section(doc["path"], doc["line"]), None, "likely", "names_the_file"
                    )

    def _section(self, path: str, line: int) -> tuple[int, int] | None:
        row = self.index.db.execute(
            'SELECT u.start,u."end" FROM units u JOIN files f ON f.id=u.file WHERE f.path=? AND u.start<=? '
            'AND u."end">=? ORDER BY u."end"-u.start LIMIT 1',
            (path, line, line),
        ).fetchone()
        return (row[0], row[1]) if row else None

    def _bring(self, role: Role, task: str, box: _Box, now: str) -> None:
        bring = self.outside[role]
        if bring is None:
            box.lack(f"{role}_not_connected", "the owner of this evidence gave no reader")
            return
        for item in bring(task, now):
            if isinstance(item, Gap):
                box.lack(item.code, item.detail)
                box.blocked = box.blocked or item.blocks
            else:
                box.add_outside(role, item, now)


_ORDER: tuple[Role, ...] = (
    "target", "inventory", "research", "contract", "configuration", "test", "dependency", "route", "manifest",
    "decision", "dependent", "runbook",
)  # fmt: skip
"""What is added first when space is short."""


class _Box:
    """Items in order of need. An item goes in whole or not at all."""

    def __init__(self, index: Index, limit: int, needs: tuple[Role, ...]) -> None:
        self.index, self.limit, self.used, self.needs = index, limit, 0, needs
        self.by_role: Counter[str] = Counter()
        self.items: list[dict[str, Any]] = []
        self.omitted: list[dict[str, Any]] = []
        self.missing: list[dict[str, str]] = []
        self.blocked = False
        self.spans: dict[tuple[str, str | None], tuple[int, int]] = {}

    def lack(self, code: str, detail: str) -> None:
        row = {"code": code, "detail": detail[:300]}
        if row not in self.missing:
            self.missing.append(row)

    def add(
        self, role: Role, path: str, span: tuple[int, int] | None, symbol: str | None, certainty: str, why: str
    ) -> None:
        span = span or self.spans.get((path, symbol))
        if withheld(path):
            self.lack("path_withheld", path)
            return
        row = self.index.file(path)
        content = self.index.data(path) if span is None else self.index.lines(path, *span)
        start, end = span or (1, max(1, content.count(b"\n") + (not content.endswith(b"\n"))))
        for held in self.items:
            inside = held["path"] == path and held["line_start"] <= start and end <= held["line_end"]
            if held["integration"] == "integrated" and inside:
                return
        self._put(
            {
                "id": "git-" + hashlib.sha256(f"{self.index.commit}:{path}:{start}-{end}".encode()).hexdigest()[:32],
                "role": role, "path": path, "commit": self.index.commit, "blob": row[1],
                "whole_file": span is None, "line_start": start, "line_end": end, "symbol": symbol,
                "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content),
                "class": row[2], "certainty": certainty, "why": why, "data_class": "internal",
                "integration": "integrated",
            },
            content,
        )  # fmt: skip

    def add_outside(self, role: Role, item: Outside, now: str) -> None:
        content = item.text.encode("utf-8", "surrogatepass")
        if hashlib.sha256(content).hexdigest() != item.sha256:
            raise ContextError("evidence_digest_mismatch", item.source_id)
        if parse_timestamp(item.as_of) > parse_timestamp(now):
            self.lack("evidence_from_the_future", item.source_id)
            self.blocked = self.blocked or role == "inventory"
            return
        if item.valid_until is None and role == "inventory":
            self.lack("inventory_without_end", item.source_id)
            self.blocked = True
            return
        if item.valid_until is not None and parse_timestamp(item.valid_until) <= parse_timestamp(now):
            self.lack("evidence_expired", f"{item.source_id}: {item.valid_until}")
            self.blocked = True
            return
        self._put(
            {
                "id": item.source_id, "role": role, "project": item.project, "path": None,
                "locator": dict(item.locator), "as_of": item.as_of,
                "valid_until": item.valid_until,
                "line_start": 0, "line_end": 0, "sha256": item.sha256, "bytes": len(content), "certainty": "stated",
                "why": "brought_by_its_owner", "data_class": item.data_class, "integration": item.integration,
                "text": item.text,
            },
            content,
        )  # fmt: skip

    def _put(self, item: dict[str, Any], content: bytes) -> None:
        if any(item["id"] == other["id"] for other in (*self.items, *self.omitted)):
            return
        reason = suspicion(content.decode("utf-8", "replace"))
        if reason is None and (self.used + len(content) > self.limit or len(self.items) >= MAX_ITEMS):
            reason = "over_budget"
        # Many tests must not push out everything else, so what is only wanted gets a third of the room per role.
        share = self.limit if item["role"] in self.needs else self.limit // 3
        if reason is None and self.by_role[item["role"]] + len(content) > share:
            reason = "over_role_share"
        if reason:
            self.omitted.append({**{k: v for k, v in item.items() if k != "text"}, "reason": reason})
            return
        self.used += len(content)
        self.by_role[item["role"]] += len(content)
        self.items.append(item)


def content_of(index: Index, item: Mapping[str, Any]) -> bytes:
    """The bytes an item stands for, read again and compared."""
    if item["path"] is None:
        content = str(item["text"]).encode("utf-8", "surrogatepass")
    elif item["commit"] != index.commit or index.file(item["path"])[1] != item["blob"]:
        raise ContextError("package_of_another_commit", str(item["path"]))
    elif item["whole_file"]:
        content = index.data(item["path"])
    else:
        content = index.lines(item["path"], item["line_start"], item["line_end"])
    if hashlib.sha256(content).hexdigest() != item["sha256"]:
        raise ContextError("evidence_digest_mismatch", item["id"])
    return content


def check(package: Mapping[str, Any]) -> None:
    body = {k: v for k, v in package.items() if k != "package_sha256"}
    if package.get("contract") != DRAFT or package.get("package_sha256") != digest(body):
        raise ContextError("package_altered", str(package.get("contract"))[:80])


def sources(index: Index, package: Mapping[str, Any], *, project: str, kinds: Iterable[str]) -> list[dict[str, Any]]:
    """The items as `gefi.model.specialist-request.v1` sources. A kind that the specialist does not declare stays out.

    The target and the inventory have no rank (`priority: null`), so a runtime must take them all or refuse. All else
    has one, also other evidence that the profile needs: a runtime with less room drops the least important first, and
    Session A's abstains when nothing of a required kind is left.

    Evidence that its owner recorded for another project, or for none, is refused and never relabelled. For files it is
    the caller that opened the index, so `project` is taken as given there.
    """
    check(package)
    allowed, out = set(kinds), []
    for place, item in enumerate(package["items"]):
        kind = _KIND.get(item["role"], "code")
        if kind not in allowed:
            continue
        if item["path"] is None and item.get("project") != project:
            code = "evidence_without_project" if item.get("project") is None else "evidence_of_another_project"
            raise ContextError(code, item["id"])
        text = content_of(index, item).decode("utf-8", "strict")
        where = f"{item['path']}:{item['line_start']}-{item['line_end']}\n" if item["path"] else ""
        shown = where + text
        out.append(
            {
                "source_id": item["id"], "kind": kind, "project": project,
                "sha256": hashlib.sha256(shown.encode("utf-8", "surrogatepass")).hexdigest(), "text": shown,
                "data_class": item["data_class"], "as_of": item.get("as_of") or package["commit_time"],
                "priority": None if item["role"] in ("target", "inventory") else MAX_ITEMS - place,
            }
        )  # fmt: skip
    return out


def recheck(git: Git, package: Mapping[str, Any], commit: str) -> dict[str, Any]:
    """Which items of an older package still hold at `commit`. Evidence from outside has to be asked for again."""
    check(package)
    rows = []
    for item in package["items"]:
        if item["path"] is None:
            rows.append({"id": item["id"], "status": "ask_its_owner"})
            continue
        whole = item["whole_file"]
        cited = GitLocator(
            repo=package["repository"], commit_sha=item["commit"], path=item["path"], blob_sha=item["blob"],
            line_start=None if whole else item["line_start"], line_end=None if whole else item["line_end"],
        )  # fmt: skip
        rows.append({"id": item["id"], "path": item["path"], **check_citation(git, cited, commit)})
    held = all(r["status"] == "current" for r in rows)
    return {"from": package["commit"], "to": commit, "status": "current" if held else "stale", "items": rows}
