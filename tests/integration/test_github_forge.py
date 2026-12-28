"""What the GitHub forge refuses to send, and what it does with answers. GitHub itself never takes part. Mock."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import factories
import pytest
from harness import Crash, diff
from publication_support import SANDBOX, SOURCE, Workflow, forge_grant, refused, unit
from pydantic import ValidationError

from gefi_model.adapters.github import forge as module
from gefi_model.adapters.github.client import Response
from gefi_model.adapters.github.forge import ROUTES, GitHubForge, HttpsSender, NamedReviewer, _Guard
from gefi_model.adapters.mocks.github_api import REPOSITORY_ID
from gefi_model.controller.attention import attention
from gefi_model.controller.publication import branch_of
from gefi_model.errors import GefiModelError
from gefi_model.ports import PullReview

SHA = "a" * 40


@pytest.fixture
def flow(tmp_path: Path) -> Workflow:
    return Workflow(tmp_path, "github")


def again(flow: Workflow, **changes: object) -> GitHubForge:
    return GitHubForge(forge_grant(**changes), flow.github, now=flow.h.clock, sleep=lambda seconds: None)


@pytest.mark.parametrize(
    "changes",
    [
        {"repo": "GenerativeFinance/gefi"},
        {"repo": "generativefinance/MODEL"},
        {"purpose": "production"},
        {"granted_by": factories.WRITER},
        {"account": factories.HUMAN.id},
        {"expires_at": "2099-01-01T00:00:00Z"},
        {"base_branch": "gefi/task"},
        {"base_branch": "a..b"},
        {"max_writes": 0},
        {"reviewers": (NamedReviewer(login="GEFI-workflow", account_id=5),)},
        {"reviewers": tuple(NamedReviewer(login=name, account_id=5) for name in ("a", "b"))},
    ],
)
def test_a_grant_is_narrow_or_it_is_none(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        forge_grant(**changes)


DENIED = [
    ("PUT", "pulls/1/merge"), ("POST", "pulls/1/reviews"), ("POST", "merges"), ("DELETE", f"git/refs/heads/gefi/{SHA}"),
    ("PATCH", "git/refs/heads/main"), ("PATCH", "pulls/1"), ("POST", "actions/workflows/1/dispatches"),
    ("PUT", "contents/README.md"), ("GET", "actions/secrets"), ("GET", "../other/repo"),
    ("GET", "git/ref/heads/a/../b"),
    ("PATCH", ""), ("GET", "pulls/1/files\n"), ("POST", "issues/1/comments/../../../merges"),
]  # fmt: skip


@pytest.mark.parametrize(("method", "path"), DENIED)
def test_requests_without_a_route_are_never_sent(flow: Workflow, method: str, path: str) -> None:
    refused("route_denied", _Guard(flow.github, SANDBOX).send, method, path)
    assert flow.github.requests == []


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PATCH", "git/refs/heads/gefi/x", {"sha": SHA, "force": True}),
        ("PATCH", "git/refs/heads/gefi/x", {"sha": SHA}),
        ("POST", "git/refs", {"ref": "refs/heads/main", "sha": SHA}),
        ("POST", "git/refs", {"ref": "refs/tags/v1", "sha": SHA}),
        ("POST", "pulls", {"title": "t", "head": "gefi/x", "base": "main", "draft": False}),
        ("POST", "pulls", {"title": "t", "head": "stranger:gefi/x", "base": "main", "draft": True}),
    ],
)
def test_a_body_cannot_do_more_than_its_route(flow: Workflow, method: str, path: str, body: dict[str, Any]) -> None:
    refused("route_denied", _Guard(flow.github, SANDBOX).send, method, path, None, body)
    assert flow.github.requests == []


def test_the_routes_know_no_verb_that_removes_or_replaces() -> None:
    assert {method for method, _ in ROUTES} == {"GET", "POST", "PATCH"}


def test_the_grant_is_checked_before_anything_is_sent(flow: Workflow) -> None:
    refused("repository_denied", flow.port.pulls, "example-owner/other")
    flow.h.clock.advance(7 * 86_400)
    refused("expired", flow.port.create_branch, SANDBOX, "gefi/x", flow.base)
    assert flow.github.requests == []


@pytest.mark.parametrize(
    ("facts", "code"),
    [
        ({"id": 1}, "identity_mismatch"),
        ({"full_name": "example-owner/renamed"}, "identity_mismatch"),
        ({"archived": True}, "repository_denied"),
        ({"archived": None}, "repository_denied"),
    ],
)
def test_another_repository_behind_the_name_is_refused(flow: Workflow, facts: dict[str, Any], code: str) -> None:
    flow.github.facts = facts
    refused(code, flow.port.create_branch, SANDBOX, "gefi/x", flow.base)
    assert flow.forge.calls == []


def test_a_repository_that_is_replaced_during_a_task_gets_nothing_more(flow: Workflow) -> None:
    flow.port.create_branch(SANDBOX, "gefi/x", flow.base)

    def replaced(method: str, path: str) -> Response | None:
        if path.endswith("git/commits") and method == "POST":
            flow.github.facts = {"id": 1}
        return None

    flow.github.fail = replaced
    refused("identity_mismatch", flow.port.commit, SANDBOX, "gefi/x", flow.base, flow.base, diff(), "m")
    assert flow.forge.head(SANDBOX, "gefi/x") == flow.base
    for write, arguments in (
        (flow.port.create_branch, ("gefi/y", flow.base)),
        (flow.port.open_draft, ("gefi/x", "main", "t", "b")),
        (flow.port.comment, (1, "b")),
    ):
        refused("identity_mismatch", write, SANDBOX, *arguments)
    assert flow.forge.calls == ["create_branch"]


@pytest.mark.parametrize("change", [{"base": {"repo": {"id": 1}}}, {"draft": False}])
def test_a_pull_request_that_is_not_the_asked_draft_goes_to_a_person(flow: Workflow, change: dict[str, Any]) -> None:
    packet = flow.ready()
    permit = flow.permit(packet)

    def odd(method: str, path: str) -> Response | None:
        if method == "POST" and path.endswith("/pulls"):
            made = {"number": 1, "draft": True, "base": {"repo": {"id": REPOSITORY_ID}}}
            return Response(201, {}, json.dumps(made | change).encode())
        return None

    flow.github.fail = odd
    refused("unexpected_response", flow.desk.publish, permit)
    assert ("effect_in_doubt", "pull") in [(a.kind, a.detail) for a in attention(flow.h.controller)]


def test_a_pull_request_that_is_no_draft_is_not_taken_for_one(flow: Workflow) -> None:
    permit = flow.permit(flow.ready())
    flow.h.crash_at = "pull:sent"
    with pytest.raises(Crash):
        flow.desk.publish(permit)
    flow.h.restart()
    flow.h.clock.advance(121)
    flow.forge.simulate_ready(1)
    refused("pull_not_draft", flow.desk.publish, permit)


@pytest.mark.parametrize(("login", "code"), [("other-account", "identity_mismatch"), ("", "unexpected_response")])
def test_a_token_of_another_account_writes_nothing(flow: Workflow, login: str, code: str) -> None:
    flow.github.login = login
    if not login:  # GitHub does not say who it is.
        flow.github.fail = lambda method, path: Response(403) if path == "/user" else None
    refused(code, flow.port.create_branch, SANDBOX, "gefi/x", flow.base)
    assert flow.forge.calls == []


def test_writes_are_counted_and_other_bases_refused(flow: Workflow) -> None:
    port = again(flow, max_writes=1)
    refused("base_denied", port.open_draft, SANDBOX, "gefi/x", "release", "t", "b")
    port.create_branch(SANDBOX, "gefi/x", flow.base)
    refused("budget_exceeded", port.create_branch, SANDBOX, "gefi/y", flow.base)
    refused("conflict", flow.port.create_branch, SANDBOX, "gefi/x", flow.base)
    assert flow.forge.calls == ["create_branch"]


def test_a_commit_can_add_and_delete_files_and_touches_no_other(flow: Workflow) -> None:
    patch = (
        b"diff --git a/README.md b/README.md\ndeleted file mode 100644\n--- a/README.md\n+++ /dev/null\n"
        b"@@ -1 +0,0 @@\n-one\n"
        b"diff --git a/docs/new.md b/docs/new.md\nnew file mode 100644\n--- /dev/null\n+++ b/docs/new.md\n"
        b"@@ -0,0 +1 @@\n+two\n"
    )
    flow.port.create_branch(SANDBOX, "gefi/x", flow.base)
    new = flow.port.commit(SANDBOX, "gefi/x", flow.base, flow.base, patch, "Subject\n\nBody\n")
    shown = subprocess.run(
        ["git", "-C", flow.forge.repository, "ls-tree", "-r", "--name-only", new], check=True, capture_output=True
    )
    assert shown.stdout.decode().split() == ["docs/new.md", SOURCE]
    assert flow.port.commit_info(SANDBOX, new).parent == flow.base
    refused("conflict", flow.port.commit, SANDBOX, "gefi/x", flow.base, flow.base, patch, "again")
    refused("patch_does_not_apply", flow.port.commit, SANDBOX, "gefi/x", new, flow.base, diff(old="other"), "m")


def test_a_folder_inside_a_repository_changes_nothing_about_a_patch(
    flow: Workflow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Git skips a file without a word when it finds a repository around it."""
    around = tmp_path / "checkout"
    subprocess.run(["git", "init", "--quiet", str(around)], check=True)
    monkeypatch.setattr("tempfile.tempdir", str(around))
    flow.port.create_branch(SANDBOX, "gefi/x", flow.base)
    new = flow.port.commit(SANDBOX, "gefi/x", flow.base, flow.base, diff(), "m")
    assert flow.file(new) == "export const r = halfEven(x);\n"
    assert flow.port.contains(SANDBOX, new, flow.base, diff())
    assert not flow.port.contains(SANDBOX, new, flow.base, diff(new="other"))
    assert not flow.port.contains(SANDBOX, flow.base, flow.base, diff())


def test_a_branch_that_moves_during_the_commit_is_not_overwritten(flow: Workflow) -> None:
    flow.port.create_branch(SANDBOX, "gefi/x", flow.base)

    def fault(point: str) -> None:
        if point == "commit:before":
            flow.forge.fault = lambda point: None
            flow.forge.simulate_push("gefi/x", diff(new="1"), "colleague")

    flow.forge.fault = fault
    refused("conflict", flow.port.commit, SANDBOX, "gefi/x", flow.base, flow.base, diff(), "m")


def test_a_grant_that_ends_during_a_commit_moves_no_branch(flow: Workflow) -> None:
    flow.port.create_branch(SANDBOX, "gefi/x", flow.base)

    def fail(method: str, path: str) -> Response | None:
        if path.endswith("git/blobs") and method == "POST":
            flow.h.clock.advance(7 * 86_400)
        return None

    flow.github.fail = fail
    refused("expired", flow.port.commit, SANDBOX, "gefi/x", flow.base, flow.base, diff(), "m")
    assert flow.forge.head(SANDBOX, "gefi/x") == flow.base


@pytest.mark.parametrize(
    "path", [".github/workflows/x.yml", ".GitHub/actions/a.yml", ".gitmodules", "docs/.gitattributes"]
)
def test_a_patch_cannot_change_what_the_repository_runs(flow: Workflow, path: str) -> None:
    patch = f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+x\n"
    flow.port.create_branch(SANDBOX, "gefi/x", flow.base)
    refused("path_denied", flow.port.commit, SANDBOX, "gefi/x", flow.base, flow.base, patch.encode(), "m")
    assert flow.forge.head(SANDBOX, "gefi/x") == flow.base


def test_comments_go_only_to_the_workflows_own_draft(flow: Workflow) -> None:
    done = flow.publish(flow.ready())
    refused("comment_denied", flow.port.comment, SANDBOX, 999, "x")
    flow.port.comment(SANDBOX, done.number, "x")
    assert flow.forge.calls.count("comment") == 1


def test_only_a_named_person_reviews(flow: Workflow) -> None:
    done = flow.publish(flow.ready())
    for author in ("reader", "stranger", "Reader[bot]"):
        flow.forge.simulate_review(done.number, PullReview(author, "approved", done.head_sha))
    assert [review.named for review in flow.port.reviews(SANDBOX, done.number).items] == [True, False, False]
    flow.github.accounts = {"reader": 42}
    assert not any(
        review.named for review in flow.port.reviews(SANDBOX, done.number).items
    )  # Somebody else has the login now.


def test_a_write_is_sent_once_and_reads_are_repeated(flow: Workflow) -> None:
    seen: list[str] = []

    def fail(method: str, path: str) -> Response | None:
        seen.append(f"{method} {path.rsplit('/', 1)[-1]}")
        return Response(502) if method == "POST" or seen.count(seen[-1]) == 1 else None

    flow.github.fail = fail
    refused("forge_error", flow.port.create_branch, SANDBOX, "gefi/x", flow.base)
    assert seen == ["GET workflow-sandbox", "GET workflow-sandbox", "GET user", "GET user", "POST refs"]


def test_every_conclusion_has_its_own_word(flow: Workflow) -> None:
    words = {
        "skipped": "skipped", "neutral": "skipped", "cancelled": "canceled", "success": "passed", "failure": "failed",
        "timed_out": "failed", "action_required": "pending", "stale": "unavailable", "a new word": "unavailable",
    }  # fmt: skip
    runs = [
        {
            "id": n,
            "name": word,
            "head_sha": SHA,
            "status": "completed",
            "conclusion": word,
            "output": None,
            "app": {"id": 7},
        }
        for n, word in enumerate(words)
    ]
    runs.append({**runs[0], "id": 99, "name": "queued", "status": "queued", "conclusion": None})

    def fail(method: str, path: str) -> Response | None:
        found = {"total_count": len(runs), "check_runs": runs}
        return Response(200, {}, json.dumps(found).encode()) if path.endswith("check-runs") else None

    flow.github.fail = fail
    flow.github.statuses[SHA] = [
        {"id": n, "context": name, "state": state, "creator": {"id": who}, "created_at": f"2026-01-01T00:00:0{n}Z"}
        for n, name, state, who in (
            (1, "x", "success", 5),
            (2, "x", "error", 5),
            (3, "x", "success", 6),
            (4, "y", "pending", 5),
        )
    ]
    seen = flow.port.checks(SANDBOX, SHA)
    assert seen.problem == ""
    assert {c.name: c.status for c in seen.items if c.source == "app:7"} == words | {"queued": "pending"}
    assert {(c.name, c.source): c.status for c in seen.items if c.source != "app:7"} == {
        ("x", "account:5"): "failed", ("x", "account:6"): "passed", ("y", "account:5"): "pending",
    }  # fmt: skip


def test_a_forks_branch_of_the_same_name_is_not_ours(flow: Workflow) -> None:
    item = {
        "number": 7, "draft": True, "body": None, "user": None, "base": {"ref": "main"},
        "head": {"ref": "gefi/x", "sha": SHA, "repo": {"id": 9, "owner": {"login": "stranger"}}},
    }  # fmt: skip
    files = [{"filename": "new.md", "previous_filename": "old.md"}]

    def fail(method: str, path: str) -> Response | None:
        answer: Any = [item] if path.endswith("/pulls") else files if path.endswith("/files") else None
        return Response(200, {}, json.dumps(answer).encode()) if answer else None

    flow.github.fail = fail
    (pull,) = flow.port.pulls(SANDBOX)
    assert (pull.branch, pull.author, pull.paths) == ("stranger:gefi/x", "", ("new.md", "old.md"))


@pytest.mark.parametrize("answer", [b"[]", b"nonsense", b'{"object": {"sha": 5}}'])
def test_an_answer_of_another_shape_is_an_error(flow: Workflow, answer: bytes) -> None:
    flow.port.branches(SANDBOX)
    flow.github.fail = lambda method, path: None if path.endswith(SANDBOX) else Response(200, {}, answer)
    refused("unexpected_response", flow.port.head, SANDBOX, "main")
    refused("unexpected_response", flow.port.create_branch, SANDBOX, "gefi/x", flow.base)


def test_lists_are_read_to_the_end(flow: Workflow) -> None:
    flow.github.page = 2
    for number in range(5):
        flow.port.create_branch(SANDBOX, f"gefi/{number}", flow.base)
    assert [name for name, _ in flow.port.branches(SANDBOX)] == [f"gefi/{number}" for number in range(5)]


def test_a_branch_left_behind_is_reported(flow: Workflow) -> None:
    done = flow.publish(flow.ready())
    flow.port.create_branch(SANDBOX, "gefi/task-unknown", flow.base)
    h, branches = flow.h, flow.port.branches(SANDBOX)
    kinds = [(a.kind, a.detail) for a in attention(h.controller, flow.port.pulls(SANDBOX), branches=branches)]
    assert ("orphaned_branch", "gefi/task-unknown") in kinds
    h.controller.cancel("task-1", factories.HUMAN, "not needed")
    flow.forge.simulate_close(done.number)
    kinds = [(a.kind, a.detail) for a in attention(h.controller, (), branches=branches)]
    assert ("orphaned_branch", branch_of(flow.task.digest())) in kinds


def test_the_published_commit_carries_the_check_output_as_data(flow: Workflow) -> None:
    done = flow.publish(flow.ready())
    flow.forge.simulate_checks(done.head_sha, unit("failed", b"not ok 3 - x"))
    _, feedback = flow.desk.intake("task-1")
    assert feedback.failed_checks[0].message == "The check unit failed in test 3"


def test_the_live_sender_names_one_host_and_keeps_its_token_to_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Any] = []

    class Opener:
        def open(self, request: Any, timeout: float) -> Any:
            asked.append(request)
            raise ConnectionResetError

    monkeypatch.setattr("urllib.request.build_opener", lambda *handlers: Opener())
    sender = HttpsSender(lambda: "invented-token")
    query: Mapping[str, str] = {"page": "1"}
    with pytest.raises(GefiModelError) as error:
        sender.send("POST", "/repos/a/b/pulls", query, {"draft": True})
    assert error.value.code == "unavailable"
    assert "invented-token" not in str(error.value)
    (request,) = asked
    assert request.full_url == "https://api.github.com/repos/a/b/pulls?page=1"
    assert request.get_header("Authorization") == "Bearer invented-token"


def test_nothing_in_the_package_switches_it_on() -> None:
    package = Path(module.__file__).parents[2]
    users = [
        path.relative_to(package).as_posix()
        for path in package.rglob("*.py")
        if any(name in path.read_text(encoding="utf-8") for name in ("GitHubForge(", "HttpsSender("))
    ]
    assert users == []
