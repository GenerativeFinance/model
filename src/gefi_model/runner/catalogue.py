"""The fixed list of commands. A request names an id; it can never supply an argument, a variable or a path."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from gefi_model.canonical import digest, sha256_hex
from gefi_model.policy.common import Denied, exact_keys
from gefi_model.runner.images import ImageRegistry

HARNESS = Path(__file__).with_name("harness.py")
_ENVIRONMENT = {"PATH", "HOME", "LANG", "TZ", "CI", "NODE_ENV", "PYTHONHASHSEED", "SOURCE_DATE_EPOCH"}


@dataclass(frozen=True)
class Command:
    """`argv` is absolute and complete. /in/harness.py and /in/tests.json are always provided."""

    argv: tuple[str, ...]
    image: str
    env: Mapping[str, str]

    def __post_init__(self) -> None:
        if not self.argv or not self.argv[0].startswith("/") or not set(self.env) <= _ENVIRONMENT:
            raise Denied("command_not_allowlisted")


class Catalogue:
    def __init__(self, commands: Mapping[str, Command], images: ImageRegistry) -> None:
        self._commands, self._images = dict(commands), images

    @classmethod
    def load(cls, policy: Path, images: ImageRegistry) -> Catalogue:
        body = exact_keys(json.loads(policy.read_text("utf-8")), ("contract", "commands"), "command_not_allowlisted")
        if body["contract"] != "gefi.model.commands.v1":
            raise Denied("command_not_allowlisted")
        commands = {}
        for name, entry in body["commands"].items():
            exact_keys(entry, ("argv", "image", "env"), "command_not_allowlisted")
            commands[name] = Command(tuple(entry["argv"]), entry["image"], entry["env"])
        return cls(commands, images)

    def get(self, name: str) -> Command:
        if name not in self._commands:
            raise Denied("command_not_allowlisted")
        return self._commands[name]

    def digest(self, name: str) -> str | None:
        """Identity of the command, its image and the harness. None when any part is not listed.

        An approval binds this value, so changing an argument, an image or the harness voids earlier approvals.
        """
        command = self._commands.get(name)
        image = self._images.get(command.image) if command else None
        if command is None or image is None:
            return None
        return digest(
            {
                "contract": "gefi.model.command.v1",
                "name": name,
                "argv": list(command.argv),
                "env": dict(command.env),
                "image_digest": image.digest,
                "image_status": image.status,
                "harness_sha256": sha256_hex(HARNESS.read_bytes()),
            }
        )
