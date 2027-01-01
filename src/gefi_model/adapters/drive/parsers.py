"""Turn one untrusted document into plain text blocks, in a separate process with hard limits.

Nothing in a document is run or followed: no macros, formulas, links or external relationships. Only the standard
library is used, except for PDF, which needs the optional `pypdf`.
"""

from __future__ import annotations

import contextlib
import csv
import importlib
import io
import json
import os
import re
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from gefi_model.knowledge.cells import formula_risk

MAX_EXPANDED = 64 * 1024 * 1024
MAX_ENTRIES = 5_000
MAX_BLOCKS = 100_000
MAX_TEXT = 8 * 1024 * 1024
CPU_SECONDS = 20
MEMORY = 1024 * 1024 * 1024
WALL_SECONDS = 40
_DENIED = ("socket.", "subprocess.", "os.", "shutil.", "ctypes.", "pty.")
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_TRUE = ("1", "true")
_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


class ParseError(ValueError):
    """The document cannot be read. The message is a stable code."""


@dataclass(frozen=True)
class Block:
    """One paragraph, page or row. `value` says exactly where it is."""

    kind: str
    value: str
    text: str
    heading: str = ""
    flags: tuple[str, ...] = ()
    source_text: str | None = None  # Additional text for the holdout check, never indexed.


def slug(title: str, seen: dict[str, int]) -> str:
    """GitHub-style anchor. A repeated heading gets -1, -2 and so on."""
    base = re.sub(r"[^\w\- ]", "", title.strip().casefold()).replace(" ", "-")[:200] or "section"
    count = seen.get(base, 0)
    seen[base] = count + 1
    return f"{base}-{count}" if count else base


def _text(raw: bytes) -> str:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ParseError("malformed_text") from None
    if "\0" in text:
        raise ParseError("malformed_text")
    return text


def markdown(raw: bytes) -> Iterator[Block]:
    seen: dict[str, int] = {}
    heading, start, fence = "", 0, ""
    pending: list[str] = []
    comment = hidden = False

    def flush(end: int) -> Iterator[Block]:
        text = "\n".join(pending).strip()
        if text:
            flags = ("hidden_text",) if hidden else ()
            yield Block("lines", f"{start}-{end}", text, heading, flags)
        pending.clear()

    # Not `splitlines`, which also cuts at form feeds and U+2028, so that line numbers would not match an editor.
    lines = re.split(r"\r\n|\r|\n", _text(raw))
    for number, line in enumerate(lines, 1):
        within = comment
        if not fence:
            comment = line.rfind("<!--") > line.rfind("-->") or (comment and "-->" not in line)
        unseen = within or "<!--" in line
        marker = None if within else re.match(r" {0,3}(`{3,}|~{3,})", line)
        if marker and (not fence or line.strip().startswith(fence)):
            fence = "" if fence else marker[1]
        title = None if fence else re.match(r" {0,3}#{1,6}\s+(.+?)\s*#*\s*$", line)
        if title or (not line.strip() and not fence):
            yield from flush(number - 1)
        if title:
            heading = slug("" if unseen else title[1], seen)
        if line.strip() or fence:
            if not pending:
                start, hidden = number, False
            hidden |= unseen
            pending.append(line)
    yield from flush(len(lines))


def rows(raw: bytes) -> Iterator[Block]:
    try:
        for number, cells in enumerate(csv.reader(io.StringIO(_text(raw)), strict=True), 1):
            yield from _row("", number, dict(enumerate(cells)), ())
    except csv.Error:
        raise ParseError("malformed_csv") from None


def _column(index: int) -> str:
    name = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        name = chr(65 + rest) + name
    return name


def _row(sheet: str, number: int, cells: dict[int, str], flags: tuple[str, ...]) -> Iterator[Block]:
    filled = {index: text for index, text in sorted(cells.items()) if text.strip()}
    if not filled:
        return
    prefix = "" if not sheet else sheet + "!" if re.fullmatch(r"\w+", sheet) else "'" + sheet.replace("'", "''") + "'!"
    value = f"{prefix}{_column(min(filled))}{number}:{_column(max(filled))}{number}"
    if any(formula_risk(text) for text in filled.values()):
        flags = (*flags, "formula_text")
    yield Block("range", value, " | ".join(filled.values()), sheet, flags)


def _archive(raw: bytes) -> zipfile.ZipFile:
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except (zipfile.BadZipFile, ValueError, NotImplementedError):
        raise ParseError("malformed_archive") from None
    entries = archive.infolist()
    names = [entry.filename for entry in entries]
    if len(entries) > MAX_ENTRIES or sum(entry.file_size for entry in entries) > MAX_EXPANDED:
        raise ParseError("archive_too_large")
    if len(set(names)) != len(names) or any(entry.flag_bits & 1 for entry in entries):
        raise ParseError("malformed_archive")
    if any("vbaproject" in name.casefold() for name in names):
        raise ParseError("macro_document")
    return archive


def _xml(archive: zipfile.ZipFile, name: str) -> Any:
    try:
        with archive.open(name) as handle:
            raw = handle.read(MAX_EXPANDED + 1)
        # Reading as UTF-8 first means that a DTD cannot hide in another encoding.
        text = _text(raw)
        if len(raw) > MAX_EXPANDED or "<!DOCTYPE" in text or "<!ENTITY" in text:
            raise ParseError("unsafe_xml")
        return ElementTree.fromstring(text)  # noqa: S314 - no DTD can reach this line
    except (KeyError, zipfile.BadZipFile, ElementTree.ParseError, OSError, EOFError, RuntimeError, ValueError) as error:
        raise error if isinstance(error, ParseError) else ParseError("malformed_document") from None


def _word_parts(node: ElementTree.Element) -> Iterator[tuple[str, bool]]:
    if node.tag in (f"{_W}del", f"{_W}moveFrom", f"{_W}p", f"{_W}pPr", f"{_W}rPr"):
        return
    if node.tag == f"{_M}oMath":
        # Preserve Office Math properties and omit deleted text, as for prose.
        equation = deepcopy(node)
        for parent in equation.iter():
            for child in list(parent):
                if child.tag in (f"{_W}del", f"{_W}moveFrom"):
                    parent.remove(child)
        yield ElementTree.tostring(equation, encoding="unicode"), True
    elif node.tag == f"{_W}t":
        yield node.text or "", False
    elif node.tag in (f"{_W}tab", f"{_W}br"):
        yield "\t" if node.tag == f"{_W}tab" else "\n", False
    else:
        for child in node:
            yield from _word_parts(child)


def _word_paragraph(paragraph: ElementTree.Element, number: int) -> Block:
    parts = [part for child in paragraph for part in _word_parts(child)]
    text = "".join(text for text, _ in parts).strip()
    math = any(equation for _, equation in parts)
    changed = any(paragraph.find(f".//{_W}{name}") is not None for name in ("ins", "del", "moveFrom", "moveTo"))
    hidden = paragraph.find(f".//{_W}rPr/{_W}vanish") is not None
    flags = ("hidden_text",) * hidden + ("tracked_change",) * changed + ("office_math",) * math
    # Keep equation tokens available to the guard without the XML markup inserted between them.
    raw = " ".join(node.text or "" for node in paragraph.iter() if node.tag in (f"{_W}t", f"{_M}t")) if math else None
    return Block("paragraph", str(number), text, flags=flags, source_text=raw)


def _word_rows(table: ElementTree.Element) -> list[list[list[ElementTree.Element]]]:
    """Return a rectangular table when Word gives an unambiguous mapping from cells to columns."""
    if any(
        table.find(f".//{_W}{name}") is not None
        for name in (
            "tbl",
            "gridSpan",
            "gridBefore",
            "gridAfter",
            "hMerge",
            "vMerge",
            "sdt",
            "ins",
            "del",
            "moveFrom",
            "moveTo",
        )
    ):
        return []
    rows = [[cell.findall(f"{_W}p") for cell in row.findall(f"{_W}tc")] for row in table.findall(f"{_W}tr")]
    if not rows or not rows[0] or any(len(row) != len(rows[0]) or not all(row) for row in rows):
        return []
    grid = table.findall(f"{_W}tblGrid/{_W}gridCol")
    if grid and len(grid) != len(rows[0]):
        return []
    if sum(len(cell) for row in rows for cell in row) != sum(1 for _ in table.iter(f"{_W}p")):
        return []
    return rows


def _word_table(
    table: ElementTree.Element, number: int, paragraphs: dict[ElementTree.Element, int], heading: str
) -> Iterator[Block]:
    rows = _word_rows(table)
    if not rows:
        for node in table.iter(f"{_W}p"):
            if node in paragraphs:
                block = _word_paragraph(node, paragraphs[node])
                if block.text:
                    yield replace(block, heading=heading, flags=(*block.flags, "table_layout_unresolved"))
        return
    header_rows = [
        i
        for i, row in enumerate(table.findall(f"{_W}tr"))
        if (marker := row.find(f"{_W}trPr/{_W}tblHeader")) is not None
        and marker.get(f"{_W}val", "true") not in ("0", "false", "off")
    ]
    headers: list[str] = []
    for row_number, row in enumerate(rows, 1):
        cells = [[_word_paragraph(node, paragraphs[node]) for node in cell] for cell in row]
        texts = ["\n".join(block.text for block in cell if block.text) for cell in cells]
        if not any(texts):
            continue
        flags = tuple(dict.fromkeys(flag for cell in cells for block in cell for flag in block.flags))
        if row_number == 1 and header_rows == [0] and not flags:
            headers = [text if "\n" not in text and len(text) <= 120 else "" for text in texts]
        display = []
        for col, text in enumerate(texts):
            label = f" ({headers[col]})" if row_number > 1 and headers and headers[col] else ""
            indented = "\n  ".join(text.split("\n"))
            display.append(f"Column {_column(col)}{label}:\n  {indented}")
        raw = "\n".join(block.source_text or block.text for cell in cells for block in cell)
        value = f"T{number}!A{row_number}:{_column(len(cells) - 1)}{row_number}"
        yield Block("range", value, "\n".join(display), heading, (*flags, "word_table_row"), raw)


def docx(raw: bytes) -> Iterator[Block]:
    root = _xml(_archive(raw), "word/document.xml")
    # A fallback repeats the text of the drawing beside it.
    for parent in list(root.iter()):
        for child in [c for c in parent if c.tag == _FALLBACK]:
            parent.remove(child)
    deleted = {child for node in root.iter() if node.tag in (f"{_W}del", f"{_W}moveFrom") for child in node.iter()}
    # Count omitted paragraphs as well, so prose locators still point to the original document positions.
    paragraphs = {p: number for number, p in enumerate(root.iter(f"{_W}p"), 1) if p not in deleted}
    seen: dict[str, int] = {}
    heading, number = "", 0
    consumed: set[ElementTree.Element] = set()
    for node in root.iter():
        if node in consumed or node in deleted:
            continue
        if node.tag == f"{_W}tbl":
            number += 1
            consumed.update(node.iter())
            yield from _word_table(node, number, paragraphs, heading)
        elif node in paragraphs:
            block = _word_paragraph(node, paragraphs[node])
            if not block.text:
                continue
            style = node.find(f"{_W}pPr/{_W}pStyle")
            if style is not None and re.match(r"(heading|title)", style.get(f"{_W}val", ""), re.IGNORECASE):
                heading = slug("" if "hidden_text" in block.flags else block.text, seen)
            yield replace(block, heading=heading)


def _cell(cell: Any, shared: list[str]) -> str:
    value = cell.findtext(f"{_S}v") or ""
    if cell.get("t") == "s":
        index = _sheet_integer(value, 0, len(shared) - 1)
        return shared[index]
    if cell.get("t") == "inlineStr":
        return "".join(node.text or "" for node in cell.iter(f"{_S}t"))
    return value


def _sheet_integer(value: str, minimum: int, maximum: int) -> int:
    if re.fullmatch(r"[0-9]{1,7}", value) and minimum <= (number := int(value)) <= maximum:
        return number
    raise ParseError("malformed_document")


def _hidden_columns(item: Any) -> range:
    first = _sheet_integer(item.get("min", ""), 1, 16_384)
    last = _sheet_integer(item.get("max", ""), first, 16_384)
    return range(first, last + 1)


def xlsx(raw: bytes) -> Iterator[Block]:
    """Rows with the values that were saved. Formulas are never evaluated or copied; dates are serial numbers."""
    archive = _archive(raw)
    shared: list[str] = []
    if "xl/sharedStrings.xml" in archive.namelist():
        items = _xml(archive, "xl/sharedStrings.xml").iter(f"{_S}si")
        shared = ["".join(node.text or "" for node in item.iter(f"{_S}t")) for item in items]
    targets = {rel.get("Id"): rel for rel in _xml(archive, "xl/_rels/workbook.xml.rels")}
    names: set[str] = set()
    for sheet in _xml(archive, "xl/workbook.xml").iter(f"{_S}sheet"):
        rel = targets.get(sheet.get(f"{_R}id"))
        if rel is None or rel.get("TargetMode") == "External":
            raise ParseError("malformed_document")
        name = sheet.get("name", "")
        if not name or name.casefold() in names:
            raise ParseError("malformed_document")
        names.add(name.casefold())
        whole = sheet.get("state", "visible") != "visible"
        page = _xml(archive, "xl/" + rel.get("Target", "").removeprefix("/xl/"))
        columns = [_hidden_columns(item) for item in page.iter(f"{_S}col") if item.get("hidden") in _TRUE]
        seen_rows: set[int] = set()
        for row in page.iter(f"{_S}row"):
            number = _sheet_integer(row.get("r", ""), 1, 1_048_576)
            if number in seen_rows:
                raise ParseError("malformed_document")
            seen_rows.add(number)
            cells, computed = {}, False
            for cell in row.iter(f"{_S}c"):
                where = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", cell.get("r", ""))
                if where is None or where[2] != row.get("r"):
                    raise ParseError("malformed_document")
                index = 0
                for letter in where[1]:
                    index = index * 26 + ord(letter) - 64
                if index > 16_384 or index - 1 in cells:
                    raise ParseError("malformed_document")
                cells[index - 1] = _cell(cell, shared)
                computed |= cell.find(f"{_S}f") is not None
            covered = any(index + 1 in span for index, text in cells.items() if text.strip() for span in columns)
            unseen = whole or covered or row.get("hidden") in _TRUE
            flags = ("hidden_text",) * unseen + ("saved_formula_result",) * computed
            yield from _row(name, number, cells, flags)


def pdf(raw: bytes) -> Iterator[Block]:
    try:
        library = importlib.import_module("pypdf")
    except ImportError:
        raise ParseError("pdf_support_unavailable") from None
    try:
        reader = library.PdfReader(io.BytesIO(raw), strict=False)
        if reader.is_encrypted:
            raise ParseError("encrypted_document")
        for number, page in enumerate(reader.pages, 1):
            text = page.extract_text().strip()
            if text:
                yield Block("page", str(number), text)
    except ParseError:
        raise
    except Exception:  # noqa: BLE001 - a damaged file can fail anywhere inside the library
        raise ParseError("malformed_document") from None


PARSERS = {
    "text/markdown": markdown,
    "text/csv": rows,
    "application/pdf": pdf,
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": docx,
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": xlsx,
}


def parse(raw: bytes, media_type: str) -> list[Block]:
    """Parse in this process. Importers call `parse_isolated` instead."""
    if media_type not in PARSERS:
        raise ParseError("media_type_unsupported")
    blocks: list[Block] = []
    size = 0
    for block in PARSERS[media_type](raw):
        size += len(block.text) + len(block.heading) + len(block.value) + len(block.source_text or "")
        if len(blocks) >= MAX_BLOCKS or size > MAX_TEXT:
            raise ParseError("document_too_large")
        blocks.append(block)
    if not blocks:
        raise ParseError("document_empty")
    return blocks


def _worker() -> None:
    import resource

    raw = sys.stdin.buffer.read()
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    with contextlib.suppress(ValueError, OSError):  # macOS does not support this limit
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))

    def hook(event: str, args: tuple[Any, ...]) -> None:
        # Reading stays possible, because imports need it. Every other `os` event changes something.
        writes = event == "open" and isinstance(args[2], int) and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)
        if writes or (event.startswith(_DENIED) and event not in ("os.listdir", "os.scandir")):
            raise PermissionError(event)

    sys.addaudithook(hook)
    try:
        result: dict[str, Any] = {"blocks": [asdict(block) for block in parse(raw, sys.argv[1])]}
    except ParseError as error:
        result = {"error": str(error)}
    except (MemoryError, RecursionError):
        result = {"error": "document_too_large"}
    sys.stdout.write(json.dumps(result))


def parse_isolated(raw: bytes, media_type: str) -> list[Block]:
    """Parse in a child with no environment, bounded memory and time, and no network, processes or file writes.

    The child is a guard against hostile files, not a sandbox: it runs as the same user. See docs/drive-import.md.
    """
    root = str(Path(__file__).resolve().parents[3])
    code = f"import sys; sys.path.insert(0, {root!r}); from {__name__} import _worker; _worker()"
    try:
        done = subprocess.run(  # noqa: S603 - fixed interpreter and code, and the media type is only compared
            [sys.executable, "-I", "-B", "-c", code, media_type],
            input=raw,
            capture_output=True,
            timeout=WALL_SECONDS,
            env={},
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise ParseError("parser_timed_out") from None
    if done.returncode != 0:
        raise ParseError("parser_failed")
    result = json.loads(done.stdout)
    if "error" in result:
        raise ParseError(result["error"])
    return [Block(**{**block, "flags": tuple(block["flags"])}) for block in result["blocks"]]
