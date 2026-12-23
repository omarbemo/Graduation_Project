import os
import socket
import subprocess
import sys
import warnings
from pathlib import Path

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


def test_openrouter_missing_key_names_the_env_file(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(SystemExit, match="OPENROUTER_API_KEY") as err:
        make_llm("openrouter")
    assert str(ENV_FILE) in str(err.value)


def test_openrouter_goes_to_openrouter_and_never_asks_twice(monkeypatch):
    pytest.importorskip("langchain_openai")                 # not a dependency of this project

    def no_network(*args, **kwargs):
        raise AssertionError("the test used the network")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-made-up")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    llm = make_llm("openrouter")
    client = llm.root_client                                # what sends the requests
    assert str(client.base_url) == "https://openrouter.ai/api/v1/"
    assert client.api_key == "sk-or-made-up"
    assert client.max_retries == 0                          # a failed request counts too
    assert client.timeout == 240
    assert llm.model_name == "nvidia/nemotron-3.5-super-vl:free"
    assert llm.temperature == 0
    assert make_llm("openrouter", "some/model").model_name == "some/model"


@pytest.mark.parametrize("script", ["ask.py", "demo.py"])
def test_the_scripts_offer_openrouter(script):
    path = Path(__file__).resolve().parents[1] / "scripts" / script
    shown = subprocess.run([sys.executable, str(path), "--help"], capture_output=True,
                           text=True, check=True).stdout
    assert "openrouter" in shown
