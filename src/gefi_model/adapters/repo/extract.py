"""Extraction for files the upstream index does not read: Markdown, YAML, JSON, TOML, shell, and cross-file text links.

Everything here is lexical. A link found by matching text is `lexical`, never `resolved`, so a reader can tell a proven
edge from a likely one.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

MAX_TEXT = 256 * 1024
WINDOW = 80
LANGUAGES = {
    ".md": "markdown", ".yml": "yaml", ".yaml": "yaml", ".json": "json", ".jsonc": "json",
    ".toml": "toml", ".sh": "shell",
}  # fmt: skip
_CONFIG_JSON = re.compile(
    r"(^|/)(package|tsconfig[\w.-]*|wrangler|turbo|vercel|merge-contract|[\w.-]*contract[\w.-]*|[\w.-]*schema|[\w.-]*config"
    r"|[\w.-]*policy|openapi[\w.-]*)\.jsonc?$"
)
_DATA_JSON = re.compile(r"(^|/)(evidence|fixtures?|results?|snapshots?|expected|node_modules|meta)/")


@dataclass(frozen=True)
class Section:
    kind: str
    name: str
    start: int
    end: int


@dataclass(frozen=True)
class Link:
    kind: str
    line: int
    target: str


def language_of(path: str) -> str | None:
    return LANGUAGES.get(posixpath.splitext(path)[1].lower())


def text_of(data: bytes) -> str | None:
    """The text upstream sees: UTF-8, no byte-order mark, line feeds only. None when it is not text."""
    if len(data) > MAX_TEXT * 4 or b"\x00" in data[:4096]:
        return None
    try:
        return data.decode("utf-8").removeprefix("\ufeff").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return None


def skipped_reason(path: str, size: int) -> str | None:
    """Why the text of a non-code file is not indexed. Evidence and fixture JSON is data, not configuration."""
    language = language_of(path)
    if language is None:
        return "not_indexed:language"
    if size > MAX_TEXT:
        return "skipped:too_large"
    if language == "json" and (not _CONFIG_JSON.search(path) or _DATA_JSON.search(path)):
        return "not_indexed:data"
    return None


def line_count(text: str) -> int:
    return text.count("\n") + (1 if text and not text.endswith("\n") else 0)


def windows(name: str, start: int, end: int, kind: str = "text") -> Iterator[Section]:
    for first in range(start, end + 1, WINDOW):
        yield Section(kind, name, first, min(end, first + WINDOW - 1))


def _pairs(starts: list[tuple[int, str]], end: int) -> list[tuple[tuple[int, str], int]]:
    """Each start with the line on which the next one begins; `end` follows the last."""
    return [(start, starts[n + 1][0] if n + 1 < len(starts) else end) for n, start in enumerate(starts)]


def markdown_sections(text: str) -> list[Section]:
    """One section per heading, down to the next heading of any level. Headings inside code fences are ignored."""
    lines, starts, fence = text.split("\n"), [], None
    total = line_count(text)
    for number, line in enumerate(lines[:total], 1):
        mark = re.match(r" {0,3}(`{3,}|~{3,})", line)
        if mark:
            fence = None if fence and mark[1].startswith(fence) else fence or mark[1]
        elif fence is None and (head := re.match(r" {0,3}(#{1,6})\s+(.+?)\s*#*$", line)):
            starts.append((number, head[2]))
    out: list[Section] = []
    if total and (not starts or starts[0][0] > 1):
        first = starts[0][0] - 1 if starts else total
        if any(line.strip() for line in lines[:first]):
            out += windows("(preamble)", 1, first, "section")
    for (number, title), following in _pairs(starts, total + 1):
        out += windows(title, number, following - 1, "section")
    return out


def yaml_sections(text: str) -> list[Section]:
    """Top-level keys, and each job of a workflow on its own. Indentation only: this is not a YAML parser."""
    lines, total = text.split("\n"), line_count(text)
    tops = [(n, m[1]) for n, line in enumerate(lines[:total], 1) if (m := re.match(r"([\w.-]+|\"[^\"]+\"):", line))]
    out: list[Section] = []
    for (number, key), following in _pairs(tops, total + 1):
        last = following - 1
        jobs = [
            (n, m[1])
            for n in range(number + 1, last + 1)
            if key == "jobs" and (m := re.match(r"  ([A-Za-z_][\w-]*):\s*(#.*)?$", lines[n - 1]))
        ]
        if jobs:
            for (at, job), after in _pairs(jobs, last + 1):
                out.append(Section("job", job, at, after - 1))
        else:
            out += windows(key.strip('"'), number, last, "config")
    return out or list(windows("(document)", 1, total, "config"))


def sections(path: str, text: str) -> list[Section]:
    language, total = language_of(path), line_count(text)
    if not total:
        return []
    if language == "markdown":
        return markdown_sections(text)
    if language == "yaml":
        return yaml_sections(text)
    return list(windows("(document)", 1, total, "config" if language in ("json", "toml") else "text"))


_SEGMENT = r"(?:[\w.@-]|\[[\w.-]+\]|\([\w-]+\))+"  # `[id]` and `(group)` are route folders
_PATHLIKE = re.compile(
    rf"(?<![\w/.\[(-])((?:{_SEGMENT}/)+{_SEGMENT}\.(?:md|tsx?|mts|mjs|cjs|jsx?|json|py|rs|sql|ya?ml|toml|csv|sh))(?![\w/])"
    rf"|(?<=[(\[])((?:{_SEGMENT}/)+{_SEGMENT}\.(?:md|tsx?|mts|mjs|cjs|jsx?|json|py|rs|sql|ya?ml|toml|csv|sh))(?![\w/])"
)
_VARIABLE = re.compile(r"\$(?:\{\{[^}]*\}\}|\{\w+\}|\w+)/")
_MD_LINK = re.compile(r"\]\((?!https?:|#|/|mailto:)([^)\s#]+)")


def path_links(text: str) -> list[Link]:
    """Repository paths named by a document or workflow, as written and deduplicated per line."""
    found = set()
    for number, line in enumerate(text.split("\n"), 1):
        if len(line) > 4000:
            continue
        cleaned = _VARIABLE.sub(" ", re.sub(r"https?://\S+", " ", line))
        for match in _MD_LINK.finditer(line):
            found.add((number, match[1]))
        for match in _PATHLIKE.finditer(cleaned):
            found.add((number, match[1] or match[2]))
    return [Link("path-ref", number, target) for number, target in sorted(found)]


_LITERAL = re.compile(rf"([\"'`])((?:{_SEGMENT}/)+{_SEGMENT}\.(?:json|jsonc|sql|py|sh|ya?ml|toml|csv|rs|ts|mjs))\1")
_MODULE = re.compile(
    r"\bimport_module\(\s*[\"']([A-Za-z_][\w.]*)[\"']"  # importlib
    r"|[\"']-m[\"']\s*,\s*[\"']([A-Za-z_][\w.]*)[\"']"  # an argument list
    r"|\bpython3?(?:\s+-[A-Za-z]+)*\s+-m\s+([A-Za-z_][\w.]*)"  # a command line
)


def literal_links(text: str) -> list[Link]:
    """Files that code names in a string, such as a schema it reads or a script it starts."""
    rows = [(n, line) for n, line in enumerate(text.split("\n"), 1) if "/" in line and len(line) <= 4000]
    return [Link("file-ref", *found) for found in sorted({(n, m[2]) for n, x in rows for m in _LITERAL.finditer(x)})]


def module_links(text: str) -> list[Link]:
    """Python modules that are loaded or started by a name in a string or a command."""
    if "-m" not in text and "import_module" not in text:
        return []
    found = {(text.count("\n", 0, m.start()) + 1, m[1] or m[2] or m[3]) for m in _MODULE.finditer(text)}
    return [Link("module-ref", *item) for item in sorted(found)]


def modules(paths: Iterable[str]) -> dict[str, list[str]]:
    """{last name of a module: its files}, for `resolve_module`."""
    out: dict[str, list[str]] = {}
    for path in sorted(p for p in paths if p.endswith(".py")):
        parts = path.removesuffix(".py").split("/")
        last = parts[-2] if parts[-1] in ("__init__", "__main__") and len(parts) > 1 else parts[-1]
        out.setdefault(last, []).append(path)
    return out


def resolve_module(name: str, known: dict[str, list[str]]) -> str | None:
    """The only file that such a module can be. A name with several candidates stays open."""
    inner = "/" + name.replace(".", "/")
    files = known.get(name.rsplit(".", 1)[-1], ())
    for end in (".py", "/__main__.py", "/__init__.py"):
        if found := [p for p in files if ("/" + p).endswith(inner + end)]:
            return found[0] if len(found) == 1 else None
    return None


def suffixes(paths: Iterable[str]) -> dict[str, str | None]:
    """{last two segments: the only path that ends with them, or None when several do}."""
    out: dict[str, str | None] = {}
    for path in paths:
        key = "/".join(path.split("/")[-2:])
        out[key] = None if key in out else path
    return out


def resolve_path(
    origin: str, target: str, paths: frozenset[str], folders: frozenset[str], ends: dict[str, str | None]
) -> tuple[str | None, str]:
    """(file or folder, rule). Tried from the document's folder outwards, then as the only path with that ending."""
    folder = posixpath.dirname(origin)
    while True:
        candidate = posixpath.normpath(posixpath.join(folder, target))
        if candidate in paths:
            return candidate, "relative" if folder == posixpath.dirname(origin) else "ancestor"
        if candidate in folders:
            return candidate, "folder"
        if not folder:
            break
        folder = posixpath.dirname(folder)
    if (under := posixpath.normpath(posixpath.join("platform", target))) in paths:
        return under, "platform"
    found = ends.get("/".join(target.split("/")[-2:]))
    if found and "/" in target and found.endswith("/" + target.lstrip("./")):
        return found, "only_match"
    return None, "no_such_path"


_HTTP = re.compile(r"[\"'`](/(?:v\d+|api)/[^\"'`\s?#]{1,200})([\"']\s*\+)?")
_TABLE = re.compile(r"\b(?:pgTable|sqliteTable)\(\s*[\"'](\w+)[\"']")


def http_links(text: str) -> list[Link]:
    """API paths in string literals. `${...}`, or what is joined on after a final slash, is one path parameter."""

    def path(m: re.Match[str]) -> str:
        text = re.sub(r"\$\{[^}]*\}?", ":p", m[1])
        return text + ":p" if m[2] and text.endswith("/") else text.rstrip("/")

    out = []
    for number, line in enumerate(text.split("\n"), 1):
        if len(line) <= 4000 and ("/v" in line or "/api/" in line):
            out += [Link("http-ref", number, path(m)) for m in _HTTP.finditer(line)]
    return out


def table_links(text: str) -> list[Link]:
    return [Link("table-map", text.count("\n", 0, m.start()) + 1, m[1]) for m in _TABLE.finditer(text)]


def route_key(path: str) -> tuple[str, ...]:
    """Path segments with every parameter written the same way, so `/v1/runs/:id` and `/v1/runs/${id}` compare equal."""
    return tuple("*" if s.startswith((":", "{")) else s for s in path.strip("/").split("/"))


def workflow_jobs(text: str) -> list[dict[str, Any]]:
    """Job id, display name, `needs`, reusable workflow and span, read by indentation."""
    lines, out = text.split("\n"), []
    for section in yaml_sections(text):
        if section.kind != "job":
            continue
        body = lines[section.start : section.end]

        def field(name: str, rows: list[str] = body) -> str | None:
            return next((m[1].strip() for r in rows if (m := re.match(rf"    {name}:\s*(.+?)\s*$", r))), None)

        needs = field("needs") or ""
        out.append(
            {
                "job": section.name,
                "name": (field("name") or "").strip("\"'") or None,
                "needs": sorted(set(re.findall(r"[A-Za-z_][\w-]*", needs))),
                "uses": field("uses"),
                "start": section.start,
                "end": section.end,
            }
        )
    return out


def package_scripts(text: str) -> dict[str, str]:
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    scripts = value.get("scripts") if isinstance(value, dict) else None
    return {k: v for k, v in scripts.items() if isinstance(v, str)} if isinstance(scripts, dict) else {}
