"""Commands of the inference session (issues #7, #10, #22, #25)."""

from __future__ import annotations

from gefi_model.adapters.inference.commands import configure, run
from gefi_model.plugins import Command, Plugin

PLUGIN = Plugin(
    name="inference",
    owner="inference",
    commands=(Command("inference", "Local model hosts, measurements and experiments.", configure, run),),
)
