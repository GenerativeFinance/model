"""The last value that a limit allows, and the first one that it refuses."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import factories
import pytest
from factories import rebuild
from isolation.world import NOW, World, stamp

from gefi_model.config import Settings
from gefi_model.contracts import parse_timestamp
from gefi_model.errors import PolicyError
from gefi_model.policy.broker import _MAX_REQUEST
from gefi_model.policy.checks import check_request, check_task
from gefi_model.policy.common import MAX_PATH, MAX_SEGMENTS, Denied, path_key
from gefi_model.policy.grants import MAX_GRANT_SECONDS


@pytest.fixture
def world(tmp_path: Path) -> World:
    made = World(tmp_path)
    made.start()
    return made


def test_a_path_may_have_its_full_length_and_depth() -> None:
    assert path_key("a" * MAX_PATH)
    assert path_key("/".join("a" * MAX_SEGMENTS))
    for path in ("", "a" * (MAX_PATH + 1), "/".join("a" * (MAX_SEGMENTS + 1))):
        with pytest.raises(Denied) as caught:
            path_key(path)
        assert caught.value.code == "path_malformed"


def test_a_request_may_have_its_full_size(world: World) -> None:
    """Both are no request of this policy. Only the shorter one is read far enough to find that out."""
    grant = world.register()
    body = b'{"contract":"gefi.model.broker-request.v1","capability":"unknown","x":""}'
    for size, code in ((_MAX_REQUEST, "operation_denied"), (_MAX_REQUEST + 1, "request_malformed")):
        with pytest.raises(Denied) as caught:
            world.broker.invoke(world.caller, grant, body.replace(b'""', b'"' + b"x" * (size - len(body)) + b'"'))
        assert caught.value.code == code, size


def test_documents_end_in_the_second_that_they_name() -> None:
    task, plan, request = factories.task(), factories.plan(), factories.request()
    end, late = parse_timestamp(task.expires_at), parse_timestamp(request.expires_at)
    check_task(task, Settings(), end - timedelta(seconds=1))
    with pytest.raises(PolicyError) as caught:
        check_task(task, Settings(), end)
    assert caught.value.code == "expired"
    most = next(step for step in plan.steps if step.step_id == request.step_id).budget.max_attempts
    check_request(rebuild(request, attempt=most), task, plan, late - timedelta(seconds=1))
    with pytest.raises(PolicyError) as caught:
        check_request(request, task, plan, late)
    assert caught.value.code == "expired"
    with pytest.raises(PolicyError) as caught:
        check_request(rebuild(request, attempt=most + 1), task, plan, late - timedelta(seconds=1))
    assert caught.value.code == "budget_exceeded"


def test_a_grant_lasts_at_least_a_second_and_at_most_its_longest_time(world: World) -> None:
    def ending(seconds: int, nonce: str) -> dict[str, object]:
        return {**world.grant_body(), "grant_id": f"grant-{nonce}", "expires_at": stamp(NOW + seconds)}

    for seconds in (0, -1, MAX_GRANT_SECONDS + 1):
        with pytest.raises(Denied) as caught:
            world.register(ending(seconds, "a"))
        assert caught.value.code == "count_out_of_range", seconds
    assert world.register(ending(1, "b"))
    assert world.register(ending(MAX_GRANT_SECONDS, "c"))
