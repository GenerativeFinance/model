"""Who calculates. Only the pinned product kernels are an authority. The reference is a second opinion and says so."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from ..canonical import EvalError, digest, sha256_hex
from ..corporate import reference as cash
from . import reference

HERE = Path(__file__).parent
FOLDER = "platform/services/quant-engine/gefi_quant"
MODELS = {"GF-M31": "startup-1.0.0", "GF-M32": "vc-valuation-1.0.0", "GF-M38": "runway-1.0.0"}
# The kernel files of GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205.
PINNED = {
    "__init__": "363980e4e5217ada9858ec7a9153a181a396396af86cd72c057c6f05f066353b",
    "cash": "4940d61760994af7679f851e22c28380a1cf80fb8382ef07ca1102eb9eed9f3f",
    "debt": "18276846e0c79251db3592852e7f48a186d57b2ea0c1b8979fa636510a4d353e",
    "discounting": "0eab1f18be249193f5f89490cb1cccc44ab2e630fdc719fa14cab9d7381ba05f",
    "runway": "0cdc98aabe7602421f2b05be8fb78b4e2a7a7fdf791ce66376289086ebc3a075",
    "startup": "53ea9bfe9b8a040ceb1567f658b30b39df87e3083069fd4b7f2055ca1afb4a01",
    "vc_valuation": "9da59aef0cb1cd99f89cbb0e894e8a52cf41cacff189fe75d05d7bcc87e06017",
    "working_capital": "bcdf8bc7ff7dbd879b689b74a6cd79aa3c484c186095298d5ff6fbf278e3ef28",
}
# The further kernels of the shared evaluation, from the same commit. The composition of a company does not use them.
FURTHER = {
    "cap_table": "13e8cc0364e68d18dcf2e99e56135548fc60ae88b05e61c05a21dd647ed8f985",
    "ecl": "1beeeb12d1ea0ebafe87112d7abe4f74cfa13bda6759cb5a9c17769cf21d0820",
    "grounding": "ba3a5972b90fe10feb162934d77bd9a6bc6ff71b27ff3d11890efa09c07c34a8",
    "lease_buy": "694a37cf6744b59239b2a46269e8b858a2ac6f6edb7733622974572b59982209",
    "liquidation": "146513091a4fb0e83bf400e3998976ff7853d4fc228daec6ea3698b9d5dedeb1",
    "portfolio_math": "c4e6a30f885ef5b8a05f5504730c5af1666bee880b0ca8c6ad8dfd0555fc51fc",
    "portfolio_optimiser": "129680e6fb75180270c2426a5394f5647df3b2ef79d624240dd97366b0bb01e3",
    "reference_common": "92756ad81238b21b7dcd78ed8a7e3262a61d87755ed7ebc03779197f09e1047c",
    "scenario_comparison": "7c6df51247ee5af94ffc51298af919affba82da40d083a9cf2e8f80c76483d97",
    "waterfall": "011dae66a4615a70a6830d497373fe30ed780183840a68fc7450dd1f2fe48221",
}
Answer = dict[str, Any]


class Engine(Protocol):
    @property
    def authority(self) -> str: ...

    @property
    def digest(self) -> str: ...

    def __call__(self, model: str, value: dict[str, Any]) -> Answer: ...


class ReferenceEngine:
    """Never an authority. It lets the composition be tested without the product."""

    authority = "independent_reference"
    digest = digest(["gefi.model.venture-reference.v1", cash.VERSION])
    _calls: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {  # noqa: RUF012 - fixed table
        "GF-M31": reference.startup,
        "GF-M32": reference.valuation,
        "GF-M38": cash.runway,
    }

    def __call__(self, model: str, value: dict[str, Any]) -> Answer:
        try:
            return {"value": self._calls[model](value)}
        except cash.Refused as error:
            return {"error": error.code}


def pinned_at(product: Path, commit: str, pinned: dict[str, str] = PINNED) -> None:
    """Whether the kernels of a commit are the pinned ones. It reads the commit and does not check it out."""
    for name, wanted in pinned.items():
        if sha256_hex(blob(product, commit, f"{FOLDER}/{name}.py")) != wanted:
            raise EvalError("kernel_not_pinned", f"{name} at {commit[:12]}")


def blob(product: Path, commit: str, path: str) -> bytes:
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise EvalError("product_commit")
    done = subprocess.run(  # noqa: S603 - fixed arguments, no shell
        ["git", "-C", str(product), "cat-file", "blob", f"{commit}:{path}"],  # noqa: S607
        capture_output=True,
        timeout=60,
    )
    if done.returncode:
        raise EvalError("product_blob_unavailable", f"{path} at {commit[:12]}")
    return done.stdout


class ProductEngine:
    """The product's Python kernels, copied out of a read-only checkout and run in a process without site packages.

    `edits` puts a fault into the copy. An edited or otherwise different kernel is `unpinned`, never an authority.
    """

    def __init__(
        self, product: Path, edits: tuple[tuple[str, str, str], ...] = (), pinned: dict[str, str] = PINNED
    ) -> None:
        self._home = tempfile.TemporaryDirectory(prefix="gefi-venture-")
        folder = Path(self._home.name) / "gefi_quant"
        folder.mkdir()
        found = {}
        for name in pinned:
            text = (product / FOLDER / f"{name}.py").read_text(encoding="utf-8")
            for file, old, new in edits:
                if file == name:
                    if text.count(old) != 1:
                        raise EvalError("mutation_does_not_apply", f"{file}: {old}")
                    text = text.replace(old, new)
            (folder / f"{name}.py").write_text(text, encoding="utf-8")
            found[name] = sha256_hex(text.encode())
        self.digest = digest(found)
        self.authority = "product_kernel" if found == pinned else "unpinned"
        self.calls = 0
        self._product = product.resolve()
        self._copied_digests = found

    def verify_release(self, commit: str) -> None:
        """Check that the supported pilot kernels were copied and are present at the declared release."""
        if self._copied_digests != PINNED:
            raise EvalError("engine_not_pinned")
        pinned_at(self._product, commit)

    def close(self) -> None:
        self._home.cleanup()

    def __call__(self, model: str, value: dict[str, Any]) -> Answer:
        return self.batch([(model, value)])[0]

    def batch(self, requests: list[tuple[str, dict[str, Any]]]) -> list[Answer]:
        self.calls += len(requests)
        done = subprocess.run(  # noqa: S603 - fixed interpreter and arguments, no shell
            [sys.executable, "-B", "-S", str(HERE / "kernel_probe.py"), self._home.name],
            input=json.dumps([{"model": model, "input": value} for model, value in requests]),
            capture_output=True,
            text=True,
            timeout=60,
            env={"PATH": os.environ["PATH"], "LANG": "C.UTF-8"},
        )
        if done.returncode:
            raise EvalError("kernel_unavailable", done.stderr.strip()[-300:])
        answers: list[Answer] = json.loads(done.stdout, parse_float=str)  # binary numbers stay text
        return answers
