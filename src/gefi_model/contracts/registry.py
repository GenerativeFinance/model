"""Parse, digest and export contracts. Plugins add their own without editing the core set."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from pydantic import ValidationError

from gefi_model.canonical import canonical_bytes, strict_loads
from gefi_model.contracts.common import CodedValueError, Contract
from gefi_model.contracts.evidence import EvidenceReference
from gefi_model.contracts.receipts import ExecutionReceipt, QualificationReceipt, ReviewReceipt
from gefi_model.contracts.task import Plan, Task
from gefi_model.contracts.tools import ToolRequest, ToolResult
from gefi_model.errors import ContractError, ReasonCode

CORE_CONTRACTS: tuple[type[Contract], ...] = (
    Task,
    Plan,
    ToolRequest,
    ToolResult,
    ExecutionReceipt,
    ReviewReceipt,
    EvidenceReference,
    QualificationReceipt,
)

_BY_TYPE = {
    "extra_forbidden": ReasonCode.UNKNOWN_FIELD,
    "missing": ReasonCode.MISSING_FIELD,
}
# Checked against the last field name in the error location, for pattern errors only.
_SHA_FIELDS = {"base_sha", "commit_sha", "blob_sha"}
_PATH_FIELDS = {"path", "paths", "allowed_paths", "read_paths", "write_paths"}


def _reason(error: Any) -> ReasonCode:
    cause = (error.get("ctx") or {}).get("error")
    if isinstance(cause, CodedValueError):
        return cause.code
    if error["type"] in _BY_TYPE:
        return _BY_TYPE[error["type"]]
    names = [part for part in error["loc"] if isinstance(part, str)]
    field = names[-1] if names else ""
    if error["type"] == "string_pattern_mismatch":
        if field in _SHA_FIELDS:
            return ReasonCode.INVALID_SHA
        if field in _PATH_FIELDS:
            return ReasonCode.PATH_ESCAPE
        if field.endswith("digest") or field in {"sha256", "content_sha256", "idempotency_key"}:
            return ReasonCode.INVALID_DIGEST
        if field.endswith("_at"):
            return ReasonCode.INVALID_TIMESTAMP
    if error["type"] == "less_than_equal" and "budget" in names:
        return ReasonCode.BUDGET_EXCEEDED
    return ReasonCode.INVALID_FIELD


class ContractRegistry:
    def __init__(self, contracts: Iterable[type[Contract]] = CORE_CONTRACTS) -> None:
        self._types: dict[str, type[Contract]] = {}
        for contract in contracts:
            self.register(contract)

    def register(self, contract: type[Contract]) -> None:
        if contract.CONTRACT in self._types:
            raise ContractError(ReasonCode.CONFLICT, f"contract {contract.CONTRACT} is already registered")
        self._types[contract.CONTRACT] = contract

    def names(self) -> list[str]:
        return sorted(self._types)

    def get(self, name: object) -> type[Contract]:
        found = self._types.get(name) if isinstance(name, str) else None
        if found is None:
            raise ContractError(ReasonCode.UNKNOWN_SCHEMA, "document does not name a known contract")
        return found

    def parse_value(self, value: object) -> Contract:
        """Validate a decoded JSON value. All fields must be present; nothing is defaulted or coerced."""
        if not isinstance(value, dict):
            raise ContractError(ReasonCode.INVALID_FIELD, "a contract document is a JSON object")
        model = self.get(value.get("contract"))
        raw = canonical_bytes(value)
        try:
            parsed = model.model_validate_json(raw)
        except ValidationError as failure:
            errors = failure.errors(include_url=False, include_input=False)
            problems = [
                {"at": ".".join(map(str, e["loc"])), "code": str(_reason(e)), "message": e["msg"]} for e in errors[:20]
            ]
            raise ContractError(
                problems[0]["code"],
                f"{model.CONTRACT}: {problems[0]['at'] or '$'}: {problems[0]['message']}",
                detail={"contract": model.CONTRACT, "problems": problems},
            ) from None
        if parsed.canonical() != raw:
            raise ContractError(
                ReasonCode.MISSING_FIELD,
                f"{model.CONTRACT}: optional fields must be written out explicitly",
                detail={"contract": model.CONTRACT},
            )
        return parsed

    def parse(self, raw: bytes | str) -> Contract:
        return self.parse_value(strict_loads(raw))

    def json_schema(self, name: str) -> dict[str, Any]:
        """Closed JSON Schema (draft 2020-12) in which every field is required."""
        model = self.get(name)
        schema = model.model_json_schema(mode="serialization")
        return {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": f"urn:{name.replace('.', ':')}",
            **schema,
        }


def schema_filename(name: str) -> str:
    """`gefi.model.tool-request.v1` is stored as `tool-request.v1.schema.json`."""
    return f"{name.removeprefix('gefi.model.')}.schema.json"
