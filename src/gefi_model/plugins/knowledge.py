"""Contracts of the knowledge session (issues #4, #8, #21)."""

from __future__ import annotations

from gefi_model.knowledge.contracts import CONTRACTS
from gefi_model.plugins import Plugin

PLUGIN = Plugin(name="knowledge", owner="knowledge", contracts=CONTRACTS)
