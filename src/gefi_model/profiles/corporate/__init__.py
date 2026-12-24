"""GF-M38 runway and GF-M49 working capital: conventions, acceptance rules and limits. The data is in profile.json."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from gefi_model.canonical import strict_loads

FOLDER = Path(__file__).parent


def profile() -> dict[str, Any]:
    out: dict[str, Any] = strict_loads((FOLDER / "profile.json").read_bytes())
    return out
