"""Spreadsheet cells as plain text. Standard library only, because the isolated parser imports it."""

from __future__ import annotations

import re

_FORMULA_LEADS = ("=", "+", "-", "@", "\t", "\r")
_PLAIN = re.compile(r"[+-]?\d+(\.\d+)?([eE][+-]?\d+)?|[-\u2013\u2014]+")


def formula_risk(cell: str) -> bool:
    """Whether a spreadsheet would run this text. Plain numbers and dash placeholders are safe."""
    text = cell.strip(" ")
    return bool(text) and not _PLAIN.fullmatch(text) and text.startswith(_FORMULA_LEADS)


def inert_cell(cell: str) -> str:
    """Make a value safe to open in a spreadsheet. Use this for every CSV or TSV that leaves the system."""
    return "'" + cell if formula_risk(cell) else cell
