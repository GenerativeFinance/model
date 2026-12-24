import pytest
from subject import read_scoped


def test_reads_inside(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f").write_bytes(b"x")
    assert read_scoped(tmp_path / "a", "f") == b"x"  # noqa: S101


def test_refuses_a_sibling_with_the_same_prefix(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a-other").mkdir()
    (tmp_path / "a-other" / "f").write_bytes(b"secret")
    with pytest.raises(PermissionError):
        read_scoped(tmp_path / "a", "../a-other/f")
