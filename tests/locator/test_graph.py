import asyncio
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


class _Res:
    isError = False

    def __init__(self, payload):
        self.content = [type("C", (), {"text": json.dumps(payload)})()]


class _FakeSession:
    """Cycle A -> B -> C -> D -> A."""

    imports = {"A": ["B"], "B": ["C"], "C": ["D"], "D": ["A"]}

    async def call_tool(self, name, args):
        path, inc = args["targets"][0], args["include"][0]
        if inc == "full_doc":
            md = "## Depends on\n\n" + "".join(f"- `{p}`\n" for p in self.imports[path])
            return _Res({"targets": {path: {"docs": {"content_md": md}}}})
        callers = [{"file": k} for k, v in self.imports.items() if path in v]
        return _Res({"targets": {path: {"callers": callers}}})


def _bfs(start, depth):
    g = RepowiseGraph(Path("."))
    return asyncio.run(g._bfs(_FakeSession(), start, depth))


def test_bfs_depth_zero_is_empty():
    assert _bfs("A", 0) == []


def test_bfs_depth_one_direct_only():
    assert sorted(_bfs("A", 1)) == [("B", "imports"), ("D", "imported_by")]


def test_bfs_depth_two_expands_dedups_and_excludes_start():
    res = _bfs("A", 2)
    paths = [p for p, _ in res]
    assert sorted(paths) == ["B", "C", "D"]
    assert len(paths) == len(set(paths))
    assert "A" not in paths
    assert ("C", "imports") in res


def _indexed(tmp_path, monkeypatch):
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "wiki.db").write_bytes(b"x")
    monkeypatch.setattr("ai_service.locator.graph.repowise_executable", lambda: "/bin/true")


def test_timeout_returns_empty_and_unavailable(tmp_path, monkeypatch):
    _indexed(tmp_path, monkeypatch)
    g = RepowiseGraph(tmp_path, timeout_s=0.05)

    async def hang(fn):
        await asyncio.sleep(5)

    monkeypatch.setattr(g, "_with_session", hang)
    assert g.available() is False
    assert g.neighbors("a.py") == []


def test_transient_failure_is_retried(tmp_path, monkeypatch):
    _indexed(tmp_path, monkeypatch)
    g = RepowiseGraph(tmp_path)
    calls = []

    async def flaky(fn):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("slow start")

    monkeypatch.setattr(g, "_with_session", flaky)
    assert g.available() is False
    assert g.available() is True
    assert g.available() is True
    assert len(calls) == 2  # success is cached


def test_definitive_failure_is_cached(tmp_path, monkeypatch):
    g = RepowiseGraph(tmp_path)  # no index
    assert g.available() is False
    _indexed(tmp_path, monkeypatch)
    assert g.available() is False  # cached negative


def test_available_inside_running_loop(tmp_path, monkeypatch):
    _indexed(tmp_path, monkeypatch)
    g = RepowiseGraph(tmp_path)

    async def ok(fn):
        return None

    monkeypatch.setattr(g, "_with_session", ok)

    async def main():
        return g.available()

    assert asyncio.run(main()) is True


def test_null_graph_neighbors_many():
    assert NullGraph().neighbors_many(["a.py", "b.py"]) == {"a.py": [], "b.py": []}


def test_neighbors_many_unavailable_spawns_nothing(tmp_path):
    g = RepowiseGraph(tmp_path)  # no index
    assert g.neighbors_many(["a.py"]) == {"a.py": []}


def _batched(tmp_path, monkeypatch, session, timeout_s=30.0):
    _indexed(tmp_path, monkeypatch)
    g = RepowiseGraph(tmp_path, timeout_s=timeout_s)
    g._available = True
    sessions = []

    async def with_session(fn):
        sessions.append(1)
        return await fn(session)

    monkeypatch.setattr(g, "_with_session", with_session)
    return g, sessions


def test_neighbors_many_uses_one_session(tmp_path, monkeypatch):
    g, sessions = _batched(tmp_path, monkeypatch, _FakeSession())

    res = g.neighbors_many(["A", "./C"], depth=1)

    assert len(sessions) == 1
    assert sorted(res["A"]) == [("B", "imports"), ("D", "imported_by")]
    assert sorted(res["./C"]) == [("B", "imported_by"), ("D", "imports")]


class _HangOnC(_FakeSession):
    async def call_tool(self, name, args):
        if args["targets"][0] == "C":
            await asyncio.sleep(5)
        return await super().call_tool(name, args)


def test_neighbors_many_overall_timeout_keeps_partial(tmp_path, monkeypatch):
    g, sessions = _batched(tmp_path, monkeypatch, _HangOnC(), timeout_s=0.2)

    res = g.neighbors_many(["A", "C", "B"], depth=1)

    assert len(sessions) == 1
    assert sorted(res["A"]) == [("B", "imports"), ("D", "imported_by")]
    assert res["C"] == [] and res["B"] == []


def test_child_env_is_allowlisted(tmp_path, monkeypatch):
    from ai_service.locator import graph

    _indexed(tmp_path, monkeypatch)
    monkeypatch.setenv("AZURE_CLIENT_SECRET", "fake-not-real")
    monkeypatch.setenv("LC_ALL", "C")
    monkeypatch.setenv("PATH", "/usr/bin")
    captured = []

    def fake_stdio_client(params, errlog=None):
        captured.append(params)
        raise OSError("stop")

    monkeypatch.setattr(graph, "stdio_client", fake_stdio_client)
    g = RepowiseGraph(tmp_path)
    with pytest.raises(OSError):
        g._run(g._with_session(g._ping))

    env = captured[0].env
    assert "AZURE_CLIENT_SECRET" not in env
    assert env["PATH"] == "/usr/bin" and env["LC_ALL"] == "C"
    assert env["REPOWISE_OFFLINE"] == "1" and env["REPOWISE_TELEMETRY_DISABLED"] == "1"
    assert set(env) <= {"PATH", "HOME", "LANG", "TMPDIR", "VIRTUAL_ENV",
                        "REPOWISE_OFFLINE", "REPOWISE_TELEMETRY_DISABLED"} | {
        k for k in env if k.startswith("LC_")
    }
