"""What kind of change a function had. A change of comments or layout cannot explain a failure, whatever its date."""

from __future__ import annotations

import ast
import re
import textwrap
from typing import Any, Literal

from gefi_model.adapters.repo.query import Index, QueryError

Change = Literal["added", "removed", "signature", "body", "comments_or_layout"]
_TOKEN = re.compile(
    r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`|\n|[^\S\n]+|[\w$]+|.", re.DOTALL
)
_REGEX_START = re.compile(r"(?:^|[(,=:\[!&|?{};]|\breturn|=>)\s*/(?![/*])", re.MULTILINE)


def _texts(index: Index, path: str) -> dict[str, str]:
    rows = index.db.execute(
        'SELECT s.qualname,s.start,s."end" FROM symbols s JOIN files f ON f.id=s.file WHERE f.path=? '
        "ORDER BY s.id DESC",
        (path,),
    ).fetchall()
    out = {}
    for name, start, end in rows:
        try:
            out[str(name)] = index.lines(path, start, end).decode("utf-8", "replace")
        except QueryError:
            continue
    return out


def _python(text: str) -> tuple[str, str] | None:
    try:
        body = ast.parse(textwrap.dedent(text)).body
    except (SyntaxError, ValueError):
        return None
    if len(body) != 1:
        return None
    node = body[0]
    head = (
        ast.dump(node.args) + ast.dump(node.returns or ast.Pass())
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        else ""
    )
    return ast.dump(node), head


def _other(text: str) -> tuple[str, str] | None:
    """Code lines without comments and indentation. None when a regular expression could hide a comment sign."""
    if _REGEX_START.search(text):
        return None
    plain = "".join(t if not t.startswith(("//", "/*")) else "\n" * t.count("\n") + " " for t in _TOKEN.findall(text))
    lines = [" ".join(line.split()) for line in plain.split("\n")]
    code = "\n".join(line for line in lines if line)
    head = re.split(r"\{|=>", code, maxsplit=1)
    return code, head[0] if len(head) > 1 else ""


def compare(path: str, before: str, after: str) -> Change:
    """`body` whenever it is not certain that less changed."""
    read = _python if path.endswith(".py") else _other
    old, new = read(before), read(after)
    if old is None or new is None:
        return "body"
    if old[0] == new[0]:
        return "comments_or_layout"
    return "signature" if old[1] != new[1] else "body"


def symbol_changes(good: Index | None, bad: Index, path: str) -> list[dict[str, Any]]:
    """Each symbol that differs, with the kind of change. A class is left out when one of its members says why."""
    old, new = (_texts(good, path) if good else {}), _texts(bad, path)
    out: dict[str, Change] = {}
    for name in sorted(old.keys() | new.keys()):
        if name not in new:
            out[name] = "removed"
        elif name not in old:
            out[name] = "added"
        elif old[name] != new[name]:
            out[name] = compare(path, old[name], new[name])
    return [{"symbol": n, "change": c} for n, c in out.items() if not any(other.startswith(n + ".") for other in out)]
