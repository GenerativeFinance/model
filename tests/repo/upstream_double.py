"""Test double for the upstream indexer, so index tests run where no GeFi clone exists (CI).

It covers only the syntax the synthetic product uses. Each test also runs against the real pinned package when
GEFI_MODEL_PRODUCT_REPO is set; the two must agree on every assertion. Its results are never evidence about GeFi.
"""

from __future__ import annotations

import posixpath
import re
from typing import Any

from gefi_model.adapters.repo.files import seal
from gefi_model.adapters.repo.git import Git

LANG = {".ts": "typescript", ".tsx": "typescript", ".mjs": "typescript", ".py": "python", ".sql": "sql"}
TS = re.compile(r"^(export )?(?:async )?(function|const|class|interface|type) (\w+)")
PY = re.compile(r"^(def|class) (\w+)")
SQL = re.compile(r'^CREATE TABLE "?(\w+)"?')


def _symbols(path: str, language: str, lines: list[str]) -> list[dict[str, Any]]:
    out = []
    for number, line in enumerate(lines, 1):
        if language == "sql":
            m = SQL.match(line)
            kind, name = ("table", m[1]) if m else ("", "")
        elif language == "python":
            m = PY.match(line)
            kind, name = ({"def": "function"}.get(m[1], m[1]), m[2]) if m else ("", "")
        else:
            m = TS.match(line)
            kind, name = ({"const": "constant"}.get(m[2], m[2]), m[3]) if m else ("", "")
        if not m:
            continue
        end = number
        if not line.rstrip().endswith((";", "}")):
            closers = ("}", "});", ");")
            end = next((n for n in range(number + 1, len(lines) + 1) if lines[n - 1] in closers), number)
            if language == "python":
                end = (
                    next((n for n in range(number + 1, len(lines) + 1) if not lines[n - 1].startswith(" ")), number + 1)
                    - 1
                )
        body = "\n".join(lines[number - 1 : end])
        out.append(
            {
                "name": name, "qualname": name, "kind": kind, "container": None, "startLine": number, "endLine": end,
                "exported": bool(line.startswith("export")), "digest": seal({"b": body})["digest"], "signature": line,
                "id": f"{path}#{name}@{kind}",
            }
        )  # fmt: skip
    return out


class DoubleBridge:
    """The one operation of `Bridge` that the store calls."""

    def __init__(self) -> None:
        self.previous: list[str | None] = []

    def call(self, operation: str, request: dict[str, Any], **_: Any) -> dict[str, Any]:
        assert operation == "index"
        self.previous.append(request["previous"])
        git, commit = Git(request["repo"]), request["commit"]
        tree = git.ls_tree(commit)
        text = {p: git.blobs([b])[b].decode() for p, (_, b) in tree.items()}
        files: list[dict[str, Any]] = []
        edges: list[dict[str, Any]] = []
        routes: list[dict[str, Any]] = []
        for path in sorted(tree):
            language = LANG.get(posixpath.splitext(path)[1])
            lines = text[path].removesuffix("\n").split("\n")
            files.append(
                {
                    "path": path, "mode": tree[path][0], "blob": tree[path][1], "language": language,
                    "status": "ok" if language else "not_indexed:language", "lineCount": len(lines),
                    "symbols": _symbols(path, language, lines) if language else [],
                }
            )  # fmt: skip
        symbols = {f["path"]: f["symbols"] for f in files}
        for path in sorted(tree):
            if LANG.get(posixpath.splitext(path)[1]) != "typescript":
                continue
            edges += self._typescript(path, text[path].split("\n"), symbols)
            for m in re.finditer(r"^\s*app\.(get|post)\(\"([^\"]+)\"", text[path], re.M):
                line = text[path].count("\n", 0, m.start(2)) + 1
                end = next(
                    n for n, x in enumerate(text[path].split("\n"), 1) if n >= line and x.rstrip().endswith("});")
                )
                routes.append(
                    {
                        "method": m[1].upper(), "path": m[2], "pathStatus": "literal", "file": path, "line": line,
                        "endLine": end, "contracts": [],
                    }
                )  # fmt: skip
        return {
            "index": seal({"files": files}),
            "graph": seal(
                {"edges": edges, "limitations": [], "pythonRoots": [], "ownership": {"status": "no_codeowners_file"}}
            ),
            "routes": seal({"routes": routes, "limitations": []}),
            "migrations": seal({"sets": self._migrations(text, symbols, tree), "limitations": []}),
            "cachedRecords": None,
            "upstream": {"commit": commit, "network": "double"},
        }

    def _typescript(self, path: str, lines: list[str], symbols: dict[str, Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for number, line in enumerate(lines, 1):
            m = re.match(r'import \{ ([\w, ]+) \} from "([^"]+)"', line)
            if not m:
                continue
            names = [{"imported": n.strip(), "local": n.strip()} for n in m[1].split(",")]
            edge: dict[str, Any] = {"from": path, "kind": "import", "line": number, "names": names, "specifier": m[2]}
            if not m[2].startswith("."):
                out.append({**edge, "status": "external", "via": "declared-dependency"})
                continue
            stem = posixpath.normpath(posixpath.join(posixpath.dirname(path), m[2])).removesuffix(".js")
            target = next((stem + e for e in (".ts", ".tsx") if stem + e in symbols), None)
            if target is None:
                out.append({**edge, "status": "unresolved", "reason": "relative_target_missing"})
                continue
            out.append({**edge, "status": "resolved", "to": target, "via": "relative"})
            for name in names:
                known = next((s for s in symbols[target] if s["name"] == name["imported"]), None)
                for at, use in enumerate(lines, 1):
                    if known and re.search(rf"\b{name['local']}\(", use):
                        holder = next((s for s in symbols[path] if s["startLine"] <= at <= s["endLine"]), None)
                        out.append(
                            {
                                "from": path, "kind": "call", "line": at, "names": [name], "specifier": m[2],
                                "status": "resolved", "to": target, "toSymbol": known["id"], "via": "relative",
                                "caller": holder["id"] if holder else None,
                            }
                        )  # fmt: skip
        return out

    def _migrations(self, text: dict[str, str], symbols: dict[str, Any], tree: dict[str, Any]) -> list[dict[str, Any]]:
        groups: dict[str, dict[str, Any]] = {}
        for path in sorted(p for p in text if p.endswith(".sql")):
            group = groups.setdefault(
                posixpath.dirname(path), {"dir": posixpath.dirname(path), "dialect": "postgresql", "tables": {},
                                        "migrations": []}
            )  # fmt: skip
            tag = posixpath.basename(path).removesuffix(".sql")
            group["migrations"].append(
                {"position": len(group["migrations"]), "tag": tag, "file": path, "blob": tree[path][1]}
            )
            for s in symbols[path]:
                mentions = [
                    {
                        "file": p,
                        "lines": [n for n, x in enumerate(t.split("\n"), 1) if re.search(rf"\b{s['name']}\b", x)],
                    }
                    for p, t in sorted(text.items())
                    if ".test." in p and re.search(rf"\b{s['name']}\b", t)
                ]
                columns = re.findall(
                    r'^\s+"?(\w+)"? \w', "\n".join(text[path].split("\n")[s["startLine"] : s["endLine"]]), re.M
                )
                group["tables"][s["name"]] = {
                    "columns": {c: {} for c in columns}, "testMentions": mentions,
                    "definedAt": {"file": path, "line": s["startLine"]},
                }  # fmt: skip
        return list(groups.values())
