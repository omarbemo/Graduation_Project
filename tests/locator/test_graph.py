import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from ai_service.locator.graph import (
    NullGraph,
    RepowiseGraph,
    callers_from_payload,
    dependencies_from_payload,
    repowise_executable,
)

FIXTURES = Path(__file__).parent / "fixtures"
RW = FIXTURES / "repowise"


def _load(name: str) -> dict:
    return json.loads((RW / name).read_text())


def test_null_graph():
    g = NullGraph()
    assert g.neighbors("function_app.py") == []
    assert g.available() is False


def test_callers_from_payload():
    payload = _load("callers_storage.json")
    assert callers_from_payload(payload, "helpers/storage.py") == [
        "function_app.py",
        "jobs/cleanup.py",
    ]


def test_callers_from_payload_target_error_or_missing():
    assert callers_from_payload(_load("callers_not_found.json"), "nope.py") == []
    assert callers_from_payload({}, "x.py") == []
    assert callers_from_payload({"targets": {"x.py": {"callers": None}}}, "x.py") == []


def test_dependencies_from_payload():
    payload = _load("full_doc_function_app.json")
    assert dependencies_from_payload(payload, "function_app.py") == [
        "helpers/storage.py",
        "util/log.py",
    ]


def test_dependencies_from_payload_without_section():
    assert dependencies_from_payload(_load("callers_not_found.json"), "nope.py") == []
    payload = {"targets": {"a.py": {"docs": {"content_md": "# a\n\n## Overview\n\nx\n"}}}}
    assert dependencies_from_payload(payload, "a.py") == []


def test_repowise_unavailable_without_index(tmp_path):
    g = RepowiseGraph(tmp_path)
    assert g.available() is False
    assert g.neighbors("function_app.py") == []


def test_repowise_unavailable_without_executable(tmp_path, monkeypatch):
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "wiki.db").write_bytes(b"x")
    monkeypatch.setattr("ai_service.locator.graph.repowise_executable", lambda: None)
    g = RepowiseGraph(tmp_path)
    assert g.available() is False
    assert g.neighbors("function_app.py") == []


@pytest.mark.integration
def test_repowise_neighbors(tmp_path):
    exe = repowise_executable()
    if exe is None:
        pytest.skip("repowise executable not found")
    repo = tmp_path / "functions_app"
    shutil.copytree(FIXTURES / "functions_app", repo)
    env = {**os.environ, "REPOWISE_OFFLINE": "1", "REPOWISE_TELEMETRY_DISABLED": "1"}
    subprocess.run(
        [exe, "init", ".", "--no-prose", "--no-editor-setup", "--no-hook",
         "--no-distill-hook", "--no-claude-md", "--no-agents", "--no-codex",
         "--no-workspace", "-y"],
        cwd=repo, env=env, check=True, capture_output=True, timeout=300,
    )
    g = RepowiseGraph(repo)
    assert g.available() is True
    assert ("helpers/storage.py", "imports") in g.neighbors("function_app.py")
    assert ("function_app.py", "imported_by") in g.neighbors("helpers/storage.py")
    # depth 2 from the entry file never returns the start path
    assert "function_app.py" not in [p for p, _ in g.neighbors("function_app.py", depth=2)]
    assert g.neighbors("does_not_exist.py") == []
