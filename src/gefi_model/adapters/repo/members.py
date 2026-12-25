"""Optional Tree-sitter pass for TypeScript class members.

The upstream scanner records top-level declarations only. At the pinned commit that leaves 707 class methods without a
symbol of their own; the class span still covers their text. This pass adds them when `tree_sitter` and
`tree_sitter_typescript` are installed. They are not project dependencies. The index records whether the pass ran, so an
index with members never compares equal to one without.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Any

Extractor = Callable[[str, bytes], list[tuple[str, str, int, int]]]


def load() -> tuple[Extractor | None, str]:
    """(extractor, description). The extractor returns (class, method, first line, last line) for each method."""
    try:
        core: Any = importlib.import_module("tree_sitter")
        grammar: Any = importlib.import_module("tree_sitter_typescript")
    except ImportError:
        return None, "not_installed"
    parsers = {
        False: core.Parser(core.Language(grammar.language_typescript())),
        True: core.Parser(core.Language(grammar.language_tsx())),
    }

    def extract(path: str, data: bytes) -> list[tuple[str, str, int, int]]:
        found: list[tuple[str, str, int, int]] = []
        for node in parsers[path.endswith(("x", ".js", ".mjs", ".cjs"))].parse(data).root_node.children:
            item = node.child_by_field_name("declaration") if node.type == "export_statement" else node
            if item is None or item.type not in ("class_declaration", "abstract_class_declaration"):
                continue
            name, body = item.child_by_field_name("name"), item.child_by_field_name("body")
            for member in body.children if name is not None and body is not None else ():
                label = member.child_by_field_name("name") if member.type == "method_definition" else None
                if label is not None:
                    span = (member.start_point[0] + 1, member.end_point[0] + 1)
                    found.append((name.text.decode(), label.text.decode(), *span))
        return found

    return extract, "tree-sitter-typescript"
