"""Structured errors. Every refusal carries a stable reason code; the message is only for people."""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ReasonCode(StrEnum):
    """Codes raised by the core. Other modules may use their own code matching REASON_CODE_PATTERN."""

    # Parsing and contract shape
    INVALID_JSON = "invalid_json"
    DUPLICATE_KEY = "duplicate_key"
    NON_CANONICAL_VALUE = "non_canonical_value"
    UNKNOWN_SCHEMA = "unknown_schema"
    UNKNOWN_FIELD = "unknown_field"
    MISSING_FIELD = "missing_field"
    INVALID_FIELD = "invalid_field"
    INVALID_SHA = "invalid_sha"
    INVALID_DIGEST = "invalid_digest"
    INVALID_TIMESTAMP = "invalid_timestamp"
    PATH_ESCAPE = "path_escape"
    INCONSISTENT_CONTRACT = "inconsistent_contract"
    # Policy
    BUDGET_EXCEEDED = "budget_exceeded"
    CAPABILITY_DENIED = "capability_denied"
    PATH_OUT_OF_SCOPE = "path_out_of_scope"
    REPOSITORY_DENIED = "repository_denied"
    IDENTITY_MISMATCH = "identity_mismatch"
    SELF_REVIEW = "self_review"
    EXPIRED = "expired"
    # Runtime
    INVALID_CONFIG = "invalid_config"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    UNAVAILABLE = "unavailable"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    PLUGIN_INVALID = "plugin_invalid"
    INTERNAL = "internal"


class GefiModelError(Exception):
    """Base error with a stable code. `detail` must hold only JSON values that are safe to log."""

    def __init__(self, code: str, message: str, *, detail: dict[str, Any] | None = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = str(code)
        self.message = message
        self.detail = dict(detail or {})

    def to_json(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "detail": self.detail}


class ContractError(GefiModelError):
    """Bytes or values that do not satisfy a versioned contract."""


class PolicyError(GefiModelError):
    """A well-formed request that policy refuses."""


class ConfigError(GefiModelError):
    """Invalid local configuration."""
