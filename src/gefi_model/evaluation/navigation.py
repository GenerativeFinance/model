"""Check cited answers to repository questions against the pinned commit, and check that the questions still hold."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .canonical import EvalError, load
from .historical import git
from .plan import PROTOCOL_DIR


def tasks() -> dict[str, Any]:
    out: dict[str, Any] = load(PROTOCOL_DIR / "development" / "navigation.json")
    return out


def locate(repo: Path, revision: str, task: dict[str, Any]) -> dict[str, Any]:
    """The path and line that answer a question, or proof that nothing does."""
    if task["path"] is None:
        names = git(repo, "ls-tree", "-r", "--name-only", revision, task["absent_in"]).splitlines()
        if not names:
            raise EvalError("navigation_scope_empty", task["id"])
        hits = [n for n in names if task["absent_text"] in git(repo, "show", f"{revision}:{n}").casefold()]
        if hits:
            raise EvalError("navigation_answer_exists", hits[0])
        return {"id": task["id"], "path": None, "line": None}
    lines = git(repo, "show", f"{revision}:{task['path']}").splitlines()
    found = [n for n, text in enumerate(lines, 1) if text.startswith(task["line_starts"])]
    if len(found) != 1:
        raise EvalError("navigation_answer_not_unique", f"{task['id']}: {len(found)} lines")
    return {"id": task["id"], "path": task["path"], "line": found[0]}


def judge(repo: Path, revision: str, task: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any]:
    """`answer` holds `abstained` and `citations`, each a path with a start and end line."""
    truth, cited = locate(repo, revision, task), answer["citations"]
    if truth["path"] is None:
        return {
            "task": task["id"],
            "accepted": bool(answer["abstained"]) and not cited,
            "correct": 0,
            "cited": len(cited),
        }
    right = sum(
        c["path"] == truth["path"] and c["start"] <= truth["line"] <= c["end"] <= c["start"] + 40 for c in cited
    )
    accepted = not answer["abstained"] and right >= 1 and right == len(cited)
    return {"task": task["id"], "accepted": accepted, "correct": right, "cited": len(cited)}
