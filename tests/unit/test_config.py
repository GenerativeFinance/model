from pathlib import Path

import pytest

from gefi_model.config import load_settings
from gefi_model.errors import ConfigError


def test_defaults_spend_nothing() -> None:
    assert load_settings(env={}).budget_ceiling.cost_microusd == 0


def test_environment_overrides_the_file(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    path.write_text('state_dir = "from-file"\nlease_seconds = 60\n')
    settings = load_settings(path, {"GEFI_MODEL_STATE_DIR": "from-env"})
    assert (settings.state_dir, settings.lease_seconds) == (Path("from-env"), 60)


@pytest.mark.parametrize("text", ["github_token = 'x'", "lease_seconds = 1", "not toml", "allowed_repos = ['bad']"])
def test_unknown_or_invalid_settings_are_refused(tmp_path: Path, text: str) -> None:
    path = tmp_path / "c.toml"
    path.write_text(text)
    with pytest.raises(ConfigError) as refused:
        load_settings(path, {})
    assert refused.value.code == "invalid_config"


def test_a_named_file_must_exist(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_settings(tmp_path / "absent.toml", {})
