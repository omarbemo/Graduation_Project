import os
import socket
import warnings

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


def test_nvidia_leaves_room_and_time_for_the_reasoning(monkeypatch):
    pytest.importorskip("langchain_nvidia_ai_endpoints")    # not a dependency of this project

    def no_network(*args, **kwargs):
        raise AssertionError("the test used the network")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-made-up")
    with warnings.catch_warnings():
        warnings.simplefilter("error")          # `max_tokens` is deprecated there
        llm = make_llm("nvidia")
    # The package sends the limit under this name, and keeps the timeout in its client.
    assert llm._get_payload([], stop=None)["max_tokens"] == 8192
    assert llm._client.timeout == 240
