"""The shared `InferenceBackend` port on top of a guarded session. The controller sees only this.

A mock session reports `integration: mock`, so its output can never support a qualification. A real session names the
exact weights, runtime, quantization and template. There is no second backend to fall back to.
"""

from __future__ import annotations

from gefi_model.adapters.inference.contract import request as build_request
from gefi_model.adapters.inference.profiling.canon import Refusal
from gefi_model.adapters.inference.session import InferenceSession
from gefi_model.contracts import Integration, ModelIdentity
from gefi_model.ports import InferenceRequest, InferenceResponse


class LocalInference:
    """`data_class` is that of every prompt this caller sends. The port has no field for it, so whoever builds the
    adapter must state it. Without it, prompts count as restricted and a real model needs a clearance for that."""

    def __init__(self, session: InferenceSession, data_class: str | None = None) -> None:
        self.session, self.data_class = session, data_class

    @property
    def integration(self) -> Integration:
        return Integration.INTEGRATED if self.session.backend.measurement == "measured" else Integration.MOCK

    def describe(self) -> ModelIdentity:
        entry, profile = self.session.entry, self.session.profile
        runtime = profile["runtime"]
        return ModelIdentity(
            model_id=entry["model_id"],
            revision=entry["revision"],
            # An attached server was not started from the approved files by us, so its weights are not vouched for.
            weights_digest=None if self.session.backend.measurement == "attached" else profile["weight_digest"],
            runtime=f"{runtime['kind']}@{runtime['version']}",
            quantization=entry["quantization"]["scheme"],
            template_digest=entry["template_sha256"],
        )

    def generate(self, request: InferenceRequest) -> InferenceResponse:
        """One prompt, one text reply. The caller's budget may only narrow the approved profile.

        `memory_mb` bounds the caller's own process, not the resident model, whose memory the profile approves.
        """
        try:
            prompt = request.prompt.decode("utf-8")
        except UnicodeDecodeError:
            raise Refusal("prompt_not_utf8") from None
        if self.session.profile["limits"]["request_timeout_ms"] > request.budget.wall_seconds * 1000:
            raise Refusal("budget_exceeded:wall_seconds")
        body = build_request(
            [{"role": "user", "content": prompt}], max_output_tokens=request.max_output_tokens, seed=request.seed
        )
        reply = self.session.generate(body, max_total_tokens=request.budget.model_tokens, data_class=self.data_class)
        text = reply["result"]["text"]
        if len(text.encode()) > request.budget.output_bytes:
            raise Refusal("budget_exceeded:output_bytes")
        return InferenceResponse(
            text=text,
            finish_reason=reply["finish_reason"],
            output_tokens=reply["usage"]["completion_tokens"],
            model=self.describe(),
        )
