"""Questions an engineer asks about one place in the product, answered from the graph with evidence.

The nine questions are fixed. The subject is a model, a path, a symbol, a table or a route. A sentence is only matched
to them by its words: when the subject or the question is unclear the answer abstains, and nothing is guessed.

An empty list with `status: none_known` means that no link was found in this commit. It is not proof that none exists,
and `blind_spots` says why one could be missing.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from typing import Any, Literal, get_args

from gefi_model.adapters.repo.financial import implementations
from gefi_model.adapters.repo.git import GitError
from gefi_model.adapters.repo.history import History
from gefi_model.adapters.repo.links import Links
from gefi_model.adapters.repo.query import Index, QueryError
from gefi_model.adapters.repo.register import DEFINITIONS, QUALIFIED
from gefi_model.adapters.repo.specialists import Records, _rows

Facet = Literal["calculation", "api", "ui", "data", "tests", "deployment", "changes", "history", "standing"]
FACETS: tuple[Facet, ...] = get_args(Facet)
_WORDS: dict[Facet, str] = {
    "calculation": r"calculat\w*|comput\w*|formula\w*|implement(?:ed|s)?|where is .* (?:done|defined)",
    "api": r"apis?|endpoints?|routes?|expos\w*|https?",
    "ui": r"ui|user interface|pages?|screens?|show[ns]?|display\w*|consum\w*",
    "data": r"data(?:sets?| sources?)?|tables?|inputs?|snapshots?",
    "tests": r"tests?|tested|validat\w*|cover(?:s|ed|age)?|checks?",
    "deployment": r"deploy\w*|hosts?|hosted|runs? on|containers?|images?|workers?",
    "changes": r"affect\w*|impact\w*|break\w*|depends? on|dependenc\w*|chang\w*",
    "history": r"issues?|prs?|pull requests?|history|introduced|commits?|who changed",
    "standing": r"standing|status|routed|qualif\w*|approv\w*|versions?|ready|production|operational|limitations?",
}
BLIND_SPOTS: dict[Facet, str] = {
    "calculation": "a call through a value or a registry has no edge",
    "api": "a route built at run time, and a call through a dependency container, have no edge",
    "ui": "a page that receives the result as data, without naming it, has no edge",
    "data": "a data set that is named only at run time is not in a commit",
    "tests": "a test that runs the code in another process has no edge; no test was run",
    "deployment": "files say what is meant to run; the live state was not observed",
    "changes": "a file that is read by a path built at run time has no edge",
    "history": "only commit messages were read, not GitHub",
    "standing": QUALIFIED["reason"],
}
MAX_ITEMS = 60


class Desk:
    """Holds one index and what its questions share."""

    def __init__(self, index: Index) -> None:
        self.index, self.links = index, Links(index)
        self._log: History | None = None
        self._graphs: dict[str, dict[str, Any]] = {}
        self._models: list[dict[str, Any]] | None = None

    def models(self) -> list[dict[str, Any]]:
        if self._models is None:
            records = Records(self.index)
            self._models = _rows(records.optional(DEFINITIONS))
        return self._models

    def model(self, text: str) -> str | None:
        """The one model whose id, experiment id, slug or full name stands in the text."""
        plain = f" {re.sub(r'[^a-z0-9.]+', ' ', text.lower())} "
        found = set()
        for row in self.models():
            for key in ("id", "experimentId", "slug", "name"):
                name = re.sub(r"[^a-z0-9.]+", " ", str(row.get(key) or "").lower()).strip()
                if name and f" {name} " in plain:
                    found.add((len(name), str(row["id"])))
        longest = {i for n, i in found if n == max(found)[0]} if found else set()
        return longest.pop() if len(longest) == 1 else None

    def model_graph(self, model: str) -> dict[str, Any]:
        if model not in self._graphs:
            self._graphs[model] = implementations(self.index, model, self.links)["models"][0]
        return self._graphs[model]

    # -- the subject ---------------------------------------------------------------------------------------------

    def about(self, target: str, facets: Collection[Facet] = FACETS) -> dict[str, Any]:
        unknown = set(facets) - set(FACETS)
        if unknown:
            raise QueryError("facet_unknown", ", ".join(sorted(unknown)))
        ids = {str(m.get(k)): str(m["id"]) for m in self.models() for k in ("id", "experimentId", "slug")}
        model = None
        if target in ids:
            model = self.model_graph(ids[target])
            starts = [(c["path"], c["symbol"], c["line_start"]) for c in model["calculations"] if c["found"]]
        else:
            starts = [(p, s, n) for p, s, n in self.index.resolve(target)]
        answers = {}
        for facet in FACETS:
            if facet not in facets:
                continue
            items = list(getattr(self, f"_{facet}")(starts, model))
            answers[facet] = {
                "status": "found" if items else "none_known",
                "items": items[:MAX_ITEMS],
                "omitted": max(0, len(items) - MAX_ITEMS),
                "blind_spot": BLIND_SPOTS[facet],
            }
        return {
            "status": "ok",
            "commit": self.index.commit,
            "target": target,
            "model": {k: model[k] for k in ("id", "status", "missing")} if model else None,
            "starts": [self.place(p, s) for p, s, _ in starts],
            "answers": answers,
        }

    def ask(self, question: str) -> dict[str, Any]:
        """Match a sentence to a subject and to the fixed questions, or say why that is not possible."""

        def abstain(reason: str, detail: str) -> dict[str, Any]:
            return {"status": "abstained", "commit": self.index.commit, "reason": reason, "detail": detail}

        quoted = re.findall(r"`([^`]{1,300})`", question)
        rest = re.sub(r"`[^`]*`", " ", question).lower()
        facets = [f for f in FACETS if re.search(rf"\b(?:{_WORDS[f]})\b", rest)]
        if "data" in facets and "changes" in facets and not re.search(r"affect|impact|break|chang", rest):
            facets.remove("changes")  # "depends on" belongs to the data then
        if not facets:
            return abstain("question_unclear", "ask for one of: " + ", ".join(FACETS))
        if len(quoted) > 1:
            return abstain("subject_ambiguous", "name one subject in backticks")
        subject = quoted[0] if quoted else self.model(question)
        if subject is None and (named := sorted(set(re.findall(r"\bGF-M\d+\b", question)))):
            known = {m.get("experimentId") for m in self.models()}
            if unknown := [n for n in named if n not in known]:
                return abstain("target_unknown", f"{unknown[0]} is not in the model definitions of this commit")
            return abstain("subject_ambiguous", "name one model")
        if subject is None:
            return abstain("subject_unknown", "name a model, or a path, symbol, table or route in backticks")
        try:
            found = self.about(subject, facets)
        except QueryError as error:
            if error.code in ("target_unknown", "target_ambiguous"):
                return abstain(error.code, str(error))
            raise
        if not any(a["items"] for a in found["answers"].values()):
            found["status"] = "no_evidence"
        return {"question": question, "facets": facets, **found}

    def place(self, path: str, symbol: str | None) -> dict[str, Any]:
        out: dict[str, Any] = {"path": path, "blob": self.index.file(path)[1], "symbol": symbol}
        if symbol and symbol.startswith("route "):
            row = next((r for r in self.index.routes(path) if symbol == f"route {r['method']} {r['path']}"), None)
            span = (row["start"], row["end"]) if row else None
        else:
            held = next((s for s in self.index.symbols(symbol) if s.path == path), None) if symbol else None
            span = (held.start, held.end) if held else None
        return {**out, "line_start": span[0], "line_end": span[1]} if span else out

    # -- the nine answers ----------------------------------------------------------------------------------------

    def _calculation(self, starts: list[Any], model: dict[str, Any] | None) -> Iterable[dict[str, Any]]:
        seen = set()
        for path, symbol, _ in starts:
            if symbol is None or symbol.startswith("route "):
                continue
            try:
                functions = self.links.functions(path, symbol)
            except QueryError:
                continue
            for f in functions:
                if (f["path"], f["symbol"]) not in seen:
                    seen.add((f["path"], f["symbol"]))
                    yield f

    def _api(self, starts: list[Any], model: dict[str, Any] | None) -> Iterable[dict[str, Any]]:
        if model is not None:
            yield from model["api"]["routes"]
        seen = {(r["method"], r["path"]) for r in model["api"]["routes"]} if model else set()
        for path, symbol, _ in starts:
            for route in self.links.routes(path, symbol):
                if (route["method"], route["path"]) not in seen:
                    seen.add((route["method"], route["path"]))
                    yield route
        # A service endpoint is found through its handler, or through a function that the handler calls.
        wanted = {(p, s) for p, s, _ in starts}
        for end in self.links.endpoints():
            if (end["file"], None) in wanted:
                yield {
                    "method": end["method"], "path": end["path"], "file": end["file"], "line": end["line_start"],
                    "certainty": "proven", "called_from": end["called_from"],
                }  # fmt: skip
                continue
            if end["handler"] is None:
                continue
            try:
                reached = {(f["path"], f["symbol"]) for f in self.links.functions(end["file"], end["handler"])}
            except QueryError:
                continue
            if reached & wanted:
                yield {
                    "method": end["method"], "path": end["path"], "file": end["file"], "line": end["line_start"],
                    "certainty": "likely", "called_from": end["called_from"],
                }  # fmt: skip

    def _ui(self, starts: list[Any], model: dict[str, Any] | None) -> Iterable[dict[str, Any]]:
        if model is not None:
            yield from ({**u, "basis": "names_the_model"} for u in model["ui"])
        routes = list(self._api(starts, model))
        for call in self.links.callers(r for r in routes if r["path"]):
            yield {**call, "basis": "calls_the_route", "pages": [p["path"] for p in self.links.pages(call["path"])]}
        for path, _, _ in starts:
            pages = [p["path"] for p in self.links.pages(path)]
            if pages:
                yield {"path": path, "basis": "loaded_by_pages", "pages": pages}

    def _data(self, starts: list[Any], model: dict[str, Any] | None) -> Iterable[dict[str, Any]]:
        if model is not None:
            for need in (r for r in model["data"]["requirement"] if r["stated"] not in (None, "not_stated")):
                yield {"kind": "stated_requirement", **need}
            if model["data"]["protocol"]:
                yield {"kind": "evaluation_population", **model["data"]["protocol"]}
        paths = {p for p, _, _ in starts} | {f["path"] for f in self._calculation(starts, None)}
        for path in sorted(paths):
            for kind, dst, target, line in self.index.db.execute(
                "SELECT kind,dst,target,min(line) FROM edges WHERE src=? AND kind='table-map' GROUP BY kind,dst,target "
                "ORDER BY target",
                (path,),
            ).fetchall():
                yield {"kind": "table", "name": target, "defined_in": dst, "path": path, "line": line, "basis": kind}

    def _tests(self, starts: list[Any], model: dict[str, Any] | None) -> Iterable[dict[str, Any]]:
        best: dict[str, dict[str, Any]] = {}
        for path, symbol, _ in starts:
            for test in self.links.tests(path, symbol):
                best.setdefault(test["path"], test)
        yield from sorted(best.values(), key=lambda t: (t["hops"], t["path"]))

    def _deployment(self, starts: list[Any], model: dict[str, Any] | None) -> Iterable[dict[str, Any]]:
        seen = set()
        for path in dict.fromkeys(p for p, _, _ in starts):
            for host in self.links.hosts(path):
                if host["declared_in"] not in seen:
                    seen.add(host["declared_in"])
                    yield {**host, "path": path, "live_state": "not_observed"}
        for run in model["hosted_by"]["isolated_runner"] if model else ():
            yield {"kind": "isolated_runner", **run, "live_state": "not_observed"}

    def _changes(self, starts: list[Any], model: dict[str, Any] | None) -> Iterable[dict[str, Any]]:
        """Both directions: code whose change can alter this place, and code that a change here can reach."""
        own = {(p, s) for p, s, _ in starts}
        for f in self._calculation(starts, None):
            if (f["path"], f["symbol"]) not in own:
                yield {"direction": "can_change_it", **{k: f[k] for k in ("path", "symbol", "hops", "basis")}}
        for path in [p for p, s, _ in starts if s is None]:
            for (used,) in self.index.db.execute(
                "SELECT DISTINCT dst FROM edges WHERE src=? AND status='resolved' AND dst!=src "
                "AND kind IN ('import','require','reexport','use','mod','dynamic-import') "
                "AND dst IN (SELECT path FROM files) ORDER BY dst",
                (path,),
            ).fetchall():
                yield {"direction": "can_change_it", "path": used, "symbol": None, "hops": 1, "basis": "import"}
        for path, symbol, _ in starts:
            for item in (
                self.index.impact(f"{path}#{symbol}" if symbol else path, depth=3).affected
                if (symbol is None or not symbol.startswith("route "))
                else ()
            ):
                if item["certainty"] != "possible" and not item["test"]:
                    yield {
                        "direction": "is_changed_by_it",
                        **{k: item[k] for k in ("path", "symbol", "hops", "certainty")},
                    }

    def _standing(self, starts: list[Any], model: dict[str, Any] | None) -> Iterable[dict[str, Any]]:
        """How far each declared version is, as the records state it. Listed in the catalogue is not operational."""
        for held in model["contracts"] if model else ():
            limits = [x["pointer"] for x in (model or {})["limits"] if x["path"] == held["declaration"]["path"]]
            yield {
                "version": held["version"], "path": held["declaration"]["path"], "states": held["states"],
                "problems": held["problems"], "limits": limits,
            }  # fmt: skip

    def _history(self, starts: list[Any], model: dict[str, Any] | None) -> Iterable[dict[str, Any]]:
        seen: set[Any] = set()
        for path, symbol, _ in starts[:6]:
            target = symbol.replace("route ", "route:", 1) if symbol and symbol.startswith("route ") else None
            try:
                found = self._commits().of(target or (f"{path}#{symbol}" if symbol else path), 20)
            except (QueryError, GitError):
                continue
            for change in found["changes"]:
                key = change["pull_request"] or change["commit"]
                if key not in seen:
                    seen.add(key)
                    yield {"path": path, "symbol": symbol, **change}
        if model and model["issue"] and ("issue", model["issue"]) not in seen:
            yield {"issue": model["issue"], "stated_in": model["registered_in"]}

    def _commits(self) -> History:
        if self._log is None:
            self._log = History(self.index)
        return self._log


__all__ = ["FACETS", "Desk", "Facet"]
