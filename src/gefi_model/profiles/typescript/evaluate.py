"""Score the rules on case pairs: did each seeded defect get reported, and did each corrected twin stay quiet?"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from gefi_model.canonical import digest
from gefi_model.contracts import (
    EvidenceClass,
    FailureReason,
    Integration,
    Metric,
    Principal,
    QualificationReceipt,
    QualificationSubject,
)
from gefi_model.errors import GefiModelError, ReasonCode
from gefi_model.profiles.typescript.change import review_change
from gefi_model.profiles.typescript.finding import DefectClass
from gefi_model.profiles.typescript.rules import Context, run_rules
from gefi_model.profiles.typescript.source import SourceFile
from gefi_model.profiles.typescript.specialist import PROFILE, profile_digest

_LINE_TOLERANCE = 2
_NEARBY = 10


@dataclass(frozen=True)
class Case:
    case_id: str
    defect: DefectClass | None
    """None for a case that has no defect at all."""
    path: str
    anchor: str
    variants: dict[str, tuple[SourceFile, ...]]
    support: tuple[SourceFile, ...] = ()
    """Helpers that both variants import, at the paths where they expect them if a variant stands in `case/variant`."""


@dataclass
class Score:
    seeded: int = 0
    found: int = 0
    false_alarms: int = 0

    def to_json(self) -> dict[str, int]:
        return {"seeded": self.seeded, "found": self.found, "false_alarms": self.false_alarms}


@dataclass(frozen=True)
class Result:
    by_class: dict[str, Score]
    missed: tuple[str, ...]
    false_alarms: tuple[str, ...]
    clean_variants: int
    quiet_clean_variants: int
    suite_digest: str

    def total(self) -> Score:
        scores = self.by_class.values()
        return Score(sum(s.seeded for s in scores), sum(s.found for s in scores), sum(s.false_alarms for s in scores))


def _support(root: Path, case: Path) -> tuple[SourceFile, ...]:
    places = ((root, "_lib"), (root, "case/_lib"), (case, "case/_lib"), (case, "case/variant/_lib"))
    return tuple(
        SourceFile(f"{place}/{helper.name}", helper.read_text(encoding="utf-8"))
        for folder, place in places
        for helper in sorted(folder.glob("_lib/*"))
    )


def load_cases(root: Path) -> tuple[Case, ...]:
    cases = []
    for manifest in sorted(root.glob("*/case.json")):
        raw = json.loads(manifest.read_text(encoding="utf-8"))
        variants = {
            name: tuple(
                SourceFile(p.name, p.read_text(encoding="utf-8"))
                for p in sorted((manifest.parent / name).iterdir())
                if p.suffix in (".ts", ".tsx")
            )
            for name in ("seeded", "clean")
            if (manifest.parent / name).is_dir()
        }
        defect = None if raw["defect_class"] == "none" else DefectClass(raw["defect_class"])
        case = Case(
            raw["id"], defect, raw.get("path") or "", raw.get("anchor") or "", variants, _support(root, manifest.parent)
        )
        if defect and expected_line(case) is None:
            raise GefiModelError(ReasonCode.INVALID_FIELD, f"case {case.case_id}: its anchor must occur exactly once")
        cases.append(case)
    if not cases:
        raise GefiModelError(ReasonCode.NOT_FOUND, "no cases found")
    return tuple(cases)


def expected_line(case: Case) -> int | None:
    for file in case.variants.get("seeded", ()):
        if file.path == case.path and file.text.count(case.anchor) == 1:
            return file.line(file.text.index(case.anchor))
    return None


def evaluate(cases: tuple[Case, ...], context: Context | None = None) -> Result:
    """A defect counts as found only with the right class, in the right file, within two lines of the anchor."""
    scores: dict[str, Score] = defaultdict(Score)
    missed: list[str] = []
    alarms: list[str] = []
    clean = quiet = 0
    for case in cases:
        for variant, files in case.variants.items():
            wanted = expected_line(case) if variant == "seeded" else None
            found = False
            before = len(alarms)
            for hit in run_rules(files, context or Context()):
                line = hit.file.line(hit.offset)
                if (
                    wanted is not None
                    and hit.defect is case.defect
                    and hit.file.path == case.path
                    and abs(line - wanted) <= _LINE_TOLERANCE
                ):
                    found = True
                    continue
                scores[hit.defect].false_alarms += 1
                alarms.append(f"{case.case_id}/{variant}: {hit.defect} at {hit.file.path}:{line}")
            if wanted is not None and case.defect is not None:
                scores[case.defect].seeded += 1
                scores[case.defect].found += found
                if not found:
                    missed.append(f"{case.case_id}: {case.defect}")
            if variant == "clean":
                clean += 1
                quiet += len(alarms) == before
    suite = [[c.case_id, v, f.path, f.text] for c in cases for v, files in c.variants.items() for f in files]
    return Result(dict(sorted(scores.items())), tuple(missed), tuple(alarms), clean, quiet, digest(suite))


@dataclass(frozen=True)
class ChangeResult:
    """How the change reader did when each corrected twin is changed into its defective one."""

    cases: int
    at_the_line: int
    """A note in the right file, within two lines of the defect."""
    nearby: int
    """A note in the right file, within ten lines."""
    notes: int
    notes_on_the_correction: int
    """Notes when the change goes the other way and takes the defect out. Each one costs a reviewer time."""
    missed: tuple[str, ...]

    def to_json(self) -> dict[str, object]:
        return {
            "cases": self.cases, "at_the_line": self.at_the_line, "nearby": self.nearby, "notes": self.notes,
            "notes_on_the_correction": self.notes_on_the_correction, "missed": list(self.missed),
        }  # fmt: skip


def evaluate_changes(cases: tuple[Case, ...]) -> ChangeResult:
    exact = near = notes = reverse = count = 0
    missed = []
    for case in cases:
        line = expected_line(case)
        if case.defect is None or line is None or "clean" not in case.variants:
            continue
        clean, seeded = ({f.path: f.text for f in case.variants[name]} for name in ("clean", "seeded"))
        found = review_change(clean, seeded)
        distance = min((abs(n.line - line) for n in found if n.path == case.path), default=None)
        count, notes, reverse = count + 1, notes + len(found), reverse + len(review_change(seeded, clean))
        exact += distance is not None and distance <= _LINE_TOLERANCE
        near += distance is not None and distance <= _NEARBY
        if distance is None or distance > _NEARBY:
            missed.append(f"{case.case_id}: {case.defect}")
    return ChangeResult(count, exact, near, notes, reverse, tuple(missed))


def qualification(result: Result, suite_id: str, valid_from: str, valid_until: str) -> QualificationReceipt:
    """Always inconclusive: the scorer here belongs to the rules' author, and no model took part."""
    total = result.total()
    reported = total.found + total.false_alarms
    blockers = {
        "no_independent_evaluator": "The cases were scored by the rules' own author (#6 provides the evaluator)",
        "synthetic_cases_only": "The cases are short synthetic files, not product code with known defects",
        "no_approved_model": "No approved model exists, so model review is untested (#10)",
        "no_qualified_executor": "Type checks and tests need the isolated executor (#13)",
    }
    return QualificationReceipt(
        receipt_id=f"qualification-{suite_id}",
        subject=QualificationSubject(kind="specialist", id=PROFILE, digest=profile_digest()),
        owner=Principal(kind="service", id="session-1"),
        evaluator=Principal(kind="service", id="unassigned"),
        suite_id=suite_id,
        suite_digest=result.suite_digest,
        outcome="inconclusive",
        metrics=(
            Metric(name="recall", numerator=total.found, denominator=total.seeded),
            Metric(name="precision", numerator=total.found, denominator=reported),
            Metric(name="quiet-clean-cases", numerator=result.quiet_clean_variants, denominator=result.clean_variants),
        ),
        blockers=tuple(FailureReason(code=code, message=text) for code, text in blockers.items()),
        limits=("Rules read text and do not resolve types or calls between files",),
        evidence_class=EvidenceClass.INCONCLUSIVE,
        integration=Integration.INTEGRATED,
        valid_from=valid_from,
        valid_until=valid_until,
    )
