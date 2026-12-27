"""Which data one approved profile may read: `gefi.model.context-clearance.v1`.

Approving a model to run says nothing about what it may see. A clearance is a second human decision about exactly one
runtime profile and its weights. Content without a label counts as restricted, so forgetting the label refuses.
Like an approval, a clearance records a decision made elsewhere; this code cannot authenticate who made it.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from gefi_model.adapters.inference.profiling.canon import (
    HEX64,
    IDENT,
    Record,
    Refusal,
    check_seal,
    need_keys,
    need_str,
    seal,
    when,
)

SCHEMA = "gefi.model.context-clearance.v1"
DATA_CLASSES = ("public", "internal", "restricted")  # from least to most sensitive
FIELDS = ("schema", "profile_digest", "weight_digest", "data_classes", "approver", "reference", "approved_at")


def label(value: str | None) -> str:
    if value is None:
        return DATA_CLASSES[-1]
    if value not in DATA_CLASSES:
        raise Refusal("data_class_unknown")
    return value


def highest(values: Iterable[str | None]) -> str:
    """The class of text put together from several sources is that of its most sensitive part."""
    found = [DATA_CLASSES.index(label(value)) for value in values]
    return DATA_CLASSES[max(found, default=len(DATA_CLASSES) - 1)]


def build(
    profile: Record, data_classes: Iterable[str], *, approver: str, reference: str, approved_at: str, expires_at: str
) -> Record:
    return validate(
        seal(
            {
                "schema": SCHEMA,
                "profile_digest": profile["digest"],
                "weight_digest": profile["weight_digest"],
                "data_classes": sorted(set(data_classes)),
                "approver": approver,
                "reference": reference,
                "approved_at": approved_at,
                "expires_at": expires_at,
            }
        )
    )


def validate(value: Any) -> Record:
    raw = need_keys(check_seal(value, SCHEMA), "clearance", (*FIELDS, "expires_at", "digest"))
    need_str(raw["profile_digest"], "clearance_profile_digest", HEX64)
    need_str(raw["weight_digest"], "clearance_weight_digest", HEX64)
    classes = raw["data_classes"]
    if not isinstance(classes, list) or not classes or classes != sorted(set(map(label, classes))):
        raise Refusal("clearance_classes_malformed")
    need_str(raw["approver"], "clearance_approver", IDENT)
    need_str(raw["reference"], "clearance_reference")
    if when(raw["approved_at"]) >= when(raw["expires_at"]):
        raise Refusal("clearance_window_invalid")
    return raw


def permit(clearance: Record | None, *, profile: Record, measurement: str, data_class: str | None, now: str) -> str:
    """Return the class if this session may read it, or refuse.

    - A simulated session has no model, so nothing is disclosed; a clearance that is given still applies.
    - A server that someone else started may keep logs and may hold other weights, so it only ever reads public text.
    """
    wanted = label(data_class)
    if wanted == "public" or (measurement == "simulated" and clearance is None):
        return wanted
    if measurement == "attached":
        raise Refusal(f"clearance_impossible_for_attached_runtime:{wanted}")
    if clearance is None:
        raise Refusal(f"clearance_missing:{wanted}")
    validate(clearance)
    if (clearance["profile_digest"], clearance["weight_digest"]) != (profile["digest"], profile["weight_digest"]):
        raise Refusal("clearance_for_other_profile")
    if not when(clearance["approved_at"]) <= when(now) < when(clearance["expires_at"]):
        raise Refusal("clearance_expired_or_not_yet_valid")
    if wanted not in clearance["data_classes"]:
        raise Refusal(f"clearance_missing:{wanted}")
    return wanted
