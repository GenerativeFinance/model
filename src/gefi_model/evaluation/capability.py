"""How a financial model is put to the test, once for all models.

A specialist registers a `Capability`: which model and operation, who the oracle is, what an answer has to look like,
which statements must hold for every answer, and which changes of the input have a known effect. The code here does the
rest: it picks the oracle, compares exactly, names the kind of each failure, and writes a report that can be repeated.

An answer that agrees with the oracle is a verified calculation of a synthetic case. What a language model says about it
is an explanation, and `statements` never lets one pass for the other.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction
from typing import Any, Protocol

from gefi_model.errors import GefiModelError

from .canonical import EvalError, digest, identical
from .claims import calculation_receipt, check_review

Json = dict[str, Any]
Answer = dict[str, Any]
SCHEMA = "gefi.model.capability-report.v1"
KINDS = ("money", "integer", "date", "fraction", "text")
FAILURES = (
    "engine_unavailable",  # no answer at all, or a crash
    "not_repeatable",
    "refused",  # a valid input was turned away
    "accepted",  # an invalid input was calculated
    "wrong_refusal",
    "output_contract",  # a field is missing or has another form
    "currency_or_scale",  # the answer is in other units than the question
    "sign",
    "power_of_ten",
    "one_unit",  # a rounding rule, as a rule
    "wrong_date",
    "wrong_value",
    "invariant",
    "relation",
)
_MONEY = re.compile(r"0|-?[1-9][0-9]*")
_ABSENT = object()
ANY_CODE = "*"  # an oracle that knows an input has to be refused, while no document names the code


@dataclass(frozen=True)
class Field:
    """One output. `*` in a path stands for every item of a list."""

    path: str
    kind: str
    nullable: bool = False


@dataclass(frozen=True)
class Oracle:
    """Calculates the expected answer without the judged code. `digest` names exactly what it is."""

    id: str
    digest: str
    answer: Callable[[Json], Answer]
    precision: Mapping[str, Fraction] = field(default_factory=dict)
    """Largest accepted difference for an output path. Everything else is exact."""
    silent: tuple[str, ...] = ()
    """Output paths that this oracle does not judge, because the documents behind it do not define them."""


# An input that was changed, and what has to be true of both answers. None: the change does not apply to this input.
Relation = Callable[[Json], "tuple[Json, Callable[[Json, Json], bool]] | None"]


@dataclass(frozen=True)
class Capability:
    model: str
    version: str
    operation: str
    oracles: tuple[Oracle, ...]
    outputs: tuple[Field, ...]
    invariants: Mapping[str, Callable[[Json, Json], bool]]
    relations: Mapping[str, Relation]
    units: tuple[tuple[str, str], ...] = ()
    """Input path and output path that have to be equal: currency and decimal places."""

    @property
    def key(self) -> str:
        return f"{self.model}/{self.operation}@{self.version}"

    def identity(self) -> Json:
        return {
            "model": self.model,
            "version": self.version,
            "operation": self.operation,
            "oracles": [
                {
                    "id": o.id,
                    "digest": o.digest,
                    "precision": {k: str(v) for k, v in sorted(o.precision.items())},
                    "silent": list(o.silent),
                }
                for o in self.oracles
            ],
            "outputs": [[f.path, f.kind, f.nullable] for f in self.outputs],
            "invariants": sorted(self.invariants),
            "relations": sorted(self.relations),
            "units": [list(pair) for pair in self.units],
        }


class Engine(Protocol):
    """The judged calculation. It gets all inputs at once and gives one answer for each, in order."""

    @property
    def authority(self) -> str: ...

    @property
    def digest(self) -> str: ...

    def batch(self, requests: list[tuple[str, Json]]) -> list[Answer]: ...


@dataclass(frozen=True)
class Dataset:
    id: str
    revision: str
    cases: tuple[Json, ...]
    """`case_id`, `input`, and `expected` as paths with values, `{"error": code}`, or nothing for the oracle alone."""
    origin: str = "synthetic"
    author: str = "unknown"
    independent_review: str = "absent"
    contamination: tuple[str, ...] = ()
    """Why the cases may already hold the answer of the judged code. Such cases still find faults, and prove nothing."""

    def __post_init__(self) -> None:
        if self.origin != "synthetic":
            raise EvalError("data_use_not_permitted", self.id)
        if not self.cases or len({c["case_id"] for c in self.cases}) != len(self.cases):
            raise EvalError("dataset_cases", self.id)


class Registry:
    def __init__(self, items: Iterable[Capability] = ()) -> None:
        self._items: dict[str, Capability] = {}
        for item in items:
            self.register(item)

    def register(self, item: Capability) -> None:
        if item.key in self._items:
            raise EvalError("capability_duplicate", item.key)
        if not item.oracles:
            raise EvalError("oracle_missing", item.key)
        if not item.outputs or any(f.kind not in KINDS for f in item.outputs):
            raise EvalError("output_contract_missing", item.key)
        if not item.invariants:
            raise EvalError("invariants_missing", item.key)
        if len({o.id for o in item.oracles}) != len(item.oracles):
            raise EvalError("oracle_duplicate", item.key)
        self._items[item.key] = item

    def names(self) -> list[str]:
        return sorted(self._items)

    def select(self, model: str, operation: str, version: str) -> Capability:
        """Exactly this version. A newer one may calculate something else."""
        key = f"{model}/{operation}@{version}"
        if key not in self._items:
            raise EvalError("capability_unknown", key)
        return self._items[key]


def oracles_for(item: Capability, engine: Engine) -> tuple[Oracle, ...]:
    """The registered oracles without the judged code itself. The order is part of the capability's digest."""
    found = tuple(o for o in item.oracles if o.digest != engine.digest)
    if not found:
        raise EvalError("oracle_is_the_subject", item.key)
    return found


# ---------------------------------------------------------------- reading an answer


def whole(text: str) -> int:
    """A whole number of any length. `int` alone refuses more than 4,300 digits, which an exact fraction can have."""
    digits, total = text.removeprefix("-"), 0
    for i in range(0, len(digits), 4_000):
        part = digits[i : i + 4_000]
        total = total * 10 ** len(part) + int(part)
    return -total if text.startswith("-") else total


def read(value: Any, path: str) -> Any:
    for part in path.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return _ABSENT
    return value


def _each(value: Any, path: str, where: str = "") -> list[tuple[str, Any]]:
    head, _, rest = path.partition(".")
    if head == "*":
        if not isinstance(value, list):
            return [(f"{where}*", _ABSENT)]
        found = [(f"{where}{i}", item) for i, item in enumerate(value)]
    else:
        found = [(f"{where}{head}", read(value, head))]
    if not rest:
        return found
    return [
        hit for name, item in found for hit in ([(name, _ABSENT)] if item is _ABSENT else _each(item, rest, f"{name}."))
    ]


def _fits(value: Any, kind: str) -> bool:
    if kind == "integer":
        return type(value) is int
    if kind == "fraction":
        return (
            isinstance(value, dict)
            and {"numerator", "denominator"} <= set(value)
            and all(isinstance(value[k], str) and _MONEY.fullmatch(value[k]) for k in ("numerator", "denominator"))
            and whole(value["denominator"]) > 0
        )
    if not isinstance(value, str):
        return False
    if kind == "money":
        return _MONEY.fullmatch(value) is not None
    if kind == "date":
        try:
            return date.fromisoformat(value).isoformat() == value
        except ValueError:
            return False
    return True


def shape(item: Capability, output: Json) -> list[str]:
    return [
        name
        for f in item.outputs
        for name, value in _each(output, f.path)
        if not (value is None and f.nullable) and not _fits(value, f.kind)
    ]


def _number(value: Any) -> int | None:
    return whole(value) if isinstance(value, str) and _MONEY.fullmatch(value) else None


def difference_kind(expected: Any, found: Any) -> str:
    """What went wrong with one field. The kind is a hint for a person, the difference itself is exact."""
    a, b = _number(expected), _number(found)
    if a is None or b is None:
        both = isinstance(expected, str) and isinstance(found, str)
        return "wrong_date" if both and _fits(expected, "date") and _fits(found, "date") else "wrong_value"
    if abs(a - b) <= 1:
        return "one_unit"
    if a == -b:
        return "sign"
    if a and b and (a < 0) == (b < 0):
        large, small = max(abs(a), abs(b)), min(abs(a), abs(b))
        if any(large == small * 10**n for n in range(1, 7)):
            return "power_of_ten"
    return "wrong_value"


def _close(expected: Any, found: Any, limit: Fraction) -> bool:
    a, b = _number(expected), _number(found)
    return a is not None and b is not None and abs(a - b) <= limit


def _same_fraction(expected: Any, found: Any) -> bool:
    """2/4 and 1/2 are one number. The documents promise an exact fraction and no lowest terms."""
    if not (_fits(expected, "fraction") and _fits(found, "fraction")):
        return False
    a, b = (Fraction(whole(v["numerator"]), whole(v["denominator"])) for v in (expected, found))
    rest = [{k: v for k, v in x.items() if k not in ("numerator", "denominator")} for x in (expected, found)]
    return a == b and all(rest[1].get(k, _ABSENT) == v for k, v in rest[0].items())


def _differences(expected: Any, found: Any, precision: Mapping[str, Fraction], where: str = "") -> list[Json]:
    """Every place where `found` misses or contradicts `expected`. Fields that only `found` has are descriptions."""
    if _same_fraction(expected, found):
        return []
    if isinstance(expected, dict) and isinstance(found, dict):
        rows = [_differences(v, found.get(k, _ABSENT), precision, f"{where}.{k}") for k, v in expected.items()]
        return [row for part in rows for row in part]
    if isinstance(expected, list) and isinstance(found, list) and len(expected) == len(found):
        return [r for i, v in enumerate(expected) for r in _differences(v, found[i], precision, f"{where}.{i}")]
    if identical(expected, found):
        return []
    path = where.strip(".") or "$"
    limit = precision.get(re.sub(r"\.\d+(?=\.|$)", ".*", path))
    if limit is not None and _close(expected, found, limit):
        return []
    if found is _ABSENT:
        return [{"path": path, "expected": expected, "found": None, "kind": "output_contract"}]
    return [{"path": path, "expected": expected, "found": found, "kind": difference_kind(expected, found)}]


# ---------------------------------------------------------------- judging


def _unsettled(answers: Sequence[Answer], wanted: Json) -> list[str]:
    """Where the oracles contradict each other or the hand value. Each speaks only about the fields it has."""
    out: set[str] = set()
    first = answers[0]
    for other in answers[1:]:
        if "error" in first or "error" in other:
            codes = {first.get("error"), other.get("error")}
            if None in codes or len(codes - {ANY_CODE}) > 1:
                out.add("$")
            continue
        rows = _differences(other["value"], first["value"], {})
        out |= {row["path"] for row in rows if row["kind"] != "output_contract"}
    for answer in answers:
        if "error" in wanted:
            if "error" not in answer or len({answer["error"], wanted["error"]} - {ANY_CODE}) > 1:
                out.add("$")
        elif wanted and "error" in answer:
            out.add("$")
    for path, value in wanted.items() if "error" not in wanted else ():
        said = [found for a in answers if (found := read(a.get("value"), path)) is not _ABSENT]
        if not said or any(_differences(value, found, {}) for found in said):
            out.add(path)
    return sorted(out)


def _judge(item: Capability, oracles: tuple[Oracle, ...], case: Json, answers: tuple[Answer, Answer]) -> Json:
    """One case. The hand value is asked first. Where the oracles or the hand differ, nobody has verified anything."""
    first, again = answers
    wanted: Json = case.get("expected") or {}
    said = [oracle.answer(case["input"]) for oracle in oracles]
    expected = next((a for a in said if a.get("error") != ANY_CODE), said[0])
    problems: list[Json] = []

    def add(kind: str, path: str = "$", want: Any = None, found: Any = None) -> None:
        problems.append({"path": path, "expected": want, "found": found, "kind": kind})

    unsettled = _unsettled(said, wanted)
    if not identical(first, again):
        add("not_repeatable")
    if set(first) not in ({"value"}, {"error"}) or str(first.get("error", "")).startswith("CRASH"):
        add("engine_unavailable", found=first.get("error"))
    elif "error" in expected:
        if "value" in first:
            add("accepted", want=expected["error"])
        elif expected["error"] not in (ANY_CODE, first["error"]):
            add("wrong_refusal", want=expected["error"], found=first["error"])
    elif "error" in first:
        add("refused", found=first["error"])
    else:
        output = first["value"]
        for path in shape(item, output):
            add("output_contract", path)
        for asked, given in item.units:
            if not identical(read(case["input"], asked), read(output, given)):
                add("currency_or_scale", given, read(case["input"], asked), None)
        for oracle, answer in zip(oracles, said, strict=True):
            rows = _differences(answer.get("value", {}), output, oracle.precision)
            problems += [row for row in rows if row not in problems]
        if not any(p["kind"] == "output_contract" for p in problems):
            for name, holds in sorted(item.invariants.items()):
                if not _holds(holds, case["input"], output):
                    add("invariant", name)
    state = "inconclusive" if unsettled else ("failed" if problems else "passed")
    return {
        "case_id": case["case_id"],
        "state": state,
        "oracle": "hand_and_reference" if wanted else "reference",
        "oracle_disputed": bool(unsettled),
        "disputed_paths": unsettled[:20],
        "opinions": len(oracles),
        "input_digest": digest(case["input"]),
        "expected_digest": digest(expected),
        "output_digest": digest(first),
        "failures": sorted({p["kind"] for p in problems}),
        "problems": problems[:20],
    }


def _holds(check: Callable[[Json, Json], bool], left: Json, right: Json) -> bool:
    try:
        return check(left, right)
    except (KeyError, IndexError, TypeError, ValueError, ArithmeticError):
        return False  # the answer does not even have what the statement is about


def _guarded(engine: Engine, requests: list[tuple[str, Json]]) -> list[Answer]:
    if not requests:
        return []
    try:
        found = engine.batch(requests)
    except GefiModelError as error:
        return [{"error": f"CRASH:{error.code}"}] * len(requests)
    if len(found) != len(requests):
        return [{"error": "CRASH:answers_missing"}] * len(requests)
    out: list[Answer] = []
    for answer in found:
        try:
            digest(answer)
            out.append(answer if isinstance(answer, dict) else {"error": "CRASH:answer_shape"})
        except (GefiModelError, TypeError, ValueError):
            out.append({"error": "CRASH:answer_not_canonical"})
    return out


def _stress(item: Capability, engine: Engine, cases: Sequence[Json], answers: Sequence[Answer]) -> list[Json]:
    """Known effects of a change. They need no expected value, so an error that oracle and engine share still shows."""
    planned: list[tuple[str, str, Json, Callable[[Json, Json], bool], Json]] = []
    unused: Counter[str] = Counter(dict.fromkeys(item.relations, 0))
    for case, answer in zip(cases, answers, strict=True):
        if "value" not in answer:
            continue
        for name, relation in sorted(item.relations.items()):
            made = relation(case["input"])
            if made is None:
                continue
            changed, holds = made
            unused[name] += 1
            planned.append((name, case["case_id"], changed, holds, answer["value"]))
    after = _guarded(engine, [(_call(item), changed) for _, _, changed, _, _ in planned])
    broken: dict[str, list[str]] = {name: [] for name in item.relations}
    for (name, case_id, _, holds, before), answer in zip(planned, after, strict=True):
        if "value" not in answer or not _holds(holds, before, answer["value"]):
            broken[name].append(case_id)
    return [
        {
            "relation": name,
            "applied": unused[name],
            "broken_by": broken[name],
            # A relation that never applied has shown nothing.
            "state": "not_exercised" if not unused[name] else ("failed" if broken[name] else "passed"),
        }
        for name in sorted(item.relations)
    ]


def _call(item: Capability) -> str:
    return f"{item.model}/{item.operation}"


def evaluate(item: Capability, engine: Engine, data: Dataset) -> Json:
    """The whole report. Its digest leaves out nothing that could change the result, and holds no time."""
    oracles = oracles_for(item, engine)
    requests = [(_call(item), c["input"]) for c in data.cases]
    first = _guarded(engine, requests)
    again = _guarded(engine, requests[::-1])[::-1]
    rows = [_judge(item, oracles, c, pair) for c, pair in zip(data.cases, zip(first, again, strict=True), strict=True)]
    stress = _stress(item, engine, data.cases, first)
    failures = Counter(kind for row in rows for kind in row["failures"])
    if any(s["state"] == "failed" for s in stress):
        failures["relation"] += sum(s["state"] == "failed" for s in stress)
    states = {row["state"] for row in rows} | {s["state"] for s in stress}
    state = "failed" if "failed" in states else ("inconclusive" if states - {"passed"} else "passed")
    body = {
        "schema": SCHEMA,
        "capability": item.key,
        "capability_digest": digest(item.identity()),
        "engine": {"authority": engine.authority, "digest": engine.digest},
        "oracles": [{"id": o.id, "digest": o.digest, "silent": list(o.silent)} for o in oracles],
        "dataset": {
            "id": data.id,
            "revision": data.revision,
            "digest": digest(list(data.cases)),
            "origin": data.origin,
            "author": data.author,
            "independent_review": data.independent_review,
            "contamination": list(data.contamination),
        },
        "cases": rows,
        "stress": stress,
        "failures": {kind: failures[kind] for kind in FAILURES if failures[kind]},
        "state": state,
        "evidence_class": "synthetic_benchmark",
        "blinded": False,
        "qualified": False,
    }
    return {**body, "digest": digest(body)}


def replay(report: Json, item: Capability, engine: Engine, data: Dataset) -> list[str]:
    """Calculates everything again. Empty when the report is untouched and every part of it comes out the same."""
    body = {k: v for k, v in report.items() if k != "digest"}
    if digest(body) != report.get("digest"):
        return ["report_altered"]
    now = evaluate(item, engine, data)
    return sorted(k for k in now if k != "digest" and now[k] != report.get(k)) + sorted(set(report) - set(now))


# ---------------------------------------------------------------- calculation and explanation


def receipts(report: Json, item: Capability, engine: Engine, data: Dataset) -> list[Json]:
    """A receipt for each answer, for a model that has to cite its figures. Only a passed row gives a passed receipt."""
    if replay(report, item, engine, data):
        raise EvalError("report_not_reproduced")
    answers = _guarded(engine, [(_call(item), c["input"]) for c in data.cases])
    return [
        calculation_receipt(
            engine=engine.authority,
            version=item.version,
            source_digest=engine.digest,
            operation=_call(item),
            value=case["input"],
            answer=answer.get("value", answer),
            state=row["state"],
        )
        for case, answer, row in zip(data.cases, answers, report["cases"], strict=True)
    ]


def statements(review: Json, held: list[Json]) -> Json:
    """Takes a model's text apart. A figure counts as verified only when a passed calculation has exactly this value."""
    findings = check_review(review, held)
    if any(f.startswith("schema:") for f in findings):
        return {"findings": findings, "verified": [], "explanations": [], "state": "failed"}
    passed = {r["digest"] for r in held if r["state"] == "passed"}
    doubtful = {f.split(":", 1)[1] for f in findings if f.startswith(("receipt_unknown:", "value_not_in_receipt:"))}
    verified = [
        {"kind": "verified_calculation", **value}
        for value in review["values"]
        if value["receipt_digest"] in passed and value["label"] not in doubtful and "receipt_tampered" not in findings
    ]
    texts = [a["text"] for a in review["assumptions"]] + [c["text"] for c in review["conclusions"]]
    return {
        "findings": findings,
        "verified": verified,
        "explanations": [{"kind": "model_explanation", "text": t, "verified": False} for t in texts],
        "state": "failed" if findings or len(verified) != len(review["values"]) else "passed",
    }
