import json
import subprocess
from pathlib import Path

import pytest

from ai_service.locator import review
from ai_service.locator.review import CritiqueDisabledError, review_diff

FIXTURES = Path(__file__).parent / "fixtures"
SAMPLE = json.loads((FIXTURES / "critique_finish_sample.json").read_text())
FAILURE = json.loads((FIXTURES / "critique_finish_observed_failure.json").read_text())


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("LOCATOR_CRITIQUE_ENABLED", "1")
    monkeypatch.delenv("LOCATOR_CRITIQUE_BIN", raising=False)
    monkeypatch.setattr(review.shutil, "which", lambda name: "/usr/bin/critique")


def fake_run(calls, payload, returncode):
    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        stdout = payload if isinstance(payload, str) else json.dumps(payload)
        return subprocess.CompletedProcess(argv, returncode, stdout, "")

    return run


def test_parse_sample(enabled, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(review.subprocess, "run", fake_run(calls, SAMPLE, 4))
    result = review_diff(tmp_path, "add delete_blob")
    assert result.findings == SAMPLE["issues"]
    assert result.passed is False
    assert result.raw == SAMPLE
    argv, kwargs = calls[0]
    assert argv == [
        "/usr/bin/critique", "finish", "--repair", "none", "--intent", "add delete_blob", "--json"
    ]
    assert kwargs["cwd"] == tmp_path
    assert kwargs["timeout"] == 600
    assert kwargs["capture_output"] is True and kwargs["text"] is True


def test_pass_on_verified_exit_zero(enabled, monkeypatch, tmp_path):
    payload = {"outcome": "verified", "unknown_key": 1}
    monkeypatch.setattr(review.subprocess, "run", fake_run([], payload, 0))
    result = review_diff(tmp_path, "x")
    assert result.passed is True
    assert result.findings == []


def test_cloud_engine_never_used(enabled, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(review.subprocess, "run", fake_run(calls, SAMPLE, 4))
    review_diff(tmp_path, "x")
    argv = calls[0][0]
    assert not any("cloud" in a for a in argv)
    assert "--engine" not in argv


def test_missing_binary(enabled, monkeypatch, tmp_path):
    monkeypatch.setattr(review.shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="critique CLI not installed"):
        review_diff(tmp_path, "x")


def test_never_repairs(enabled, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(review.subprocess, "run", fake_run(calls, SAMPLE, 4))
    review_diff(tmp_path, "x")
    argv = calls[0][0]
    assert argv[argv.index("--repair") + 1] == "none"
    assert "apply" not in argv and "pack" not in argv


def test_bad_bin_oserror_is_not_installed(enabled, monkeypatch, tmp_path):
    monkeypatch.setenv("LOCATOR_CRITIQUE_BIN", "/nope/critique")

    def run(argv, **kwargs):
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(review.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="^critique CLI not installed$"):
        review_diff(tmp_path, "x")


def test_bin_env_override(enabled, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setenv("LOCATOR_CRITIQUE_BIN", "/opt/critique")
    monkeypatch.setattr(review.subprocess, "run", fake_run(calls, SAMPLE, 4))
    review_diff(tmp_path, "x")
    assert calls[0][0][0] == "/opt/critique"


def test_disabled_raises_and_never_spawns(monkeypatch, tmp_path):
    monkeypatch.delenv("LOCATOR_CRITIQUE_ENABLED", raising=False)

    def boom(*a, **k):
        raise AssertionError("subprocess must not run")

    monkeypatch.setattr(review.subprocess, "run", boom)
    monkeypatch.setattr(review.shutil, "which", boom)
    with pytest.raises(CritiqueDisabledError, match="critique disabled: sends code off-prem"):
        review_diff(tmp_path, "x")
    assert issubclass(CritiqueDisabledError, RuntimeError)


def test_infrastructure_error_is_failure(enabled, monkeypatch, tmp_path):
    monkeypatch.setattr(review.subprocess, "run", fake_run([], FAILURE, 5))
    with pytest.raises(RuntimeError, match="infrastructure_error"):
        review_diff(tmp_path, "x")


def test_non_json_stdout_is_failure(enabled, monkeypatch, tmp_path):
    monkeypatch.setattr(review.subprocess, "run", fake_run([], "not json SECRET", 0))
    with pytest.raises(RuntimeError) as exc:
        review_diff(tmp_path, "x")
    assert "SECRET" not in str(exc.value)


def test_unexpected_exit_code_is_failure(enabled, monkeypatch, tmp_path):
    monkeypatch.setattr(review.subprocess, "run", fake_run([], SAMPLE, 1))
    with pytest.raises(RuntimeError, match="exit code 1"):
        review_diff(tmp_path, "x")


def test_timeout(enabled, monkeypatch, tmp_path):
    def run(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(review.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="critique timed out after 7s"):
        review_diff(tmp_path, "x", timeout_s=7)
