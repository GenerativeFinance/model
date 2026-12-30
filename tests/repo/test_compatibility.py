"""Evidence about three linked models at several commits (#170). A miniature product, integration: mock."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from repo.support import GEFI, Repo, needs_gefi
from repo.test_register import PLAIN, SRC, Files, product, row, sha

from gefi_model.adapters.repo import compatibility as module
from gefi_model.adapters.repo import register as reg
from gefi_model.adapters.repo.compatibility import Once, compatibility, decide, lines_of, meaning, position, render
from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.register import RegisterError
from gefi_model.canonical import digest
from gefi_model.cli import main

CHAIN = ("GF-a", "GF-b", "GF-c")
CODE = {
    "__init__": '"""The engine."""\n',
    "money": "def half_even(x):\n    return round(x)\n",
    "a": "from .money import half_even\n\n\ndef a(x):\n    return half_even(x)\n",
    "b": "from .money import half_even\n\n\ndef b(x):\n    return half_even(x) + 1\n",
    "c": "from .cash import flow\n\n\ndef c(x):\n    return flow(x)\n",
    "cash": "def flow(x):\n    return x\n",
}
PARTS = {"a": ("__init__", "money"), "b": ("__init__", "money"), "c": ("__init__", "cash")}
PROTOCOL = "platform/evaluation/gfm_protocols/"


def world(
    code: dict[str, str] | None = None, parts: Mapping[str, tuple[str, ...]] | None = None, **change: Any
) -> Files:
    """Three models. `change` may replace a tag, an entry module, a protocol or the version list of one of them."""
    code, parts = {**CODE, **(code or {})}, {**PARTS, **(parts or {})}
    tags = {k: f"{k}-1.0.0" for k in "abc"} | change.get("tags", {})
    entries = {k: k for k in "abc"} | change.get("entries", {})
    protocols = {k: f"protocol {k}" for k in "abc"} | change.get("protocols", {})
    files: Files = {f"{SRC}{name}.py": text for name, text in code.items()}
    rows, table = [], ""
    for k in "abc":
        text = json.dumps({
            "modelDefinitionId": f"model-{k}",
            "producer": {
                "version": tags[k], "path": f"{PLAIN}{entries[k]}.py", "sha256": sha(code[entries[k]]),
                "entry": f"gefi_quant.{entries[k]}.{k}",
                "dependencies": [{"path": f"{PLAIN}{p}.py", "sha256": sha(code[p])} for p in parts[k]],
            },
            "evidence": {"protocol": f"evaluation/gfm_protocols/{k}.json", "protocolSha256": sha(protocols[k])},
            **change.get("declare", {}).get(k, {}),
        }, indent=2)  # fmt: skip
        files[f"{reg.DECLARATIONS}{tags[k]}.json"] = text
        files[f"{PROTOCOL}{k}.json"] = protocols[k]
        needed = {"a": ["money"], "b": ["money"], "c": ["cash"]}[k]
        later = [(f"{k}-1.1.0", "{}")] if k in change.get("later", ()) else []
        rows.append(row(k, (tags[k], text), *later, routed=[reg.normal(tags[k])],
                        experiment={"status": "passed", "protocolSha256": sha(protocols[k])}))  # fmt: skip
        if later:
            files[f"{reg.DECLARATIONS}{k}-1.1.0.json"] = "{}"
        table += (
            f'  "{reg.normal(tags[k])}": {{\n    definitionId: "model-{k}", module: "{entries[k]}", tag: "{tags[k]}",\n'
            f'    entry: "{k}", declarationDigest: "{sha(text)}",\n    dependencies: {json.dumps(needed)},\n  }},\n'
        )
        if set(parts[k]) != {"__init__", *needed}:
            rows[-1]["declaredVersions"][0]["importClosure"] = "incomplete"
    pins = "".join(f'  {k}: "{sha(v)}",\n' for k, v in code.items())
    files[reg.PRODUCER] = (
        f"const catalogue: Record<string, CatalogueSpec> = {{\n{table}}};\n"
        f"const moduleHashes: Record<string, string> = {{\n{pins}}};\n"
    )
    return {
        **{k: v for k, v in product(rows).items() if "/declarations/" not in k and "/gefi_quant/" not in k},
        **files,
    }


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path / "product")


def commit(repo: Repo, files: Files) -> str:
    """The commit holds exactly these files."""
    for path in repo.git("ls-files").split("\n"):
        if path and path not in files:
            (repo.path / path).unlink()
    return repo.commit("state", files)


def pair(repo: Repo, old: Files, new: Files) -> dict[str, Any]:
    return compatibility(Git(repo.path), [("old", commit(repo, old)), ("new", commit(repo, new))], CHAIN)


def only(found: dict[str, Any], component: str) -> dict[str, Any]:
    (one,) = found["components"][component]
    result: dict[str, Any] = one
    return result


def test_a_complete_chain_that_did_not_change(repo: Repo) -> None:
    found = pair(repo, world(), {**world(), "README.md": "other"})
    for component in CHAIN:
        assert only(found, component) | {"from": "", "to": ""} == {
            "from": "", "to": "", "result": "identical", "content": "identical", "reasons": [], "changed": [],
            "only_documentation": False, "affected": [], "repeat": [],
        }  # fmt: skip
    assert {d["replay"] for d in found["selected"].values()} == {"may_be_tried"}
    assert {d["other_gates"] for d in found["selected"].values()} == {"not_evaluated"}
    assert {c["qualified"] for p in found["positions"] for c in p["components"].values()} == {"no_record"}


def test_only_the_package_initializer_changed(repo: Repo) -> None:
    """Python runs it before every import, so it counts for all three."""
    code = {"__init__": '"""The engine."""\nROUND = 1\n'}
    found = pair(repo, world(), world(code))
    for component in CHAIN:
        between = only(found, component)
        assert (between["result"], between["only_documentation"]) == ("changed", False)
        assert "exact_reproduction" in between["repeat"]
        assert between["affected"] == ["a-1.0.0", "b-1.0.0", "c-1.0.0"]
    # The same change without new pins: every version is refused.
    stale = world() | {f"{SRC}__init__.py": code["__init__"]}
    found = pair(repo, world(), stale)
    assert [only(found, c)["result"] for c in CHAIN] == ["incomplete"] * 3
    assert found["selected"]["new"]["replay"] == "denied"
    assert "GF-a:dependency_drifted" in found["selected"]["new"]["reasons"]


def test_words_are_told_apart_from_a_calculation(repo: Repo) -> None:
    words = pair(repo, world(), world({"money": '"""Rounds."""\n# half even\n' + CODE["money"]}))
    between = only(words, "GF-a")
    assert (between["result"], between["only_documentation"]) == ("changed", False)  # Its declaration has a new pin.
    assert [(c["field"], c["kind"]) for c in between["changed"]] == [
        ("declaration", "declaration"), ("import", "documentation"), ("register_row", "record"),
    ]  # fmt: skip
    assert "exact_reproduction" not in between["repeat"]
    assert only(words, "GF-c")["result"] == "identical"  # It does not import that file.
    numbers = only(pair(repo, world(), world({"money": CODE["money"].replace("round(x)", "round(x, 2)")})), "GF-a")
    assert "exact_reproduction" in numbers["repeat"]
    assert numbers["affected"] == ["a-1.0.0", "b-1.0.0"]
    assert "same_tag_other_content" in numbers["reasons"]
    plain = b'"""One."""\n\n\ndef f():\n    """Two."""\n    return 1\n'
    assert meaning(plain) == meaning(plain.replace(b"One", b"Three").replace(b"Two", b"Four"))
    assert meaning(plain) != meaning(plain.replace(b"return 1", b"return 2"))
    reads = b'"""One."""\nX = __doc__\n'
    assert meaning(reads) != meaning(reads.replace(b"One", b"Two"))
    assert meaning(b"def (") is None


def test_a_layout_of_the_declaration_is_documentation(repo: Repo) -> None:
    files = world()
    name = f"{reg.DECLARATIONS}c-1.0.0.json"
    tight = json.dumps(json.loads(str(files[name])))
    changed: Files = {k: str(v).replace(sha(str(files[name])), sha(tight)) for k, v in files.items()}
    changed[name] = tight
    between = only(pair(repo, files, changed), "GF-c")
    kinds = {c["kind"] for c in between["changed"]}
    assert "documentation" in kinds
    assert not kinds & {"declaration", "calculation"}


def test_a_renamed_module_moved(repo: Repo) -> None:
    code = {**CODE, "flows": CODE["cash"], "c": CODE["c"]}
    parts = {"c": ("__init__", "cash")}
    renamed = {k: v for k, v in world({"kernel_c": CODE["c"]}, parts, entries={"c": "kernel_c"}).items()
               if k != f"{SRC}c.py"}  # fmt: skip
    between = only(pair(repo, world(code), renamed), "GF-c")
    kinds = {(c["field"], c["kind"]) for c in between["changed"]}
    assert ("kernel", "moved") in kinds
    assert ("entry", "moved") in kinds
    assert not any(kind == "calculation" for _, kind in kinds)
    assert "exact_reproduction" not in between["repeat"]


def test_a_missing_import_is_named_and_adding_it_clears_that_check_alone(repo: Repo) -> None:
    short = world(parts={"c": ("cash",)})
    found = pair(repo, short, {**short, "README.md": "other"})
    between = only(found, "GF-c")
    # Not changing does not make it compatible.
    assert (between["result"], between["content"]) == ("incomplete", "identical")
    assert found["positions"][0]["components"]["GF-c"]["not_pinned"] == [f"{SRC}__init__.py"]
    assert found["selected"]["new"]["reasons"] == ["GF-c:import_closure_incomplete"]
    fixed = pair(repo, short, world())
    assert fixed["selected"]["old"]["replay"] == "denied"
    assert fixed["selected"]["new"] == {
        "commit": fixed["roles"][1]["commit"], "replay": "may_be_tried", "reasons": [], "other_gates": "not_evaluated",
    }  # fmt: skip
    # Another open question stays open.
    other = world()
    other[f"{PROTOCOL}c.json"] = "another protocol"
    still = pair(repo, short, other)["selected"]["new"]
    assert still["reasons"] == ["GF-c:protocol_not_verified"]


def test_nested_initializer_imports_invalidate_the_declaration(repo: Repo) -> None:
    files = world(
        {
            "c": "from .nested.cash import flow\n\ndef c(x):\n    return flow(x)\n",
            "nested/__init__": "from .helper import adjust\n",
            "nested/cash": CODE["cash"],
            "nested/helper": "def adjust(x):\n    return x + 1\n",
        }
    )
    one = commit(repo, files)
    two = commit(repo, {**files, f"{SRC}nested/helper.py": "def adjust(x):\n    return x + 2\n"})
    found = compatibility(Git(repo.path), [("base", one), ("changed", two)], CHAIN)
    component = found["positions"][0]["components"]["GF-c"]
    assert {f"{SRC}nested/__init__.py", f"{SRC}nested/helper.py"} <= set(component["not_pinned"])
    comparison = only(found, "GF-c")
    assert "exact_reproduction" in comparison["repeat"]
    assert "c-1.0.0" in comparison["affected"]


def test_a_study_changed_at_the_same_identity_requires_revalidation(repo: Repo) -> None:
    files = world()
    view = json.loads(str(files[reg.REGISTER]))
    study: dict[str, Any] = {"studyId": "repeat-a", "outcome": {"recordedStatus": "passed"}}
    view["models"][0]["registeredStudies"] = [study]
    original = {**files, reg.REGISTER: json.dumps(view)}
    study["outcome"]["recordedStatus"] = "failed"
    found = pair(repo, original, {**files, reg.REGISTER: json.dumps(view)})
    assert {row["kind"] for row in only(found, "GF-a")["changed"]} >= {"study"}
    assert "registered_studies" in only(found, "GF-a")["repeat"]


def test_an_exception_in_the_products_ci_completes_nothing(repo: Repo) -> None:
    short = world(parts={"c": ("cash",)}) | {
        module.RATCHET: "ALLOWLIST = {\n    'c-1.0.0.json': ('__init__.py',),\n}\n"
    }
    held = position(Git(repo.path), commit(repo, short), CHAIN)["components"]["GF-c"]
    assert held["state"] == "incomplete"
    (cited,) = [c for c in held["citations"] if c["what"] == "exception_in_ci"]
    assert (cited["path"], cited["line_start"]) == (module.RATCHET, 2)


def test_a_later_version_is_not_the_routed_one(repo: Repo) -> None:
    found = pair(repo, world(), world(later=("b",)))
    between, new = only(found, "GF-b"), found["positions"][1]["components"]["GF-b"]
    assert (new["version"], new["routed"]) == ("b-1.0.0", ["b-1_0_0"])
    assert new["declared_versions"]["b-1.1.0"]["routed"] is False
    assert [(c["field"], c["kind"]) for c in between["changed"]] == [("declared_versions", "record")]
    assert (between["affected"], between["repeat"]) == ([], ["register_join"])


def test_ambiguous_names_are_unavailable(repo: Repo) -> None:
    files = world()
    table = json.loads(str(files[reg.REGISTER]))
    table["models"][1]["slug"] = "a"
    twice = {**files, reg.REGISTER: json.dumps(table)}
    between = only(pair(repo, files, twice), "GF-a")
    assert (between["result"], between["reasons"]) == ("unavailable", ["join_ambiguous"])
    table = json.loads(str(files[reg.REGISTER]))
    table["models"][2]["routedApiVersions"].append("c-1_1_0")
    found = pair(repo, files, {**files, reg.REGISTER: json.dumps(table)})
    assert only(found, "GF-c")["reasons"] == ["version_ambiguous"]
    assert only(found, "GF-a")["result"] == "identical"
    found = compatibility(Git(repo.path), [("one", commit(repo, files))], ("GF-a", "GF-z"))
    assert found["selected"]["one"]["reasons"] == ["GF-z:component_not_registered"]


def test_a_moved_citation_is_no_change_and_points_to_the_new_lines(repo: Repo) -> None:
    files = world()
    table = json.loads(str(files[reg.REGISTER]))
    moved = {**files, reg.REGISTER: json.dumps({**table, "models": table["models"][::-1]}, indent=1)}
    found = pair(repo, {**files, reg.REGISTER: json.dumps(table, indent=1)}, moved)
    assert [only(found, c)["result"] for c in CHAIN] == ["identical"] * 3
    places = [
        next(c for c in p["components"]["GF-a"]["citations"] if c["what"] == "register") for p in found["positions"]
    ]
    assert places[0]["line_start"] != places[1]["line_start"]
    for place, where in zip(places, found["positions"], strict=True):
        text = repo.git("show", f"{where['commit']}:{place['path']}").split("\n")
        cited = "\n".join(text[place["line_start"] - 1 : place["line_end"]])
        assert json.loads(cited.strip().rstrip(","))["experimentId"] == "GF-a"


def test_lines_of_a_pointer() -> None:
    text = '{\n "a": [1, {"b": "x, ]"},\n  {"c":\n   [2]}],\n "d": null\n}'
    assert lines_of(text, "") == (1, 6)
    assert lines_of(text, "/a/1") == (2, 2)
    assert lines_of(text, "/a/2/c") == (4, 4)
    assert lines_of(text, "/d") == (5, 5)
    for lost in ("/z", "/a/7"):
        with pytest.raises(RegisterError, match="place_not_found"):
            lines_of(text, lost)


def test_a_commit_or_clone_that_is_not_there(repo: Repo) -> None:
    first = commit(repo, world())
    found = compatibility(Git(repo.path), [("old", first), ("new", "f" * 40)], CHAIN)
    assert {only(found, c)["result"] for c in CHAIN} == {"unavailable"}
    assert (found["selected"]["old"]["replay"], found["selected"]["new"]["replay"]) == ("may_be_tried", "denied")
    with pytest.raises(RegisterError, match="roles_repeated"):
        compatibility(Git(repo.path), [("old", first), ("old", first)], CHAIN)


def test_a_cached_position_cannot_supply_a_missing_local_commit(repo: Repo, tmp_path: Path) -> None:
    one = commit(repo, world())
    report = compatibility(Git(repo.path), [("old", one)], CHAIN)
    absent = Repo(tmp_path / "different-product")
    absent.commit("other", {"README.md": "# Another history\n"})
    replay = compatibility(Git(absent.path), [("old", one)], CHAIN, previous=report)
    assert replay["selected"]["old"]["replay"] == "denied"
    assert replay["positions"][0]["components"]["GF-a"]["state"] == "unavailable"


def test_lock_proposal_includes_changed_validation_files(repo: Repo) -> None:
    old = commit(repo, {"tests/test_a.py": "old\n", "main.py": "unchanged\n"})
    git = Git(repo.path)
    entries = git.ls_tree(old)
    new = commit(repo, {"tests/test_a.py": "new\n", "main.py": "unchanged\n"})
    lock = {
        "base": {"commit": old},
        "authorities": [],
        "components": [{
            "issue": 123, "consumers": [2], "files": [{"path": "main.py", "base_blob": entries["main.py"][1]}],
            "tests": [{"path": "tests/test_a.py", "base_blob": entries["tests/test_a.py"][1]}],
        }],
    }  # fmt: skip
    proposal = module.lock_diff(git, lock, new)
    assert proposal["proposal"] == "not_applied"
    assert proposal["affected_components"] == [
        {"issue": 123, "consumers": [2], "changed_paths": ["tests/test_a.py"],
         "validation": [{"path": "tests/test_a.py", "state": "not_run"}]}
    ]  # fmt: skip


def test_the_output_before_saves_all_reads_and_changes_nothing(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    one, two = commit(repo, world()), commit(repo, world({"money": CODE["money"] + "\n\nX = 1\n"}))
    first = compatibility(Git(repo.path), [("old", one)], CHAIN)
    clean, more = Once(Git(repo.path)), Once(Git(repo.path))
    whole = compatibility(clean, [("old", one), ("new", two)], CHAIN)
    again = compatibility(more, [("old", one), ("new", two)], CHAIN, previous=first)
    assert json.dumps(again) == json.dumps(whole)
    assert more.reads < clean.reads
    nothing = Once(Git(repo.path))
    assert compatibility(nothing, [("old", one), ("new", two)], CHAIN, previous=whole) == whole
    assert nothing.reads == 0

    # Neither an edited output, nor one that other code or other components made, is used.
    edited = json.loads(json.dumps(whole))
    edited["positions"][1]["components"]["GF-a"]["state"] = "complete-ish"
    resealed = {k: v for k, v in whole.items() if k != "sha256"} | {
        "positions": [p | {"read_with": "0" * 64} for p in whole["positions"]]
    }
    for held in (edited, resealed | {"sha256": digest(resealed)}, {"sha256": "x"}):
        read = Once(Git(repo.path))
        assert compatibility(read, [("old", one), ("new", two)], CHAIN, previous=held) == whole
        assert read.reads == clean.reads


def test_no_file_is_read_twice(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    one, two = commit(repo, world()), commit(repo, world({"money": CODE["money"] + "# x\n"}))
    seen: list[str] = []
    real = Git.blobs

    def counted(self: Git, oids: Any) -> dict[str, bytes]:
        wanted = list(oids)
        seen.extend(wanted)
        return real(self, wanted)

    monkeypatch.setattr(Git, "blobs", counted)
    compatibility(Git(repo.path), [("old", one), ("new", two)], CHAIN)
    assert len(seen) == len(set(seen))


def test_evidence_of_two_commits_is_not_mixed(repo: Repo) -> None:
    found = pair(repo, world(), {**world(), "README.md": "other"})
    old, new = found["positions"]
    assert decide(new, dict.fromkeys(CHAIN, new["commit"]))["replay"] == "may_be_tried"
    mixed = decide(new, {"GF-a": new["commit"], "GF-b": old["commit"], "GF-c": new["commit"]})
    assert (mixed["replay"], mixed["reasons"]) == ("denied", ["GF-b:evidence_of_another_commit"])
    short = decide(new, {"GF-a": new["commit"], "GF-b": new["commit"]})
    assert short["reasons"] == ["GF-c:evidence_missing"]
    assert decide(new, {**dict.fromkeys(CHAIN, new["commit"]), "GF-x": ""})["reasons"] == ["GF-x:component_unknown"]


def test_the_command(repo: Repo, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    one = commit(repo, world())
    two = commit(repo, world(parts={"c": ("cash",)}))
    base = ["compatibility", "--repo", str(repo.path), "--at", f"lock={one}", "--at", f"new={two}"]
    base += [part for c in CHAIN for part in ("--component", c)]
    assert main(base) == 1  # The last commit may not be replayed.
    out = capsys.readouterr().out
    file = tmp_path / "before.json"
    file.write_text(out)
    assert main([*base, "--previous", str(file)]) == 1
    assert capsys.readouterr().out == out
    assert main([*base, "--text"]) == 1
    text = capsys.readouterr().out
    assert text == render(json.loads(out))
    assert "replay denied" in text
    before = subprocess.run(["git", "status", "--porcelain"], check=True, capture_output=True).stdout
    assert main([*base, "--propose-lock", "new"]) == 0
    proposal = json.loads(capsys.readouterr().out)
    assert (proposal["proposal"], proposal["base"]["new"]) == ("not_applied", two)
    assert subprocess.run(["git", "status", "--porcelain"], check=True, capture_output=True).stdout == before
    assert main([*base, "--propose-lock", "other"]) != 0


COMMITS = {
    "lock": "a81d26931d59006789e1157a0260df00c39da205",
    "library": "61d787a315a1883012273075efe56de12951be94",
    "observed": "096bc9ba1a46547cedf7288efea3dc38d97255e2",
    "latest": "1d9fd970e57a291af0a9ec3661604a47cbe2c99d",
}


@needs_gefi
@pytest.mark.requires_gefi
def test_the_chain_at_four_commits_of_the_product() -> None:
    """The findings of #170, read again. Digests are the ones that the issue states."""
    git = Git(GEFI)
    look = ["git", "-C", GEFI, "cat-file", "-e"]
    here = {
        r: c for r, c in COMMITS.items() if not subprocess.run([*look, c], check=False, capture_output=True).returncode
    }
    if len(here) < 2:
        pytest.skip("fewer than two of the commits are in this clone")
    found = compatibility(git, list(here.items()))
    assert {row["result"] for row in found["components"]["GF-M31"]} == {"identical"}
    assert {row["result"] for row in found["components"]["GF-M38"]} == {"incomplete"}
    assert {row["content"] for row in found["components"]["GF-M38"]} == {"identical"}
    for at in found["positions"]:
        parts = at["components"]
        assert [parts[c]["routed"] for c in module.CHAIN] == [
            ["startup-1_0_0"],
            ["vc-valuation-1_0_0"],
            ["runway-1_0_0"],
        ]
        runway = parts["GF-M38"]
        assert runway["declaration"]["sha256"] == "2c7c31dcc095de4531006b1fd42b17d88a3cedb2fadbcc458ee85df7b3d99915"
        assert runway["kernel"]["sha256"] == "0cdc98aabe7602421f2b05be8fb78b4e2a7a7fdf791ce66376289086ebc3a075"
        assert runway["not_pinned"] == [f"{SRC}__init__.py"]
        assert ("vc-valuation-1.1.0" in parts["GF-M32"]["declared_versions"]) == (at["commit"] != COMMITS["lock"])
    assert all(d["reasons"] == ["GF-M38:import_closure_incomplete"] for d in found["selected"].values())


MOCK = Path(__file__).parent / "data" / "component-compatibility.mock.json"


def test_the_example_for_other_lanes_is_the_committed_one(repo: Repo) -> None:
    """Sessions D, E and F can build on this file. Its `read_with` is zero, because that follows the code."""
    found = pair(repo, world(parts={"c": ("cash",)}), world({"money": CODE["money"] + "X = 1\n"}, later=("b",)))
    body = {k: v for k, v in found.items() if k != "sha256"} | {
        "integration": "mock",
        "positions": [{**p, "read_with": "0" * 64} for p in found["positions"]],
    }
    made = json.dumps(body | {"sha256": digest(body)}, indent=1, sort_keys=True) + "\n"
    assert MOCK.read_text() == made
    assert [only(found, c)["result"] for c in CHAIN] == ["changed", "changed", "incomplete"]


def test_a_declaration_that_is_missing_at_both_commits(repo: Repo) -> None:
    """There is no kernel on either side, which ended in a KeyError (found by session F in review)."""
    gone = f"{reg.DECLARATIONS}c-1.0.0.json"
    old, new = ({p: t for p, t in files.items() if p != gone} for files in (world(), world(protocols={"a": "other"})))
    found = pair(repo, old, new)
    assert only(found, "GF-c")["result"] in ("incomplete", "unavailable")
    assert only(found, "GF-c")["reasons"]
    assert {d["replay"] for d in found["selected"].values()} == {"denied"}
    assert only(found, "GF-b")["result"] == "identical"


def test_one_removed_import_and_two_new_ones_with_its_bytes(repo: Repo) -> None:
    """One of the two is the moved file and the other is new (found by session F in review)."""
    both = "from .cash_a import flow\nfrom .cash_b import flow as other\n\n\ndef c(x):\n    return flow(x) + other(x)\n"
    more = {"cash_a": CODE["cash"], "cash_b": CODE["cash"], "c": both}
    parts = {"c": ("__init__", "cash_a", "cash_b")}
    for old, new, rows in (
        (world(), world(more, parts=parts), [("cash.py", "cash_a.py"), (None, "cash_b.py")]),
        (world(more, parts=parts), world(), [("cash_a.py", "cash.py"), ("cash_b.py", None)]),
    ):
        found = pair(repo, old, new)
        sides = [p["components"]["GF-c"] for p in found["positions"]]
        names = [
            tuple(None if side is None else Path(side["path"]).name for side in (x, y))
            for _, x, y in module._files(*sides)[1:]
        ]
        assert [n for n in names if n != ("__init__.py", "__init__.py")] == rows
        assert only(found, "GF-c")["content"] == "changed"


def test_stale_accountability_record_invalidates_only_its_component(repo: Repo) -> None:
    files = world()
    tag = "a-1.0.0"
    path = reg.ACCOUNTABILITY + tag + ".json"
    declaration = files[reg.DECLARATIONS + tag + ".json"]
    assert isinstance(declaration, str)
    sidecar = {
        "record": "model-version-accountability",
        "version": tag,
        "declarationSha256": sha(declaration),
        "owner": "Test team",
    }
    old = files | {path: json.dumps(sidecar)}
    new = files | {path: json.dumps({**sidecar, "declarationSha256": "0" * 64})}
    result = pair(repo, old, new)
    current = result["positions"][-1]["components"]
    assert current["GF-a"]["reasons"] == ["ownership_not_verified"]
    assert current["GF-a"]["qualified"] == "no_record"
    assert result["selected"]["new"]["reasons"] == ["GF-a:ownership_not_verified"]
    assert {only(result, name)["result"] for name in ("GF-b", "GF-c")} == {"identical"}
    assert "ownership_record" in only(result, "GF-a")["repeat"]


def test_changed_registered_study_source_is_detected_without_a_register_edit(repo: Repo) -> None:
    files = world()
    document = json.loads(str(files[reg.REGISTER]))
    document["models"][0]["registeredStudies"] = [
        {"studyId": "dummy", "protocolFile": "dummy.json", "protocolSha256": sha("planned")}
    ]
    path = reg.STUDY_PROTOCOLS + "dummy.json"
    old = files | {reg.REGISTER: json.dumps(document), path: "planned"}
    found = pair(repo, old, old | {path: "changed"})
    checked = only(found, "GF-a")
    assert [(change["field"], change["kind"]) for change in checked["changed"]] == [("study_records", "study")]
    assert checked["repeat"] == ["registered_studies"]
    assert {only(found, name)["result"] for name in ("GF-b", "GF-c")} == {"identical"}


def test_nested_protocol_binds_the_experiment_file_not_another_study(repo: Repo) -> None:
    expected, other = "GF-a.json", "other.json"
    files = world()
    protocol = files[f"{PROTOCOL}a.json"]
    assert isinstance(protocol, str)

    def at(name: str) -> Files:
        changed = world(
            declare={
                "a": {
                    "evidence": {
                        "registered": {
                            "protocol": f"evaluation/gfm_protocols/{name}",
                            "protocolSha256": sha(protocol),
                        }
                    },
                }
            }
        )
        return changed | {f"{PROTOCOL}{expected}": protocol, f"{PROTOCOL}{other}": protocol}

    result = pair(repo, at(expected), at(other))
    old, new = (position["components"]["GF-a"] for position in result["positions"])
    assert old["state"] == "complete"
    assert new["reasons"] == ["protocol_not_verified"]  # identical bytes, different protocol identity
    assert new["qualified"] == "no_record"
