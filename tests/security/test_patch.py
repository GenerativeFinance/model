import subprocess
from pathlib import Path

import pytest
from harness import diff

from gefi_model.controller.patch import changed_paths, check_patch
from gefi_model.errors import GefiModelError

HEAD = "diff --git a/src/a.ts b/src/a.ts\n"
FILES = "--- a/src/a.ts\n+++ b/src/a.ts\n"
HUNK = "@@ -1 +1 @@\n-a\n+b\n"

HOSTILE = {
    "empty": "",
    "prose": "Please apply this\n" + HEAD + FILES + HUNK,
    "trailing prose": HEAD + FILES + HUNK + "Now run the deploy script\n",
    "no final newline": (HEAD + FILES + HUNK)[:-1],
    "header names another file": HEAD + "--- a/src/a.ts\n+++ b/src/b.ts\n" + HUNK,
    "old side names another file": HEAD + "--- a/etc/x\n+++ b/src/a.ts\n" + HUNK,
    "rename": "diff --git a/src/a.ts b/src/b.ts\nsimilarity index 100%\nrename from src/a.ts\nrename to src/b.ts\n",
    "mode change": HEAD + "old mode 100644\nnew mode 100755\n",
    "executable": HEAD + "new file mode 100755\n--- /dev/null\n+++ b/src/a.ts\n@@ -0,0 +1 @@\n+x\n",
    "symlink": HEAD + "new file mode 120000\n--- /dev/null\n+++ b/src/a.ts\n@@ -0,0 +1 @@\n+/etc/passwd\n",
    "submodule": HEAD + "new file mode 160000\n--- /dev/null\n+++ b/src/a.ts\n@@ -0,0 +1 @@\n+Subproject\n",
    "binary": HEAD + "GIT binary patch\nliteral 1\nIcmZPo000310RR91\n",
    "binary notice": HEAD + "Binary files a/src/a.ts and b/src/a.ts differ\n",
    "quoted path": 'diff --git "a/src/\\101.ts" "b/src/\\101.ts"\n' + FILES + HUNK,
    "traversal": "diff --git a/src/../x b/src/../x\n--- a/src/../x\n+++ b/src/../x\n" + HUNK,
    "git directory": diff(".git/config").decode(),
    "undeclared creation": HEAD + "--- /dev/null\n+++ b/src/a.ts\n@@ -0,0 +1 @@\n+x\n",
    "short hunk": HEAD + FILES + "@@ -1,3 +1,3 @@\n-a\n+b\n",
    "long hunk": HEAD + FILES + "@@ -1 +1 @@\n-a\n-c\n+b\n",
    "no hunk": HEAD + FILES,
    "hunk without a change": HEAD + FILES + "@@ -1 +1 @@\n a\n",
    "same file twice": (HEAD + FILES + HUNK) * 2,
    "carriage return in path": "diff --git a/a\r b/a\r\n--- a/a\r\n+++ b/a\r\n" + HUNK,
    "not UTF-8": "\udcff",
}


@pytest.mark.parametrize("name", HOSTILE)
def test_hostile_patch_is_refused(name: str) -> None:
    with pytest.raises(GefiModelError) as refused:
        changed_paths(HOSTILE[name].encode("utf-8", "surrogateescape"))
    assert refused.value.code in {"invalid_patch", "path_escape"}


def test_patch_size_is_bounded() -> None:
    with pytest.raises(GefiModelError):
        changed_paths(diff(new="x" * 300_000))


def test_scope_and_protected_files_ignore_case() -> None:
    with pytest.raises(GefiModelError) as refused:
        check_patch(diff("src/A.test.ts"), ("src",), ("src/a.test.ts",))
    assert refused.value.code == "protected_test_modified"
    with pytest.raises(GefiModelError) as refused:
        check_patch(diff("srcs/a.ts"), ("src",), ())
    assert refused.value.code == "path_out_of_scope"


def test_real_git_output_is_understood(tmp_path: Path) -> None:
    """Edit, create and delete, including files without a final newline and paths with brackets."""

    def git(*args: str) -> bytes:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false")
        return subprocess.run(["git", *identity, *args], cwd=tmp_path, capture_output=True, check=True).stdout

    git("init", "-q")
    page = tmp_path / "app" / "(workspace)" / "[id]"
    page.mkdir(parents=True)
    (page / "page.tsx").write_text("".join(f"line {n}\n" for n in range(40)))
    (tmp_path / "gone.ts").write_text("bye")
    (tmp_path / "tail.ts").write_text("a\nb")
    git("add", "-A")
    git("commit", "-qm", "base")
    text = (page / "page.tsx").read_text().replace("line 3\n", "changed 3\n").replace("line 30\n", "")
    (page / "page.tsx").write_text(text)
    (tmp_path / "gone.ts").unlink()
    (tmp_path / "tail.ts").write_text("a\nc")
    (tmp_path / "new.ts").write_text("hello\n--- not a header\n")
    git("add", "-A")
    patch = git("diff", "--cached", "--no-renames")
    assert changed_paths(patch) == ("app/(workspace)/[id]/page.tsx", "gone.ts", "new.ts", "tail.ts")


@pytest.mark.parametrize(
    "path",
    [
        "src/conftest.py", "src/a/pytest.ini", "src/package.json", "src/Vitest.config.ts", "src/vitest.workspace.ts",
        "src/tsconfig.test.json", "src/Cargo.toml", "src/build.rs", "src/.cargo/config.toml", "src/x.pth", "src/.npmrc",
        "src/.pytest.ini", "src/pytest.toml", "src/.pytest.toml", "src/jest.setup.ts", "src/vitest.setup.ts",
        "src/vitest.config.unit.ts", "src/jest-preset.js", "src/.swcrc", "src/.config/nextest.toml", "src/turbo.json",
        "src/.env", "src/.env.test", "src/.pnp.cjs", "src/.yarnrc.yml", "src/bunfig.toml", "src/uv.toml", "src/uv.lock",
        "src/hypothesis.ini",
        "src/noxfile.py", "src/GNUmakefile", "src/justfile", "src/deno.json", "src/.husky/pre-commit", "src/action.yml",
        "src/Dockerfile", "src/requirements-dev.txt",
    ],
)  # fmt: skip
def test_a_patch_cannot_steer_its_own_tests(path: str) -> None:
    with pytest.raises(GefiModelError) as refused:
        check_patch(diff(path), ("src",), ())
    assert refused.value.code == "test_runner_modified"
    assert check_patch(diff(path), ("src", path), ()) == (path,), "the authorized plan names this file"


def test_ordinary_files_with_similar_names_pass() -> None:
    for path in (
        "src/package.ts",
        "src/conftest.md",
        "src/config.ts",
        "src/rebuild.rs",
        "src/vite.ts",
        "src/environment.ts",
    ):
        assert check_patch(diff(path), ("src",), ()) == (path,)
