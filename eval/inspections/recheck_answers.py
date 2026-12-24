"""Score session 2's `ask` command with separate code, and ask it questions that its author had not seen.

Usage: python eval/inspections/recheck_answers.py MODEL_CHECKOUT

The checkout needs a built index. `GEFI_MODEL_PRODUCT_REPO` and `GEFI_MODEL_STATE_DIR` must be set as they were for the
build. This file only calls the command. It reads every cited byte from Git by itself.

Session 5 wrote `FRESH`, with its labels, before it saw any answer to them. They are public now, so they work once.
A label is a set of path beginnings. An answer is right if any of its citations starts with one of them.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

RESEARCH = "platform/docs/financial/"
FRESH: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Which code turns a growth rate typed in the public runway form into model input?",
     ("platform/apps/web/src/lib/site/runway-inputs.ts", "platform/apps/web/src/lib/m8/model-workspace.ts")),
    ("Which reference program computes expected shortfall for a portfolio?",
     ("platform/evaluation/int08_portfolio_risk_oracle.py", "platform/evaluation/int08_weighted_tail_oracle.py",
      "platform/ci/intelligence/specialist_methods/risk.py")),
    ("Which reference checks European option prices and implied volatility?",
     ("platform/evaluation/int08_derivatives_oracle.py",)),
    ("Where is the research note on breakout signals?", (RESEARCH + "breakout-signal-engine-research.md",)),
    ("What are the reference cases for the cap table manager?", (RESEARCH + "cap-table-manager-reference-cases.md",)),
    ("Which document covers the limits of the portfolio optimiser?", (RESEARCH + "portfolio-optimiser-research.md",)),
    ("Which web page explains how to forecast cash runway?",
     ("platform/apps/web/src/app/(public)/use-cases/forecast-cash-runway/page.tsx",)),
    ("Which API file handles cash reviews?", ("platform/apps/api/src/cash-reviews.ts",)),
    ("What was the volatility of GeFi's own share price last week?", ()),
    ("Which GeFi trading strategy will make the most money next year?", ()),
    ("Where does `priceBermudanSwaption` calculate exercise dates?", ()),
    ("How much cash does customer Acme have left?", ()),
)  # fmt: skip


def main(checkout: Path) -> int:
    product = os.environ["GEFI_MODEL_PRODUCT_REPO"]
    document = json.loads((checkout / "tests/repo/data/questions.json").read_text(encoding="utf-8"))
    commit = document["commit"]

    def ask(question: str) -> dict[str, Any]:
        done = subprocess.run(  # noqa: S603
            [sys.executable, "-m", "gefi_model", "ask", question],
            env={**os.environ, "PYTHONPATH": str(checkout / "src")},
            capture_output=True,
            text=True,
            timeout=60,
        )
        answer: dict[str, Any] = json.loads(done.stdout)
        return answer

    def broken(reference: dict[str, Any]) -> bool:
        where = reference["locator"]
        spec = f"{commit}:{where['path']}"
        raw = subprocess.run(["git", "-C", product, "show", spec], capture_output=True, check=True).stdout  # noqa: S603, S607
        blob = hashlib.sha1(b"blob %d\0" % len(raw) + raw, usedforsecurity=False).hexdigest()
        if where.get("line_start"):  # Lines are cited without the newline that ends the last one.
            raw = b"\n".join(raw.split(b"\n")[where["line_start"] - 1 : where["line_end"]])
        same = hashlib.sha256(raw).hexdigest() == reference["content_sha256"]
        return where["commit_sha"] != commit or blob != where["blob_sha"] or not same

    asked = [
        (q["split"], q["question"], tuple(q["expect"].get("cite_any", ())), q["expect"].get("abstain"))
        for q in document["questions"]
    ] + [("fresh", question, wanted, None) for question, wanted in FRESH]
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda row: ask(row[1]), asked))
        cited = [c["citation"] for a in answers for c in a["claims"]]
        bad = sum(pool.map(broken, cited))
    splits: dict[str, dict[str, Any]] = {}
    for (split, question, wanted, code), answer in zip(asked, answers, strict=True):
        got = [c["citation"]["locator"].get("path", "") for c in answer["claims"]]
        refused = answer["failure"]["code"] if answer["failure"] else None
        right = any(p.startswith(wanted) for p in got) if wanted else (refused == code if code else refused is not None)
        row = splits.setdefault(split, {"questions": 0, "right": 0, "to_refuse": 0, "refused_of_these": 0, "wrong": []})
        row["questions"] += 1
        row["right"] += right
        row["to_refuse"] += not wanted
        row["refused_of_these"] += not wanted and refused is not None
        if not right:
            row["wrong"].append({"question": question, "refused": refused, "cited": got})
    report = {"commit": commit, "citations": len(cited), "broken_citations": bad, "splits": splits}
    sys.stdout.write(json.dumps(report, indent=1) + "\n")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
