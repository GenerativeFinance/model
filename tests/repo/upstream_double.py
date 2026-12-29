"""Test double for the upstream indexer, so index tests run where no GeFi clone exists (CI).

It covers only the syntax the synthetic product uses. Each test also runs against the real pinned package when
GEFI_MODEL_PRODUCT_REPO is set; the two must agree on every assertion. Its results are never evidence about GeFi.
"""

from __future__ import annotations

import ast
import fnmatch
import posixpath
import re
from typing import Any

from gefi_model.adapters.repo.files import seal
from gefi_model.adapters.repo.git import Git

LANG = {".ts": "typescript", ".tsx": "typescript", ".mjs": "typescript", ".py": "python", ".sql": "sql", ".rs": "rust"}
TS = re.compile(r"^(export )?(?:async )?(function|const|class|interface|type) (\w+)")
SQL = re.compile(r'^CREATE TABLE "?(\w+)"?')


def _python_symbols(path: str, lines: list[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def add(node: Any, name: str, kind: str, holder: str | None) -> None:
        full = f"{holder}.{name}" if holder else name
        body = "\n".join(lines[node.lineno - 1 : node.end_lineno])
        out.append(
            {
                "name": name, "qualname": full, "kind": kind, "container": holder, "startLine": node.lineno,
                "endLine": node.end_lineno, "exported": False, "digest": seal({"b": body})["digest"],
                "signature": lines[node.lineno - 1], "id": f"{path}#{full}@{kind}",
            }
        )  # fmt: skip

    for node in ast.parse("\n".join(lines)).body:
        if isinstance(node, ast.FunctionDef):
            add(node, node.name, "function", None)
        elif isinstance(node, ast.ClassDef):
            add(node, node.name, "class", None)
            for item in node.body:
                if isinstance(item, ast.FunctionDef):
                    add(item, item.name, "method", node.name)
        elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            add(node, node.targets[0].id, "variable", None)
    return out


def _python_edges(path: str, text: str, symbols: dict[str, Any]) -> list[dict[str, Any]]:
    """Absolute imports looked up in the file's own folder and those above it, and calls of imported names."""
    out: list[dict[str, Any]] = []
    local: dict[str, tuple[str, str]] = {}
    tree = ast.parse(text)
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            module, names = str(node.module), [(a.name, a.asname or a.name) for a in node.names]
        elif isinstance(node, ast.Import):
            module, names = node.names[0].name, [("*module*", node.names[0].name)]
        else:
            continue
        folder, target = posixpath.dirname(path), None
        while folder and target is None:
            place = f"{folder}/{module.replace('.', '/')}.py"
            target, folder = (place if place in symbols else None), posixpath.dirname(folder)
        shown = [{"imported": a, "local": b} for a, b in names]
        edge = {"from": path, "kind": "import", "line": node.lineno, "names": shown, "specifier": module}
        out.append({**edge, "status": "resolved", "to": target} if target else {**edge, "status": "external"})
        local.update({b: (target, a) for a, b in names if target})
    for holder in symbols[path]:
        for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)):
            name = call.func.id  # type: ignore[attr-defined]
            if name not in local or not holder["startLine"] <= call.lineno <= holder["endLine"]:
                continue
            target, imported = local[name]
            known = next((s for s in symbols[target] if s["name"] == imported), None)
            if known and holder["kind"] != "class":
                out.append(
                    {
                        "from": path, "kind": "call", "line": call.lineno, "specifier": "", "status": "resolved",
                        "names": [{"imported": imported, "local": name}], "to": target, "toSymbol": known["id"],
                        "caller": holder["id"],
                    }
                )  # fmt: skip
    return out


def _symbols(path: str, language: str, lines: list[str]) -> list[dict[str, Any]]:
    if language == "python":
        return _python_symbols(path, lines)
    out = []
    for number, line in enumerate(lines, 1):
        if language == "sql":
            m = SQL.match(line)
            kind, name = ("table", m[1]) if m else ("", "")
        else:
            m = TS.match(line)
            kind, name = ({"const": "constant"}.get(m[2], m[2]), m[3]) if m else ("", "")
        if not m:
            continue
        end = number
        if not line.rstrip().endswith((";", "}")):
            closers = ("}", "});", ");")
            end = next((n for n in range(number + 1, len(lines) + 1) if lines[n - 1] in closers), number)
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
    """What the store uses of `Bridge`."""

    identity = "double"

    def __init__(self) -> None:
        self.previous: list[str | None] = []

    def call(self, operation: str, request: dict[str, Any], **_: Any) -> dict[str, Any]:
        assert operation == "index"
        self.previous.append(request["previous"])
        git, commit = Git(request["repo"]), request["commit"]
        excluded = request.get("exclude", ())
        tree = {
            path: entry
            for path, entry in git.ls_tree(commit).items()
            if not any(fnmatch.fnmatchcase(path, pattern) for pattern in excluded)
        }
        contents = git.blobs(b for _, b in tree.values())
        text = {p: contents[b].decode(errors="replace") for p, (_, b) in tree.items()}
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
            if path.endswith(".py"):
                edges += _python_edges(path, text[path], symbols)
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
