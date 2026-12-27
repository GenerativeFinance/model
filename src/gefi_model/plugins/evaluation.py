"""Evaluation commands: benchmark plan, scoring, receipts and finance reference checks."""

from __future__ import annotations

from gefi_model.evaluation.cli import configure, run
from gefi_model.plugins import Command, Plugin

PLUGIN = Plugin(
    name="evaluation",
    owner="session-5",
    commands=(Command(name="eval", help="Benchmark plan, scoring and finance checks", configure=configure, run=run),),
)
