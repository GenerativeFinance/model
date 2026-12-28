"""What the other components hand to the controller, read as documents and checked again here.

Nothing is imported from them. Each reader names the document that it takes, checks that it answers what was asked, and
refuses the rest with a code. A plugin or a test joins the two sides.

- `SpecialistBackend`: a specialist's proposal, `gefi.model.specialist-result.v1`, as the model behind a writing step.
- `context_problems`: a bounded context, `gefi.model.context-package.draft`, before a specialist may see it.
- `engine_receipt`: one calculation, `gefi.model.venture-receipt.v1`, against its input, its answer and a known result.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from gefi_model.canonical import digest
from gefi_model.contracts import Integration, ModelIdentity
from gefi_model.errors import ContractError, GefiModelError
from gefi_model.ports import InferenceRequest, InferenceResponse

Record = dict[str, Any]
RESULT = "gefi.model.specialist-result.v1"
CONTEXT = "gefi.model.context-package.draft"
RECEIPT = "gefi.model.venture-receipt.v1"
STUDIES, GENERATION = "gefi.model.study-report.v1", "gefi.model.study-generation.v1"
PROPOSE_PATCH: Record = {
    "name": "propose_patch",
    "description": "Hand over the whole new text of each file that changes. Nothing is written or run.",
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "required": ["files"],
        "properties": {
            "files": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["path", "text"],
                    "properties": {"path": {"type": "string"}, "text": {"type": "string"}},
                },
            }
        },
    },
}
"""The one tool with which a specialist can answer a writing step."""


class SpecialistBackend:
    """A specialist runtime behind the port of a model, so a writing step uses it like any other model.

    `ask` makes the request from the prompt, `run` carries it out, and `read` checks the seal of a result. All three
    come from the runtime's side. The writing step then checks the files like the answer of every other model.
    """

    def __init__(
        self,
        ask: Callable[[str, int], Record],
        run: Callable[[Record], Record],
        read: Callable[[Any], Record],
        *,
        specialist: tuple[str, str],
        area: str,
        request_digest: Callable[[Record], str],
    ) -> None:
        self._ask, self._run, self._read, self._request_digest = ask, run, read, request_digest
        self._specialist, self._area = specialist, area
        self._last: Record | None = None

    @property
    def integration(self) -> Integration:
        """Of the last answer. Before one there is no evidence of a real model."""
        return Integration(self._last["integration"]) if self._last else Integration.MOCK

    def describe(self) -> ModelIdentity:
        if self._last is None:
            raise GefiModelError("specialist_not_asked", "the runtime chooses a model only for a request")
        model = self._last["model"]
        return ModelIdentity(
            model_id=model["route_id"],
            revision=model["profile_digest"],
            weights_digest=model["weight_digest"],
            runtime="specialist-runtime",
        )

    def generate(self, request: InferenceRequest) -> InferenceResponse:
        self._last = None
        asked = self._ask(request.prompt.decode("utf-8"), request.seed)
        result = self._read(self._run(asked))
        found = result["specialist"]
        if result["schema"] != RESULT or result["request_digest"] != self._request_digest(asked):
            raise ContractError("specialist_result_of_other_request", "the result does not answer this request")
        if (found["id"], found["version"]) != self._specialist or found["area"] != self._area:
            raise ContractError("specialist_result_of_other_specialist", "another specialist answered")
        if result["executed"] is not False or result["authoritative"] is not False:
            raise ContractError("specialist_result_claims_authority", "a specialist only proposes")
        if result["state"] != "proposed":
            raise GefiModelError(
                "specialist_did_not_propose",
                f"the specialist answered with state {str(result['state'])[:40]}",
                detail={"reasons": [str(reason)[:120] for reason in result["reasons"]][:16]},
            )
        output = result["output"]
        if output["kind"] != "tool_proposal" or output["tool"] != PROPOSE_PATCH["name"]:
            raise ContractError("specialist_proposed_something_else", "a writing step takes a patch only")
        files = output["arguments"]["files"]
        paths = [item["path"] for item in files]
        if len(set(paths)) != len(paths):
            raise ContractError("specialist_patch_ambiguous", "one path has two texts")
        self._last = result
        text = json.dumps({"files": {item["path"]: item["text"] for item in files}}, ensure_ascii=False)
        return InferenceResponse(text, "stop", int(result["usage"]["model_tokens"]), self.describe())


def context_problems(package: Mapping[str, Any], *, commit: str, allowed: Iterable[str]) -> list[str]:
    """Why a specialist may not work from this context. The package itself says nothing about who may read it.

    `allowed` holds the data classes of the task. An inventory record that its owner calls unusable counts as missing.
    """
    body = {key: value for key, value in package.items() if key != "package_sha256"}
    if package.get("contract") != CONTEXT or package.get("package_sha256") != digest(body):
        return ["context_altered"]
    problems = [f"context_{item['code']}" for item in package["missing"] if item["code"].endswith("_missing")]
    if package["commit"] != commit:
        problems.append("context_of_another_commit")
    if package["status"] != "ready":
        problems.append("context_incomplete")
    classes = set(allowed)
    for item in package["items"]:
        if item["data_class"] not in classes:
            problems.append(f"context_not_permitted:{item['data_class']}")
        if item["role"] == "inventory" and _unusable(item["text"]):
            problems.append("context_inventory_unusable")
    return sorted(set(problems))


def _unusable(text: str) -> bool:
    try:
        found = json.loads(text)
    except ValueError:
        return False  # The owner may write prose. Then nothing says that it is unusable.
    return isinstance(found, dict) and found.get("usable") is False


def engine_receipt(
    receipt: Mapping[str, Any],
    *,
    workspace: str,
    model: tuple[str, str],
    engine_digest: str,
    given: Record,
    answer: Record,
    known: Record | None,
) -> list[str]:
    """Whether a calculation belongs to this workspace, version, engine, input and answer, and gives the known result.

    `known` was worked out by somebody else. Figures are compared as text: one cent of difference is a difference.
    """
    body = {key: value for key, value in receipt.items() if key != "digest"}
    if receipt.get("schema") != RECEIPT or receipt.get("digest") != digest(body):
        return ["receipt_altered"]
    checks = {
        "receipt_of_another_workspace": receipt["workspace"] == workspace,
        "receipt_of_another_version": (receipt["model_id"], receipt["model_version"]) == model,
        "receipt_of_another_engine": receipt["engine_digest"] == engine_digest,
        "receipt_of_another_input": receipt["input_digest"] == digest(given),
        "receipt_of_another_answer": receipt["output_digest"] == digest(answer),
        "engine_not_pinned": receipt["authority"] != "unpinned",
        "engine_refused": "value" in answer,
    }
    problems = [code for code, holds in checks.items() if not holds]
    if not problems and known is not None:
        problems = [f"figure_differs:{place}" for place in _different(known, answer["value"])][:8]
    return problems


def study_questions(
    report: Mapping[str, Any], latest: Mapping[str, Any] | None = None, *, definition: str, commit: str
) -> list[str]:
    """What the product's studies leave open about one model. An empty list says only that they do not disagree.

    `latest` is the newest generation of the evidence, where people may have decided about a claim. A passed study is
    evidence for its own question, so nothing here ever counts in favour of a model.
    """
    for document, schema in ((report, STUDIES), (latest, GENERATION)):
        if document is None:
            continue
        body = {key: value for key, value in document.items() if key != "digest"}
        if document.get("schema") != schema or document.get("digest") != digest(body) or document["qualified"]:
            return ["studies_altered"]
    if report["source"]["commit"] != commit:
        return ["studies_of_another_commit"]
    if latest is not None and latest["report"] != report["digest"]:
        return ["studies_of_another_generation"]
    standing = [row for row in report["standing"] if row["definition"] == definition]
    if len(standing) != 1:
        return ["studies_model_unknown"]
    rows = report["affected"] if latest is None else latest["claims"]
    claims = [f"study_{row['state']}:{row['claim'][:16]}" for row in rows if row["definition"] == definition]
    return [*(claim for claim in claims if not claim.startswith("study_decided:")), *standing[0]["open"]]


def _different(known: Any, found: Any, at: str = "") -> list[str]:
    """Every place of `known` where `found` has something else. What `known` does not mention is not checked."""
    if isinstance(known, dict):
        inside = found if isinstance(found, dict) else {}
        return [p for key in sorted(known) for p in _different(known[key], inside.get(key), f"{at}/{key}")]
    if isinstance(known, list):
        if not isinstance(found, list) or len(found) != len(known):
            return [at]
        return [p for i, item in enumerate(known) for p in _different(item, found[i], f"{at}/{i}")]
    return [] if type(known) is type(found) and known == found else [at]
