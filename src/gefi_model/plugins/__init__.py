"""Plugin discovery.

To add a plugin, create one module in this package that defines `PLUGIN = Plugin(...)`. No shared file changes.
A module that fails to import or clashes is reported by `gefi-model doctor` and does not disable the others.
"""

from __future__ import annotations

import argparse
import importlib
import pkgutil
from collections.abc import Callable
from dataclasses import dataclass, field

from gefi_model.config import Settings
from gefi_model.contracts import Contract, ContractRegistry
from gefi_model.errors import GefiModelError, ReasonCode

Handler = Callable[[argparse.Namespace, Settings], int]


@dataclass(frozen=True)
class Command:
    """`gefi-model <name> ...`. The handler returns an exit code and may raise GefiModelError."""

    name: str
    help: str
    configure: Callable[[argparse.ArgumentParser], None]
    run: Handler


@dataclass(frozen=True)
class Plugin:
    name: str
    owner: str
    contracts: tuple[type[Contract], ...] = ()
    commands: tuple[Command, ...] = ()


@dataclass
class Loaded:
    plugins: list[Plugin] = field(default_factory=list)
    problems: list[GefiModelError] = field(default_factory=list)
    registry: ContractRegistry = field(default_factory=ContractRegistry)


def load_plugins(package: str = __name__, reserved: frozenset[str] = frozenset()) -> Loaded:
    """Import every module of `package` in name order. A plugin is accepted whole or not at all."""
    loaded = Loaded()
    commands = set(reserved)
    root = importlib.import_module(package)
    for info in sorted(pkgutil.iter_modules(root.__path__), key=lambda m: m.name):
        try:
            plugin = importlib.import_module(f"{package}.{info.name}").PLUGIN
            if not isinstance(plugin, Plugin):
                raise TypeError("PLUGIN is not a Plugin")
            contracts = [c.CONTRACT for c in plugin.contracts]
            names = [c.name for c in plugin.commands]
            taken = set(contracts) & set(loaded.registry.names()) | set(names) & commands
            if taken or len(set(contracts)) != len(contracts) or len(set(names)) != len(names):
                raise ValueError(f"names already in use: {sorted(taken)}")
        except Exception as error:  # noqa: BLE001 - isolate one faulty plugin from the rest
            loaded.problems.append(
                GefiModelError(
                    ReasonCode.PLUGIN_INVALID,
                    f"plugin {info.name} was not loaded: {type(error).__name__}: {error}",
                    detail={"plugin": info.name},
                )
            )
            continue
        for contract in plugin.contracts:
            loaded.registry.register(contract)
        commands.update(names)
        loaded.plugins.append(plugin)
    return loaded
