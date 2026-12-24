"""Evaluation refusals and small helpers over the shared canonical form in gefi_model.canonical."""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from typing import Any

from gefi_model.canonical import canonical_bytes, digest, sha256_hex, strict_loads
from gefi_model.errors import GefiModelError

__all__ = ["EvalError", "canonical_bytes", "digest", "dump_pretty", "frac", "load", "sha256_hex", "strict_loads"]


class EvalError(GefiModelError):
    """An evaluation refusal with a stable reason code."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code, detail or code.replace("_", " "))


def load(path: Path) -> Any:
    try:
        return strict_loads(path.read_bytes())
    except OSError as error:
        raise EvalError("evaluation_file_unavailable", f"{path.name}: {error.strerror}") from None


def dump_pretty(value: object) -> str:
    canonical_bytes(value)  # refuses anything without a canonical form
    return json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def frac(value: Fraction | int) -> str:
    """Exact wire form of a rational: "3" or "7/2"."""
    return str(Fraction(value))
