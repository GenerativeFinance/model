"""The disabled pack of GF-M38 (runway) with its components GF-M31 (startup) and GF-M32 (valuation).

It ties four things together for a reviewer: the declared version of each component at one product commit, the inputs as
each component saw them, the exact answers, and a counterexample. In it, one cent more opening cash has to
change the answer. No amount is calculated here. The pack is evidence to look at. It releases nothing.
"""

from __future__ import annotations

from collections.abc import Sequence
from copy import deepcopy
from typing import Any

from ..canonical import EvalError, digest
from ..venture import compose as venture
from ..venture.engines import MODELS, Engine, ProductEngine

Json = dict[str, Any]
SCHEMA = "gefi.model.runway-evidence-pack.v1"
COMPONENTS = {model: node for node, model in venture.ROLES.items()}
TIMING = {
    "startup": lambda v: {"from": v["startDate"], "periods": len(v["periods"])},
    "valuation": lambda v: {"from": v["valuationDate"], "exit": v["exitDate"]},
    "runway": lambda v: {"from": v["cash"]["startDate"], "periods": v["cash"]["horizonMonths"]},
}
APPROVALS = ("scientific", "security", "rights", "independent_review", "approval", "deployment")


def components(view: Json) -> dict[str, Json]:
    """The admitted version of each component, all from the one register that `view` was read from."""
    out = {}
    for model, node in COMPONENTS.items():
        held = [(name, m) for name, m in view["models"].items() if m["experiment_id"] == model]
        if len(held) != 1:
            raise EvalError("component_missing", model)
        name, found = held[0]
        admitted = [v for v, x in found["versions"].items() if x["relation"] == "admitted_version"]
        if len(admitted) != 1:
            raise EvalError("component_version_missing", model)
        version = admitted[0]
        if version.split("@")[0] != MODELS[model]:
            raise EvalError("component_version_mixed", f"{model}: {version.split('@')[0]}, not {MODELS[model]}")
        experiment = [
            r for r in view["results"] if r["source"]["kind"] == "experiment" and r["key"]["definition"] == name
        ]
        if len(experiment) != 1:
            raise EvalError("component_result_missing", model)
        if experiment[0]["key"]["version"] != version:
            raise EvalError("component_result_version_mismatch", model)
        out[node] = {
            "model_id": model,
            "definition": name,
            "version": version,
            "commit": view["source"]["commit"],
            "protocol": experiment[0]["key"]["protocol"],
            "experiment": experiment[0]["state"],
            "dependencies": found["versions"][version]["dependencies"],
            "routed": found["routed"],
            "result": experiment[0]["id"],
        }
    return out


def one_cent(manifest: Json, engine: Engine, *, workspace: str) -> Json:
    """The same company with one minor unit more opening cash in GF-M38 alone."""
    changed = deepcopy(manifest)
    node = next(n for n in changed["nodes"] if n["node"] == "runway")
    before = node["input"]["cash"]["openingCashMinor"]
    node["input"]["cash"]["openingCashMinor"] = str(int(before) + 1)
    return venture.compose(venture.seal(changed), engine, workspace=workspace)


def assemble(manifest: Json, engine: Engine, view: Json, *, workspace: str, engine_commit: str) -> Json:
    """`engine_commit` is the product commit of the code that calculated. It has to be the commit of the register."""
    parts = components(view)
    if engine_commit != view["source"]["commit"]:
        raise EvalError("release_mixed", f"code of {engine_commit[:12]}, register of {view['source']['commit'][:12]}")
    if engine.authority == "product_kernel":
        if not isinstance(engine, ProductEngine):
            raise EvalError("product_engine_unverified")
        engine.verify_release(engine_commit)
    result = venture.compose(manifest, engine, workspace=workspace)
    if any("error" in a for a in result["answers"].values()):
        raise EvalError("component_refused", ", ".join(sorted(n for n, a in result["answers"].items() if "error" in a)))
    other = one_cent(manifest, engine, workspace=workspace)
    inputs = {n["node"]: n["input"] for n in manifest["nodes"]}
    links = {(r["left"], r["right"]): (r["state"], c["state"]) for r, c in _rows(result, other)}
    moved = {" = ".join(k): list(v) for k, v in links.items() if v[0] != v[1]}
    if result["receipts"]["runway"]["output_digest"] == other["receipts"]["runway"]["output_digest"] or not moved:
        raise EvalError("one_cent_not_seen", "a difference of one minor unit has to change an answer and a comparison")
    pack = {
        "schema": SCHEMA,
        "subject": "GF-M38",
        "commit": engine_commit,
        "register": view["source"]["sha256"],
        "components": {
            node: {
                **parts[node],
                "input_view": digest(inputs[node]),
                "input_after_dependencies": result["receipts"][node]["input_digest"],
                "currency": manifest["currency"],
                "minor_digits": manifest["minor_digits"],
                "timing": TIMING[node](inputs[node]),
                "output": result["receipts"][node]["output_digest"],
                "receipt": result["receipts"][node]["digest"],
            }
            for node in sorted(parts)
        },
        "order": result["order"],
        "result": result["result_digest"],
        "authority": engine.authority,
        "counterexample": {
            "change": "one minor unit more opening cash in GF-M38 alone",
            "runway_output": other["receipts"]["runway"]["output_digest"],
            "comparisons_that_change": moved,
        },
        "evidence_class": "synthetic_benchmark",
        "state": "disabled",
        "deployment": "denied",
        "qualified": False,
    }
    return {**pack, "digest": digest(pack)}


def _rows(a: Json, b: Json) -> list[tuple[Json, Json]]:
    return list(zip(a["comparisons"], b["comparisons"], strict=True))


def replay(pack: Json, manifest: Json, engine: Engine, view: Json, *, workspace: str) -> Json:
    """Everything again from the inputs. A pack that does not come out byte for byte the same is refused."""
    again = assemble(manifest, engine, view, workspace=workspace, engine_commit=pack["commit"])
    if again != pack:
        raise EvalError("pack_does_not_replay", ", ".join(sorted(k for k in again if again[k] != pack.get(k))))
    return again


def blockers(pack: Json, held: Sequence[Json] = ()) -> list[str]:
    """What is still missing. `held` are records about this very pack. Without any left it is still disabled."""
    out = []
    if digest({k: v for k, v in pack.items() if k != "digest"}) != pack["digest"]:
        raise EvalError("pack_altered")
    for node, part in sorted(pack["components"].items()):
        if part["experiment"] != "passed":
            out.append(f"{node}:experiment_{part['experiment']}")
        if part["dependencies"] != "complete":
            out.append(f"{node}:dependencies_{part['dependencies']}")
    if pack["authority"] != "product_kernel":
        out.append(f"engine:{pack['authority']}")
    accepted = {r["kind"] for r in held if r["subject"] == pack["digest"] and r["result"] == "accepted"}
    rejected = {r["kind"] for r in held if r["subject"] == pack["digest"] and r["result"] != "accepted"}
    out += [
        f"{kind}:{'rejected' if kind in rejected else 'missing'}"
        for kind in APPROVALS
        if kind not in accepted - rejected
    ]
    return [*out, "real_execution:not_implemented"]
