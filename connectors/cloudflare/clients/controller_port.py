"""The connector as the engineering controller's `Infrastructure` port. Needs the `gefi_model` package.

The controller checks task, plan and the operator's grant, the bridge checks tool and capability, and the connector's
policy decides on every call. None of the three can replace another.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from cf_mcp import ControllerBridge

from gefi_model.contracts import Integration, ToolRequest, ToolResult


@dataclass(frozen=True)
class CloudflareInfrastructure:
    bridge: ControllerBridge

    @property
    def integration(self) -> Integration:
        return Integration(self.bridge.integration)

    @property
    def profile(self) -> tuple[str, str]:
        return self.bridge.binding.profile, self.bridge.binding.env

    def call(self, request: ToolRequest) -> ToolResult:
        return ToolResult.model_validate_json(json.dumps(self.bridge.run(request.to_wire())))
