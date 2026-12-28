"""What a source and a dataset are, as a producer states it and another person confirms it (issue #133).

Two files can hold the same observation under different names. Only these statements say so. Equal numbers never do.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator

from gefi_model.contracts.common import Digest, Identifier, Model, inconsistent


class SourceFamily(Model):
    """Which body of observations a source repeats. Copies, re-deliveries and re-publications share one family."""

    kind: Literal["source"] = "source"
    subject: Identifier = Field(description="The source ID.")
    family: Identifier
    origin: Literal["first_hand", "derived"] = Field(description="`derived` data must name the views it was made from.")
    evidence_sha256: Digest


class DatasetMeaning(Model):
    """What each field and entity of a dataset is called everywhere. A field without a metric is refused."""

    kind: Literal["dataset"] = "dataset"
    subject: Identifier = Field(description="The dataset ID.")
    entity_scheme: Identifier = Field(description="The list of names that the entities come from.")
    entities: dict[Identifier, Identifier] = Field(
        default_factory=dict,
        description="Each entity here and its name in the scheme, also when both are equal. A pair with an entity that "
        "is not listed stays unverified.",
    )
    metrics: Annotated[dict[Identifier, Identifier], Field(min_length=1, max_length=256)]
    evidence_sha256: Digest

    @model_validator(mode="after")
    def _one_to_one(self) -> DatasetMeaning:
        for names in (self.entities, self.metrics):
            if len(set(names.values())) != len(names):
                raise inconsistent("two names cannot mean the same thing in one dataset")
        if any(self.entities.get(name, name) != name for name in self.entities.values()):
            raise inconsistent("an entity alias points to a final name")
        return self


Statement = Annotated[SourceFamily | DatasetMeaning, Field(discriminator="kind")]
