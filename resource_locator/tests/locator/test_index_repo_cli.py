import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "index_repo.py"


@pytest.fixture
def cli(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("index_repo_cli", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run(cli, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("LOCATOR_RAG_INDEX_DIR", str(tmp_path / "idx"))
    monkeypatch.setattr(sys, "argv", ["index_repo.py", "--repo", str(tmp_path)])
    code = cli.main()
    return code, capsys.readouterr().out


def test_import_error_gives_install_hint(cli, monkeypatch, tmp_path, capsys):
    def boom():
        raise ImportError("no mini_rag")

    monkeypatch.setattr(cli, "_load_repo_index_cls", boom)
    code, out = _run(cli, monkeypatch, tmp_path, capsys)
    assert code == 1
    assert "uv pip install -e ../Mini-RAG" in out


def test_unwritable_index_dir_exits_1(cli, monkeypatch, tmp_path, capsys):
    def boom(_):
        raise PermissionError("denied")

    monkeypatch.setattr(cli, "acquire_index_lock", boom)
    code, out = _run(cli, monkeypatch, tmp_path, capsys)
    assert code == 1
    assert "PermissionError" in out and "writable" in out


def test_model_load_failure_exits_1(cli, monkeypatch, tmp_path, capsys):
    class Cls:
        @staticmethod
        def default(*a, **k):
            raise OSError("offline")

    monkeypatch.setattr(cli, "_load_repo_index_cls", lambda: Cls)
    code, out = _run(cli, monkeypatch, tmp_path, capsys)
    assert code == 1
    assert "OSError" in out


def test_lock_held_exits_2(cli, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "acquire_index_lock", lambda _: None)
    code, out = _run(cli, monkeypatch, tmp_path, capsys)
    assert code == 2
    assert "in use by a running server" in out


class _RecordingCls:
    calls: list = []

    @classmethod
    def default(cls, index_dir, embedder="onnx", rerank=True):
        cls.calls.append(rerank)
        return cls()

    def sync(self, repo, files):
        from types import SimpleNamespace

        return SimpleNamespace(indexed_files=0, removed_files=0, unchanged_files=0,
                               chunks=0, seconds=0.0)

    def delete(self, repo):
        pass


@pytest.mark.parametrize("extra", [[], ["--delete"]])
def test_index_built_without_reranker(cli, monkeypatch, tmp_path, capsys, extra):
    _RecordingCls.calls = []
    monkeypatch.setattr(cli, "_load_repo_index_cls", lambda: _RecordingCls)
    monkeypatch.setattr(cli, "list_index_files", lambda repo: [])
    monkeypatch.setenv("LOCATOR_RAG_INDEX_DIR", str(tmp_path / "idx"))
    monkeypatch.setattr(sys, "argv", ["index_repo.py", "--repo", str(tmp_path), *extra])
    assert cli.main() == 0
    assert _RecordingCls.calls == [False]


def test_no_rerank_flag_removed(cli, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["index_repo.py", "--repo", str(tmp_path), "--no-rerank"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2


def test_no_fcntl_exits_1(cli, monkeypatch, tmp_path, capsys):
    def boom(_):
        raise ModuleNotFoundError("No module named 'fcntl'")

    monkeypatch.setattr(cli, "acquire_index_lock", boom)
    code, out = _run(cli, monkeypatch, tmp_path, capsys)
    assert code == 1
    assert "index locking needs macOS/Linux" in out
