import pytest

from gefi_model.canonical import canonical_bytes, digest, strict_loads
from gefi_model.errors import ContractError
from gefi_model.paths import any_overlap, covers, normalize_path, outside_scope


def test_canonical_bytes_are_fixed() -> None:
    assert canonical_bytes({"b": [1, True, None], "a": "é"}) == '{"a":"é","b":[1,true,null]}'.encode()
    # Computed independently with `printf '{"a":1}' | sha256sum`.
    assert digest({"a": 1}) == "015abd7f5cc57a2dd94b7590f04ad8084273905ee33ec5cebeae62276a97f862"


@pytest.mark.parametrize("value", [1.5, float("nan"), {1: "a"}, {"a": (1,)}, b"x", "\ud800", {"\ud800": 1}])
def test_values_without_a_canonical_form_are_refused(value: object) -> None:
    with pytest.raises(ContractError) as refused:
        canonical_bytes(value)
    assert refused.value.code == "non_canonical_value"


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (b'{"a":1,"a":2}', "duplicate_key"),
        (b'{"a":1.0}', "non_canonical_value"),
        (b'{"a":NaN}', "non_canonical_value"),
        (b'{"a":"\\ud800"}', "non_canonical_value"),
        (b"\xff", "invalid_json"),
        (b"{", "invalid_json"),
        (b"[" * 100_000, "invalid_json"),
        (b"[" * 100 + b"]" * 100, "non_canonical_value"),
        (b"9" * 5000, "invalid_json"),
        (b" " * (4 * 1024 * 1024 + 1), "invalid_json"),
    ],
)
def test_strict_loads_refuses_ambiguous_or_hostile_json(raw: bytes, code: str) -> None:
    with pytest.raises(ContractError) as refused:
        strict_loads(raw)
    assert refused.value.code == code


@pytest.mark.parametrize("path", ["a", "platform/apps/web/src/app/(workspace)/[id]/page.tsx", ".github/ci.yml", "a..b"])
def test_ordinary_repository_paths_are_accepted(path: str) -> None:
    assert normalize_path(path) == path


def test_scope_covers_by_segment_and_ignores_case_and_unicode_form() -> None:
    assert covers("src/a", "src/a")
    assert covers("src/a", "src/a/b.ts")
    assert not covers("src/a", "src/ab.ts")
    assert not covers("src/a/b.ts", "src/a")
    assert covers("SRC/a", "src/A/b.ts")
    assert covers("src/caf\u00e9", "src/cafe\u0301/x")
    assert any_overlap(["src/a/b"], ["docs", "src/a"]) == ("src/a/b", "src/a")
    assert any_overlap(["src/a"], ["src/b"]) is None
    assert outside_scope(["src/a/x", "lib/y"], ["src"]) == ["lib/y"]
