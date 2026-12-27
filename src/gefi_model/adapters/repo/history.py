"""Which commits, pull requests and issues belong to a file, a symbol or a number, read from Git alone.

A pull request is known from the subject of the merge commit GitHub wrote, or from `(#N)` in a squashed one. An issue
is known from what a commit message states. These are statements in the history, not the state of GitHub: whether an
issue is open, or a pull request was reviewed, is not in Git and is not answered here. A commit that touched a line did
not thereby cause a behaviour (`diagnosis` ranks causes, and needs a replay to confirm one).
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from gefi_model.adapters.repo.overlay import withheld
from gefi_model.adapters.repo.query import Index, QueryError
from gefi_model.contracts.common import format_timestamp
from gefi_model.retrieval.untrusted import suspicion

_MERGE = re.compile(r"Merge pull request #(\d+) from [\w.-]+/")
_SQUASH = re.compile(r"\(#(\d+)\)$")
_LIST = r"((?:(?:[\w.-]+/[\w.-]+)?#\d+(?:,\s*|\s+and\s+)?)+)"
_CLOSES = re.compile(rf"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+{_LIST}")
_REFERS = re.compile(rf"(?i)\b(?:refs?|references|related to|part of|see):?\s+{_LIST}")
_NUMBER = re.compile(r"([\w.-]+/[\w.-]+)?#(\d+)")
_FORMAT = "--format=%x1e%H%x1f%P%x1f%ct%x1f%s%x1f%b%x1f"


@dataclass(frozen=True)
class Commit:
    sha: str
    parents: tuple[str, ...]
    time: int
    subject: str
    body: str
    paths: tuple[str, ...] = ()

    @property
    def pull(self) -> int | None:
        found = _SQUASH.search(self.subject) if len(self.parents) == 1 else _MERGE.match(self.subject)
        return int(found[1]) if found else None


@dataclass
class Landing:
    """Where a commit reached the first-parent line of the indexed commit."""

    pulls: dict[int, str] = field(default_factory=dict)
    by_commit: dict[str, str] = field(default_factory=dict)
    unsure: set[str] = field(default_factory=set)


def issues(message: str, repo: str) -> list[dict[str, Any]]:
    """Issues that a message names with a keyword. `closes` is what the author states, not what happened."""
    found: dict[int, str] = {}
    for relation, pattern in (("refers", _REFERS), ("closes", _CLOSES)):
        for match in pattern.finditer(message):
            for other, number in _NUMBER.findall(match[1]):
                if not other or other.lower() == repo.lower():
                    found[int(number)] = relation
    return [{"issue": n, "relation": r} for n, r in sorted(found.items())]


class History:
    """All commits reachable from the indexed one. Built once per object, because Git lists them in one call."""

    def __init__(self, index: Index) -> None:
        self.index, self.git, self.commit = index, index.git, index.commit
        self.commits = {c.sha: c for c in self._log()}
        self.shallow = self.git.is_shallow()
        # A shallow clone ends in commits that seem to add every file. They changed nothing that can be known here.
        self.ends = {c.sha for c in self.commits.values() if not c.parents} if self.shallow else set()
        self.landing = self._landing()

    def _log(self, *args: str) -> list[Commit]:
        raw = self.git.run(
            "log", "--no-color", "--no-ext-diff", "--no-textconv", "--no-show-signature", "--no-mailmap", _FORMAT,
            *(args or (self.commit,)),
        )  # fmt: skip
        out = []
        for record in raw.decode("utf-8", "replace").split("\x1e")[1:]:
            sha, parents, time, subject, body, rest = record.split("\x1f", 5)
            paths = tuple(p for p in rest.strip("\n").split("\x00") if p.strip())
            out.append(Commit(sha, tuple(parents.split()), int(time), subject, body, paths))
        return out

    def _landing(self) -> Landing:
        """The first commit on the main line that contains each commit, oldest merge first."""
        line, at = [], self.commits.get(self.commit)
        while at is not None:
            line.append(at)
            at = self.commits.get(at.parents[0]) if at.parents else None
        landing = Landing()
        # Below the end of a shallow clone a commit may have landed earlier, in a merge that is not here.
        horizon = line[-1].time if self.shallow and line else None
        for head in reversed(line):
            todo = [head.sha]
            while todo:
                sha = todo.pop()
                if sha in landing.by_commit or sha not in self.commits:
                    continue
                landing.by_commit[sha] = head.sha
                if horizon is not None and self.commits[sha].time <= horizon:
                    landing.unsure.add(sha)
                todo += self.commits[sha].parents
        for commit in self.commits.values():
            if commit.pull is not None:
                landing.pulls.setdefault(commit.pull, commit.sha)
        return landing

    # -- records ---------------------------------------------------------------------------------------------------

    def record(self, commit: Commit) -> dict[str, Any]:
        sure = commit.sha not in self.landing.unsure
        merge = self.commits[self.landing.by_commit[commit.sha]] if sure else commit
        pull = commit.pull or merge.pull
        named = {i["issue"]: i for m in (merge, commit) for i in issues(f"{m.subject}\n{m.body}", self.index.repo)}
        named.pop(pull or 0, None)
        return {
            "commit": commit.sha,
            "time": _stamp(commit.time),
            "subject": _safe(commit.subject),
            "pull_request": pull,
            "landed_in": merge.sha if sure else None,
            "issues": [named[n] for n in sorted(named)],
        }

    def of(self, target: str, limit: int = 20) -> dict[str, Any]:
        """Commits that changed a file, or the lines that a symbol, route or table has now. Newest first."""
        path, symbol, line = self.index.resolve(target)[0]
        if withheld(path):
            raise QueryError("path_withheld", path)
        if symbol is None:
            # Without --full-history Git drops branches whose change was undone before the merge.
            found = self._log("--full-history", "--no-merges", self.commit, "--", path)
            place = self.index.cite(path)
        else:
            start, end = self._span(path, symbol, line)
            found = self._log("--no-patch", f"-L{start},{end}:{path}", self.commit)
            place = self.index.cite(path, start, end)
        known = [c for c in found if c.sha in self.commits and c.sha not in self.ends and len(c.parents) < 2]
        return {
            "commit": self.commit,
            "target": {"path": path, "symbol": symbol, "citation": place.reference.model_dump(mode="json")},
            "changes": [self.record(c) for c in known[:limit]],
            "total": len(known),
            "introduced": self.record(known[-1]) if known and not self.shallow else None,
            **self._basis(),
        }

    def _span(self, path: str, symbol: str, line: int) -> tuple[int, int]:
        if symbol.startswith("route "):
            route = next(r for r in self.index.routes(path) if r["start"] == line)
            return route["start"], route["end"]
        holder = next((s for s in self.index.symbols(symbol) if s.path == path and s.start == line), None)
        return (holder.start, holder.end) if holder else (line, line)

    def pull(self, number: int) -> dict[str, Any]:
        """What one pull request brought to the main line: its commits, files and the issues it names."""
        sha = self.landing.pulls.get(number)
        if sha is None:
            raise QueryError("pull_request_not_in_history", str(number))
        merge = self.commits[sha]
        inside = [c for c in self.commits.values() if self._inside(c.sha, sha)]
        changes = self.git.changes(merge.parents[0], sha) if merge.parents else {}
        named: dict[int, str] = {}
        for c in (*inside, merge):
            for item in issues(f"{c.subject}\n{c.body}", self.index.repo):
                if item["issue"] != number and named.get(item["issue"]) != "closes":
                    named[item["issue"]] = item["relation"]
        return {
            "commit": self.commit,
            "pull_request": number,
            "merge": self.record(merge),
            "title": _safe(next((x for x in merge.body.split("\n") if x.strip()), merge.subject)),
            "commits": [{"commit": c.sha, "subject": _safe(c.subject)} for c in inside[:100]],
            "total_commits": len(inside),
            "files": [
                {"path": p, "change": {"A": "added", "D": "removed"}.get(s, "changed")}
                for p, (s, _, _) in sorted(changes.items())
                if not withheld(p)
            ][:300],
            "total_files": len(changes),
            "issues": [{"issue": n, "relation": r} for n, r in sorted(named.items())],
            **self._basis(),
        }

    def _inside(self, sha: str, merge: str) -> bool:
        return sha != merge and self.landing.by_commit[sha] == merge and sha not in self.landing.unsure

    def issue(self, number: int) -> dict[str, Any]:
        """Pull requests and commits whose message names an issue."""
        pulls: dict[int, dict[str, Any]] = {}
        direct = []
        for c in self.commits.values():
            relation = next(
                (i["relation"] for i in issues(f"{c.subject}\n{c.body}", self.index.repo) if i["issue"] == number), None
            )
            if relation is None:
                continue
            record = self.record(c)
            if record["pull_request"] is None:
                direct.append({**record, "relation": relation})
                continue
            row = pulls.setdefault(
                record["pull_request"],
                {
                    "pull_request": record["pull_request"], "merge": record["landed_in"],
                    "relation": relation, "stated_in": [],
                },
            )  # fmt: skip
            row["stated_in"].append(c.sha)
            if relation == "closes":
                row["relation"] = relation
        if not pulls and not direct:
            raise QueryError("issue_not_in_history", str(number))
        return {
            "commit": self.commit,
            "issue": number,
            "pull_requests": [pulls[n] for n in sorted(pulls)],
            "commits": direct[:50],
            **self._basis(),
        }

    def between(self, old: str, new: str | None = None) -> dict[str, Any]:
        """Pull requests that landed after `old`, with the files they touch most often in common."""
        head = new or self.commit
        if head != self.commit and head not in self.commits:
            raise QueryError("commit_not_in_history", head)
        gone = self.git.history(old)
        fresh = [c for c in self.commits.values() if c.sha not in gone and c.sha in self.git.history(head)]
        landed = {self.landing.by_commit[c.sha] for c in fresh}
        pulls = [self.record(self.commits[s]) for s in landed]
        pulls.sort(key=lambda r: (r["time"], r["commit"]), reverse=True)
        return {
            "from": old,
            "to": head,
            "linear": self.git.is_ancestor(old, head),
            "commits": len(fresh),
            "landed": pulls,
            **self._basis(),
        }

    def _basis(self) -> dict[str, Any]:
        return {
            "basis": "git_commit_messages",
            "github_state": "not_read",
            "complete": not self.shallow,
            "history_ends_at": sorted(self.ends),
        }

    # -- files that are gone ---------------------------------------------------------------------------------------

    def departures(self) -> dict[str, dict[str, Any]]:
        """{path: {commit, moved_to}} of every path that existed once and is absent now. The latest removal counts."""
        tree = self.git.ls_tree(self.commit)
        by_blob: dict[str, list[str]] = defaultdict(list)
        for path, (_, blob) in tree.items():
            by_blob[blob].append(path)
        raw = self.git.run(
            "log", "--no-color", "--no-renames", "--no-show-signature", "--diff-filter=D", "--raw", "--no-abbrev", "-z",
            "-m", "--first-parent", "--format=%x1e%H", self.commit,
        )  # fmt: skip
        out: dict[str, dict[str, Any]] = {}
        for record in raw.decode("utf-8", "surrogateescape").split("\x1e")[1:]:
            sha, _, rest = record.partition("\x00")
            parts = rest.lstrip("\n\x00").split("\x00")
            for meta, path in zip(parts[0::2], parts[1::2], strict=False):
                if path in tree or path in out or not meta.lstrip("\n").startswith(":"):
                    continue
                blob = meta.split(" ")[2]
                now = by_blob.get(blob, [])
                out[path] = {"removed_in": sha.strip(), "moved_to": now[0] if len(now) == 1 else None}
        return out


def drift(history: History) -> dict[str, Any]:
    """Documents that name files which are gone, and texts that lean on a decision nobody accepted.

    `removed` and `moved` are proven by the history. `never_seen` may be an example, a file of another repository or a
    plan, so it is listed apart and is no error by itself.
    """
    index = history.index
    gone = history.departures()
    folders = {p[:at] for p in gone for at, c in enumerate(p) if c == "/"}
    rows = index.db.execute(
        "SELECT e.src,e.line,e.target,f.class FROM edges e JOIN files f ON f.path=e.src "
        "WHERE e.kind='doc-ref' AND e.status='unresolved' ORDER BY e.src,e.line,e.target"
    ).fetchall()
    proven, unknown = [], 0
    for src, line, target, place in rows:
        path = _former(src, target, gone, folders)
        if path is None:
            unknown += 1
            continue
        fact = gone.get(path)
        removal = fact["removed_in"] if fact else None
        merged = history.commits.get(history.landing.by_commit.get(removal or "", ""))
        proven.append(
            {
                "document": src, "line": line, "class": place, "names": target, "was": path,
                "state": "moved" if fact and fact["moved_to"] else "removed",
                "now": fact["moved_to"] if fact else None, "removed_in": removal,
                "pull_request": merged.pull if merged else None,
            }
        )  # fmt: skip
    leaning = [
        {"document": s, "line": n, "class": c, "decision": t, "status": status}
        for s, n, c, t, status in index.db.execute(
            "SELECT e.src,e.line,f.class,e.target,d.status FROM edges e JOIN files f ON f.path=e.src "
            "JOIN decisions d ON d.path=e.dst WHERE e.kind='adr-ref' "
            "AND d.status NOT IN ('accepted','accepted_in_part') AND f.class IN ('canonical','transitional') "
            "AND f.path LIKE '%.md' ORDER BY 1,2"
        )
    ]
    documents = {p["document"] for p in proven}
    return {
        "commit": index.commit,
        "stale_references": proven,
        "documents": len(documents),
        "never_seen": unknown,
        "undecided_records": leaning,
        "complete": not history.shallow,
    }


def _former(src: str, target: str, gone: dict[str, Any], folders: set[str]) -> str | None:
    folder = src.rpartition("/")[0]
    while True:
        parts: list[str] = [p for p in folder.split("/") if p]
        for piece in target.split("/"):
            if piece == "..":
                parts = parts[:-1]
            elif piece not in (".", ""):
                parts.append(piece)
        path = "/".join(parts)
        if path in gone or path in folders:
            return path
        if not folder:
            return None
        folder = folder.rpartition("/")[0]


def _stamp(seconds: int) -> str:
    return format_timestamp(datetime.fromtimestamp(seconds, UTC))


def _safe(text: str) -> str:
    """Commit messages are written by many people. One that addresses an agent is not repeated."""
    return f"(not repeated: {reason})" if (reason := suspicion(text)) else text[:300]
