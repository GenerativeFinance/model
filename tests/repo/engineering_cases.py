"""Small synthetic histories named after public GeFi components. No captured CI artifacts."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repo.regressions import SEEN
from repo.support import Repo
from repo.upstream_double import DoubleBridge

from gefi_model.adapters.repo.files import seal
from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.query import Index
from gefi_model.adapters.repo.store import Store
from gefi_model.diagnosis.contracts import Symptom

QUANT = "platform/services/quant-engine"
PY_TEST = f"{QUANT}/tests/test_runway.py"
PY_CALC = f"{QUANT}/gefi_quant/runway.py"
PY_OTHER = f"{QUANT}/gefi_quant/archive.py"
TS_TEST = "platform/apps/api/src/model-results/project-finance-schedule-readback.test.ts"
TS_API = "platform/apps/api/src/model-results/project-finance-schedule-readback.ts"
TS_OTHER = "platform/apps/api/src/model-results/archived-schedule.ts"
RUST = "platform/packages/service-contracts"
RS_TEST = f"{RUST}/tests/conformance.rs"
RS_GLOB_TEST = f"{RUST}/tests/glob.rs"
RS_LIB = f"{RUST}/src/lib.rs"
RS_OTHER = f"{RUST}/src/archive.rs"
CONFIG = "infrastructure/cloudflare/workers/api/wrangler.jsonc"
CONFIG_OTHER = "infrastructure/cloudflare/workers/web/wrangler.jsonc"
CONTRACT = "platform/packages/schemas/src/domain/finance.json"
CONTRACT_OTHER = "legacy/contracts/finance.json"
INTEGRATION_TEST = "platform/ci/tests/test_integration.py"


@dataclass(frozen=True)
class Case:
    name: str
    test_path: str
    test_id: str
    cause: str
    misleading_message: str

    def symptom(self) -> Symptom:
        return Symptom(
            test_id=self.test_id,
            test_path=self.test_path,
            message=self.misleading_message,
            seen_at=SEEN,
        )


CASES = (
    Case("python", PY_TEST, "test_runway.RunwayTests.test_total", PY_CALC, "AssertionError: archive failed"),
    Case("typescript", TS_TEST, "testProjectSchedule", TS_API, "Error: archiveSchedule hid the error"),
    Case("rust", RS_TEST, "shared_fixtures", RS_LIB, "panic: archive failed"),
    Case("infrastructure", INTEGRATION_TEST, "test_integration.test_worker_config", CONFIG, "wrangler invalid"),
    Case("cross-language", INTEGRATION_TEST, "test_integration.test_finance_wire", CONTRACT, "finance invalid"),
)


class EngineeringBridge(DoubleBridge):
    """Supply the small Rust subset the normal Python/TypeScript test double does not model."""

    def call(self, operation: str, request: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        answer = super().call(operation, request, **kwargs)
        symbols = {
            RS_TEST: ("shared_fixtures", 2, 4), RS_GLOB_TEST: ("wildcard_fixture", 2, 4),
            RS_LIB: ("validate", 1, 3), RS_OTHER: ("archive", 1, 3),
        }  # fmt: skip
        for file in answer["index"]["files"]:
            path = file["path"]
            if path not in symbols:
                continue
            name, start, end = symbols[path]
            file["symbols"] = [{
                "name": name, "qualname": name, "kind": "function", "startLine": start, "endLine": end,
                "exported": "/src/" in path, "id": f"{path}#{name}@function", "digest": file["blob"],
                "container": None, "signature": name,
            }]  # fmt: skip
        answer["graph"]["edges"].append({
            "from": RS_TEST, "to": RS_LIB, "kind": "use", "status": "resolved", "line": 1,
            "specifier": "gefi_service_contracts::validate as check",
            "names": [{"imported": "validate", "local": "validate"}],
        })  # fmt: skip
        answer["graph"]["edges"].append({
            "from": RS_GLOB_TEST, "to": RS_LIB, "kind": "use", "status": "resolved", "line": 1,
            "specifier": "gefi_service_contracts::*", "names": [],
        })  # fmt: skip
        for key in ("index", "graph"):
            answer[key] = seal(answer[key])
        return answer


def history(folder: Path, distractors: int = 0) -> tuple[Git, str, str, Store]:
    repo = Repo(folder / "repo")
    old = {
        PY_CALC: "def plan_runway():\n    return 40\n",
        PY_OTHER: "def archive():\n    return 40\n",
        PY_TEST: """from gefi_quant.runway import plan_runway as run
from gefi_quant.archive import archive

class RunwayTests:
    def test_total(self):
        # The archived calculation is called archive.
        assert run() == 40

class ArchiveTests:
    def test_total(self):
        assert archive() == 40
""",
        TS_API: "export function readProjectSchedule() {\n  return 40;\n}\n",
        TS_OTHER: "export function archiveSchedule() {\n  return 40;\n}\n",
        TS_TEST: """import { readProjectSchedule } from "./project-finance-schedule-readback.js";
import { archiveSchedule } from "./archived-schedule.js";
export function testProjectSchedule() {
  const hint = "archiveSchedule";
  return readProjectSchedule();
}
export function testArchive() {
  return archiveSchedule();
}
""",
        RS_LIB: "pub fn validate() -> u32 {\n    40\n}\n",
        RS_OTHER: "pub fn archive() -> u32 {\n    40\n}\n",
        RS_TEST: "use gefi_service_contracts::validate as check;\n"
        "fn shared_fixtures() {\n    assert_eq!(check(), 40);\n}\n",
        RS_GLOB_TEST: "use gefi_service_contracts::*;\nfn wildcard_fixture() {\n    assert_eq!(validate(), 40);\n}\n",
        CONFIG: '{"name":"synthetic-api","compatibility_date":"2026-01-01","enabled":40}',
        CONFIG_OTHER: '{"name":"synthetic-web","enabled":40}',
        CONTRACT: '{"wire_minor_units":40}',
        CONTRACT_OTHER: '{"wire_minor_units":40}',
        INTEGRATION_TEST: (
            "from pathlib import Path\n\n"
            f'def test_worker_config():\n    return Path("{CONFIG}").read_text()\n\n'
            f'def test_finance_wire():\n    return Path("{CONTRACT}").read_text()\n'
        ),
        **{f"platform/packages/extra/p{n:04}/lib.ts": "export const VERSION = 40;\n" for n in range(distractors)},
    }
    good = repo.commit("good", dict(old))
    causes = {case.cause for case in CASES}
    repo.commit("changes that the tests read", {path: old[path].replace("40", "41") for path in causes})
    bad = repo.commit(
        "newer but unrelated changes",
        {path: text.replace("40", "42") for path, text in old.items()
         if path not in causes and path not in {RS_GLOB_TEST, *(case.test_path for case in CASES)}},
    )  # fmt: skip
    git, store = Git(repo.path), Store(folder / "index")
    bridge: Any = EngineeringBridge()
    for sha in (good, bad):
        store.build(git, bridge, sha, use_members=False)
    return git, good, bad, store


def open_index(git: Git, store: Store, commit: str) -> Index:
    return Index(git, store.open(commit)[0])
