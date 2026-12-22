import os

import pytest

from ai_service.llm import ENV_FILE, load_dotenv, make_llm


def test_missing_key_names_the_env_file(monkeypatch):
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    with pytest.raises(SystemExit, match="NVIDIA_API_KEY") as err:
        make_llm("nvidia")
    assert str(ENV_FILE) in str(err.value)


def test_real_environment_wins_over_env_file(tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_KEY", "real")
    (tmp_path / ".env").write_text("SOME_KEY=file\n")
    load_dotenv(tmp_path / ".env")
    assert os.environ["SOME_KEY"] == "real"
