"""What kind of change a function had. A change of comments or layout cannot explain a failure, whatever its date."""

from __future__ import annotations

import ast
import io
import re
import textwrap
import tokenize
from typing import Any, Literal

from gefi_model.adapters.repo.query import Index, QueryError

Change = Literal["added", "removed", "signature", "body", "comments_or_layout"]
_COMMENT = r"//[^\n]*|/\*.*?\*/"
_SCRIPT = re.compile(
    _COMMENT + r"|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`|\n|[^\S\n]+|[\w$]+|.", re.DOTALL
)
# A string may run over lines, and `'a` is a lifetime. Only a closed quote around one character is a string of its own.
_RUST = re.compile(
    _COMMENT
    + r"|\b(?:b|c)?r(?P<hash>#*)\".*?\"(?P=hash)|\"(?:\\.|[^\"\\])*\"|'(?:\\[^\n']{1,10}|\\'|[^'\\\n])'"
    + r"|\n|[^\S\n]+|[\w$]+|.",
    re.DOTALL,
)
_MARKUP = re.compile(r"</|/>")
_QUOTED = re.compile(r"[bc]?r?#*[\"'`].")
_REGEX_START = re.compile(r"(?:^|[(,=:\[!&|?{};]|\breturn|=>)\s*/(?![/*])", re.MULTILINE)


def identifiers(path: str, text: str) -> set[str]:
    """Lexical leads for a language whose indexed call edges may be incomplete."""
    if path.endswith(".py"):
        try:
            return {t.string for t in tokenize.generate_tokens(io.StringIO(textwrap.dedent(text)).readline)
                    if t.type == tokenize.NAME}  # fmt: skip
        except (tokenize.TokenError, IndentationError):
            return set()
    tokens = _RUST if path.endswith(".rs") else _SCRIPT
    return {m[0] for m in tokens.finditer(text) if re.fullmatch(r"[A-Za-z_$][\w$]*", m[0])}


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


def _other(text: str, rust: bool) -> tuple[str, str] | None:
    """Code lines without comments and indentation, and strings as they are. None on any doubt what is a comment.

    Doubt comes from a regular expression, from a quote that does not close, and from the text between JSX tags, in
    which `//` is no comment and quotes are no strings.
    """
    if not rust and _REGEX_START.search(text):
        return None
    markup = not rust and _MARKUP.search(text) is not None
    out: list[str] = []
    for found in (_RUST if rust else _SCRIPT).finditer(text):
        t = found[0]
        if t.startswith(("//", "/*")):
            if markup and not (t.startswith("/*") and out and out[-1] == "{"):
                return None
            out.append("\n" * t.count("\n") + " ")
        elif t in ('"', "`") or (t == "'" and not rust):
            return None
        elif len(t) > 1 and _QUOTED.match(t):
            if t.startswith("`") and t.count("${") > t.count("}"):
                return None  # A template inside a template: the quotes no longer pair up.
            out.append("".join(f"\\u{ord(c):04x}" if c.isspace() else c for c in t))
        else:
            out.append(t)
    lines = [line.strip() if markup else " ".join(line.split()) for line in "".join(out).split("\n")]
    code = "\n".join(line for line in lines if line)
    head = re.split(r"\{|=>", code, maxsplit=1)
    return code, head[0] if len(head) > 1 else ""


def compare(path: str, before: str, after: str) -> Change:
    """`body` whenever it is not certain that less changed."""
    old, new = (
        _python(text) if path.endswith(".py") else _other(text, path.endswith(".rs")) for text in (before, after)
    )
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
