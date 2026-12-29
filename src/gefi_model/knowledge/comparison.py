"""Read session C's comparison of product files, and give a knowledge package what it needs from it (issue #170).

The verdict of the comparison is not taken on trust: `complete` also needs every file to have the digest that the
declaration states. The evidence digest covers the whole entry and its commit, so a changed import changes it. The
register's own `record_sha256` would not, because it covers one row of the register and none of the files.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import ConfigDict, ValidationError

from gefi_model.canonical import digest, strict_loads
from gefi_model.contracts.common import Digest, Identifier, Integration, Model, RepoPath
from gefi_model.knowledge.library import Library
from gefi_model.knowledge.package import UNKNOWN, Dependencies
from gefi_model.knowledge.policy import Refused, require

CONTRACT = "gefi.model.component-compatibility.draft"


class _Read(Model):
    """The fields that are used. Session C may add others, and the evidence digest covers those too."""

    model_config = ConfigDict(extra="ignore")


class _Declaration(_Read):
    path: RepoPath
    sha256: Digest | None
    state: str


class _Kernel(_Declaration):
    stated: Digest | None


class _Import(_Read):
    path: RepoPath
    sha256: Digest | None
    pinned: Digest | None


class _Component(_Read):
    state: Literal["complete", "incomplete"]
    reasons: tuple[str, ...]
    experiment_id: Identifier
    definition_id: Identifier
    version: Identifier
    entry: str | None
    declaration: _Declaration
    kernel: _Kernel | None
    imports: tuple[_Import, ...]
    not_pinned: tuple[RepoPath, ...]
    qualified: Literal["no_record"]

    @property
    def sound(self) -> bool:
        kernel = self.kernel
        return (
            self.state == "complete"
            and not self.reasons
            and not self.not_pinned
            and (self.declaration.state, self.declaration.sha256 is None) == ("verified", False)
            and kernel is not None
            and kernel.state == "verified"
            and kernel.sha256 is not None
            and kernel.sha256 == kernel.stated
            and all(item.sha256 is not None and item.sha256 == item.pinned for item in self.imports)
        )


@dataclass(frozen=True)
class Comparison:
    components: Mapping[str, Mapping[str, Any]]
    """Per commit, the entries as they came."""
    mock: bool


def read_comparison(raw: bytes) -> Comparison:
    value = strict_loads(raw)
    require(isinstance(value, dict) and value.get("contract") == CONTRACT, "comparison_format_unknown")
    require(value.get("version") == 1 and value.get("repository") == "GenerativeFinance/gefi",
            "comparison_format_unknown")  # fmt: skip
    mark = value.get("integration")
    require(mark in (None, "mock"), "comparison_format_unknown")
    # The seal covers the mark too, so an invented comparison does not become a real one by losing it.
    body = {k: v for k, v in value.items() if k != "sha256"}
    require(value.get("sha256") == digest(body), "comparison_digest_mismatch")
    found: dict[str, Mapping[str, Any]] = {}
    positions = value.get("positions")
    require(isinstance(positions, list), "comparison_malformed")
    for position in positions:
        try:
            commit, components = position["commit"], position["components"]
        except (KeyError, TypeError):
            raise Refused("comparison_malformed") from None
        require(isinstance(commit, str) and isinstance(components, dict), "comparison_malformed")
        require(commit not in found, "comparison_commit_repeated")
        found[commit] = components
    return Comparison(found, mark == "mock")


def dependencies(
    comparison: Comparison, library: Library, model: str, engine_version: str, integration: Integration
) -> Dependencies:
    """What is known about the files behind one engine at the library's own commit. Anything else is unavailable.

    An invented comparison counts only for an invented package.
    """
    model_id = library.resolve(model)
    if model_id is None:
        raise Refused("model_unknown")
    if comparison.mock and integration is not Integration.MOCK:
        return UNKNOWN
    card = library.cards[model_id]
    entries = comparison.components.get(card.commit, {})
    names = [name for name in entries if library.resolve(name) == model_id]
    if len(names) != 1:
        return UNKNOWN
    [name] = names
    entry = entries[name]
    if not isinstance(entry, dict) or entry.get("state") == "unavailable":
        return UNKNOWN
    try:
        component = _Component.model_validate(entry, strict=False)
    except ValidationError:
        raise Refused("comparison_malformed") from None
    require(component.experiment_id == name, "comparison_malformed")
    engine = card.engine(engine_version)
    if engine is None or component.version != engine_version or component.definition_id != model_id:
        return UNKNOWN  # It compared another version of this model.
    evidence = digest([card.commit, entry])
    wanted = {part.path: part.sha256 for part in engine.parts}
    actual = {part.path: part.sha256 for part in component.imports}
    pinned = (
        component.kernel is not None
        and (component.kernel.path, component.kernel.sha256) == (engine.module.path, engine.module.sha256)
        and (component.declaration.path, component.declaration.sha256)
        == (engine.declaration.path, engine.declaration.sha256)
        and component.entry == engine.entry
        and len(actual) == len(component.imports)
        and actual == wanted
    )
    return Dependencies(closure="complete" if component.sound and pinned else "incomplete", evidence_sha256=evidence)
