"""Local configuration: defaults, then an optional TOML file, then GEFI_MODEL_* variables.

There is deliberately no setting for a token, a remote endpoint or a write mode.
"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field, ValidationError

from gefi_model.contracts.common import Identifier, Model, RepoName, ResourceBudget
from gefi_model.errors import ConfigError, ReasonCode

ENV_PREFIX = "GEFI_MODEL_"
DEFAULT_FILE = "gefi-model.toml"

DEFAULT_CEILING = ResourceBudget(
    wall_seconds=3_600,
    cpu_seconds=7_200,
    memory_mb=8_192,
    disk_mb=8_192,
    max_processes=256,
    output_bytes=16 * 1024 * 1024,
    tool_calls=200,
    model_tokens=1_000_000,
    max_attempts=3,
    cost_microusd=0,
)


class Settings(Model):
    state_dir: Path = Path(".gefi-model")
    product_repo: Path | None = Field(default=None, description="Read-only clone of GenerativeFinance/gefi.")
    allowed_repos: tuple[RepoName, ...] = ("GenerativeFinance/gefi",)
    budget_ceiling: ResourceBudget = DEFAULT_CEILING
    operators: tuple[Identifier, ...] = Field(
        default=(), description="People who may authorize and decide. Names are claims, not authentication."
    )
    lease_seconds: Annotated[int, Field(ge=10, le=86_400)] = 900


_ENV_FIELDS = {"state_dir", "product_repo"}


def load_settings(path: Path | None = None, env: Mapping[str, str] | None = None) -> Settings:
    """Load settings. A named file must exist; the default file is optional."""
    environment = os.environ if env is None else env
    chosen = path or (Path(environment[ENV_PREFIX + "CONFIG"]) if ENV_PREFIX + "CONFIG" in environment else None)
    values: dict[str, Any] = {}
    source = chosen or Path(DEFAULT_FILE)
    if chosen is not None or source.exists():
        try:
            values = tomllib.loads(source.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
            raise ConfigError(ReasonCode.INVALID_CONFIG, f"cannot read {source}: {type(error).__name__}") from None
    for name in _ENV_FIELDS:
        if value := environment.get(ENV_PREFIX + name.upper()):
            values[name] = value
    try:
        # TOML has no path or tuple type, so this boundary alone is not strict. Unknown keys are still refused.
        return Settings.model_validate(values, strict=False)
    except ValidationError as failure:
        first = failure.errors(include_url=False, include_input=False)[0]
        where = ".".join(map(str, first["loc"]))
        raise ConfigError(ReasonCode.INVALID_CONFIG, f"{where}: {first['msg']}") from None
