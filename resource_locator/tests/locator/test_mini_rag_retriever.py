import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from ai_service.locator import mini_rag_retriever as mrr
from ai_service.locator.mini_rag_retriever import (
    MiniRagRetriever,
    list_index_files,
    make_read_lines,
)
from ai_service.locator.retriever import Hit


@dataclass
class FakeHit:
    path: str
    start: int
    end: int
    score: float


class FakeIndex:
    def __init__(self, gate: threading.Event | None = None, fail: bool = False):
        self.gate = gate
        self.fail = fail
        self.sync_calls: list[list[str]] = []
        self.search_calls: list[tuple] = []
        self.started = threading.Event()
        self.hits = [FakeHit("src/app.py", 1, 5, 0.9)]

    def sync(self, repo_root, files):
        self.sync_calls.append(list(files))
        self.started.set()
        if self.gate is not None:
            assert self.gate.wait(10)
        if self.fail:
            raise RuntimeError("secret detail")

    def search(self, repo_root, query, k=10, read_lines=None):
        self.search_calls.append((repo_root, query, k, read_lines))
        return self.hits


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return tmp_path


def test_secret_files_never_reach_sync(tmp_path):
    repo = _repo(tmp_path, {".env": "A=1", "key.pem": "x", "local.settings.json": "{}",
                            "src/app.py": "print(1)\n"})
    assert list_index_files(repo) == ["src/app.py"]
    idx = FakeIndex()
    r = MiniRagRetriever(idx, wait_seconds=5)
    r.search(repo, "q")
    assert idx.sync_calls == [["src/app.py"]]


def test_file_cap_by_count(tmp_path, monkeypatch, caplog):
    repo = _repo(tmp_path, {"a.py": "1\n", "b.py": "2\n", "c.py": "3\n"})
    monkeypatch.setattr(mrr, "MAX_INDEX_FILES", 2)
    with caplog.at_level(logging.WARNING):
        assert list_index_files(repo) == ["a.py", "b.py"]
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_file_cap_by_bytes(tmp_path, monkeypatch, caplog):
    repo = _repo(tmp_path, {"a.py": "x" * 10, "b.py": "x" * 10, "c.py": "x" * 10})
    monkeypatch.setattr(mrr, "MAX_INDEX_BYTES", 25)
    with caplog.at_level(logging.WARNING):
        assert list_index_files(repo) == ["a.py", "b.py"]
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_read_lines_rejects_escape_and_secrets(tmp_path):
    repo = _repo(tmp_path / "repo", {".env": "A=1\n", "f.py": "l1\nl2\nl3\nl4\n"})
    (tmp_path / "x").write_text("outside")
    rl = make_read_lines(repo)
    assert rl("../x", 1, 1) is None
    assert rl("/etc/passwd", 1, 1) is None
    assert rl(".env", 1, 1) is None
    assert rl("f.py", 2, 3) == "l2\nl3"


def test_read_lines_crlf(tmp_path):
    repo = tmp_path
    (repo / "f.py").write_bytes(b"l1\r\nl2\r\nl3\r\nl4\r\n")
    assert make_read_lines(repo)("f.py", 2, 3) == "l2\nl3"


def test_symlinked_file_not_listed(tmp_path):
    repo = _repo(tmp_path / "repo", {"src/app.py": "x\n"})
    (tmp_path / "outside.py").write_text("secret\n")
    (repo / "link.py").symlink_to(tmp_path / "outside.py")
    (repo / "inner_link.py").symlink_to(repo / "src" / "app.py")
    assert list_index_files(repo) == ["src/app.py"]


def test_read_lines_file_changed_shorter(tmp_path):
    repo = _repo(tmp_path, {"f.py": "l1\nl2\n"})
    rl = make_read_lines(repo)
    assert rl("f.py", 2, 40) == "l2"
    assert rl("missing.py", 1, 2) is None


def test_slow_first_sync_returns_empty_within_budget(tmp_path):
    repo = _repo(tmp_path, {"src/app.py": "x\n"})
    gate = threading.Event()
    idx = FakeIndex(gate=gate)
    r = MiniRagRetriever(idx, wait_seconds=0.05)
    t0 = time.monotonic()
    assert r.search(repo, "q") == []
    assert time.monotonic() - t0 < 1
    gate.set()
    hits = []
    deadline = time.monotonic() + 10
    while not hits and time.monotonic() < deadline:
        hits = r.search(repo, "q")
        if not hits:
            r._states[repo.resolve()].thread.join(1)
    assert hits == [Hit("src/app.py", 1, 5, 0.9)]
    assert len(idx.sync_calls) == 1


def test_resync_due_or_running_never_blocks_search(tmp_path):
    repo = _repo(tmp_path, {"src/app.py": "x\n"})
    now = [0.0]
    idx = FakeIndex()
    r = MiniRagRetriever(idx, wait_seconds=5, sync_interval=60, clock=lambda: now[0])
    assert r.search(repo, "q")
    gate = threading.Event()
    idx.gate = gate
    idx.started.clear()
    now[0] = 100  # a re-sync is due
    t0 = time.monotonic()
    assert r.search(repo, "q") == [Hit("src/app.py", 1, 5, 0.9)]
    assert time.monotonic() - t0 < 1  # budget is 5 s
    assert idx.started.wait(10)  # the due re-sync started after the search
    # while the slow re-sync runs, a search does not wait for it
    t0 = time.monotonic()
    r.search(repo, "q")
    assert time.monotonic() - t0 < 1
    gate.set()
    r._states[repo.resolve()].thread.join(10)
    assert r.search(repo, "q")
    assert len(idx.sync_calls) == 2


def test_concurrent_searches_single_sync(tmp_path):
    repo = _repo(tmp_path, {"src/app.py": "x\n"})
    gate = threading.Event()
    idx = FakeIndex(gate=gate)
    r = MiniRagRetriever(idx, wait_seconds=0.2)
    results = []
    ts = [threading.Thread(target=lambda: results.append(r.search(repo, "q"))) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    gate.set()
    r._states[repo.resolve()].thread.join(10)
    assert len(idx.sync_calls) == 1
    assert results == [[], []]


def test_throttle(tmp_path):
    repo = _repo(tmp_path, {"src/app.py": "x\n"})
    now = [0.0]
    idx = FakeIndex()
    r = MiniRagRetriever(idx, wait_seconds=5, sync_interval=60, clock=lambda: now[0])
    r.search(repo, "q")
    now[0] = 10
    r.search(repo, "q")
    assert len(idx.sync_calls) == 1
    now[0] = 71
    r.search(repo, "q")
    r._states[repo.resolve()].thread.join(10)  # re-sync runs in the background
    assert len(idx.sync_calls) == 2


def test_sync_failure_non_fatal(tmp_path, caplog):
    repo = _repo(tmp_path, {"src/app.py": "x\n"})
    now = [0.0]
    idx = FakeIndex(fail=True)
    r = MiniRagRetriever(idx, wait_seconds=5, sync_interval=60, clock=lambda: now[0])
    with caplog.at_level(logging.DEBUG):
        assert r.search(repo, "q") == []
        assert r.search(repo, "q") == []
    assert len(idx.sync_calls) == 1  # throttled after failure
    text = caplog.text
    assert "RuntimeError" in text and "secret detail" not in text
    now[0] = 100
    r.search(repo, "q")
    assert len(idx.sync_calls) == 2


def test_results_converted_to_hits(tmp_path):
    repo = _repo(tmp_path, {"src/app.py": "x\n"})
    idx = FakeIndex()
    idx.hits = [FakeHit("src/app.py", 3, 9, 0.5), FakeHit("b.py", 1, 2, 0.1)]
    r = MiniRagRetriever(idx, wait_seconds=5)
    assert r.search(repo, "find it", k=7) == [Hit("src/app.py", 3, 9, 0.5), Hit("b.py", 1, 2, 0.1)]
    _, query, k, read_lines = idx.search_calls[0]
    assert (query, k) == ("find it", 7)
    assert callable(read_lines)


# ---- wiring: env factory + index lock ----------------------------------------


def _fake_repo_index_cls(raises: Exception | None = None):
    class FakeRepoIndex:
        calls: list[tuple] = []

        @classmethod
        def default(cls, index_dir, embedder="onnx", rerank=True):
            cls.calls.append((index_dir, embedder, rerank))
            if raises is not None:
                raise raises
            return FakeIndex()

    return FakeRepoIndex


def test_build_retriever_disabled_by_default(monkeypatch):
    monkeypatch.delenv("LOCATOR_RAG", raising=False)
    assert mrr.build_retriever_from_env() is None


def test_build_retriever_import_error_returns_none(monkeypatch, caplog):
    monkeypatch.setenv("LOCATOR_RAG", "1")

    def boom():
        raise ImportError("no mini_rag")

    monkeypatch.setattr(mrr, "_load_repo_index_cls", boom)
    with caplog.at_level(logging.WARNING):
        assert mrr.build_retriever_from_env() is None
    assert "ImportError" in caplog.text


def test_build_retriever_model_load_failure_returns_none(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("LOCATOR_RAG", "1")
    monkeypatch.setenv("LOCATOR_RAG_INDEX_DIR", str(tmp_path))
    monkeypatch.setattr(
        mrr, "_load_repo_index_cls", lambda: _fake_repo_index_cls(OSError("secret-detail"))
    )
    with caplog.at_level(logging.WARNING):
        assert mrr.build_retriever_from_env() is None
    assert "OSError" in caplog.text
    assert "secret-detail" not in caplog.text
    # the lock must be released so a later attempt can take it
    handle = mrr.acquire_index_lock(tmp_path)
    assert handle is not None
    handle.close()


def test_build_retriever_success_reads_env_and_keeps_lock(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCATOR_RAG", "1")
    monkeypatch.setenv("LOCATOR_RAG_INDEX_DIR", str(tmp_path))
    monkeypatch.setenv("LOCATOR_RAG_EMBEDDER", "cohere")
    monkeypatch.setenv("LOCATOR_RAG_RERANK", "0")
    monkeypatch.setenv("LOCATOR_RAG_WAIT_SECONDS", "7")
    cls = _fake_repo_index_cls()
    monkeypatch.setattr(mrr, "_load_repo_index_cls", lambda: cls)
    r = mrr.build_retriever_from_env()
    assert isinstance(r, MiniRagRetriever)
    assert cls.calls == [(tmp_path, "cohere", False)]
    assert r._wait == 7.0
    assert r._lock_handle is not None and not r._lock_handle.closed
    r._lock_handle.close()


def test_build_retriever_lock_held_returns_none(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("LOCATOR_RAG", "1")
    monkeypatch.setenv("LOCATOR_RAG_INDEX_DIR", str(tmp_path))
    monkeypatch.setattr(mrr, "_load_repo_index_cls", lambda: _fake_repo_index_cls())
    held = mrr.acquire_index_lock(tmp_path)
    assert held is not None
    try:
        with caplog.at_level(logging.WARNING):
            assert mrr.build_retriever_from_env() is None
        assert "lock" in caplog.text
    finally:
        held.close()


def test_index_lock_exclusive(tmp_path):
    import subprocess
    import sys

    handle = mrr.acquire_index_lock(tmp_path / "idx")
    assert handle is not None
    code = (
        "import sys; from pathlib import Path; "
        "from ai_service.locator.mini_rag_retriever import acquire_index_lock; "
        "sys.exit(0 if acquire_index_lock(Path(sys.argv[1])) is None else 1)"
    )
    proc = subprocess.run([sys.executable, "-c", code, str(tmp_path / "idx")])
    assert proc.returncode == 0
    handle.close()


def test_create_app_without_rag_has_no_retriever():
    from ai_service.main import create_app

    assert create_app().state.retriever is None


# ---- create_app uses one per-process env retriever ----------------------------


def test_create_app_uses_env_retriever_once(monkeypatch, tmp_path):
    from ai_service.main import create_app

    monkeypatch.setenv("LOCATOR_RAG", "1")
    monkeypatch.setenv("LOCATOR_RAG_INDEX_DIR", str(tmp_path))
    cls = _fake_repo_index_cls()
    monkeypatch.setattr(mrr, "_load_repo_index_cls", lambda: cls)
    llm = object()
    a1 = create_app(llm=llm)
    a2 = create_app(llm=llm)
    assert isinstance(a1.state.retriever, MiniRagRetriever)
    assert a1.state.llm is llm
    assert a2.state.retriever is a1.state.retriever
    assert len(cls.calls) == 1  # built once, no "lock held" on the second app
    assert create_app(llm=llm, retriever=None).state.retriever is None


def test_build_retriever_failure_is_cached(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCATOR_RAG", "1")
    monkeypatch.setenv("LOCATOR_RAG_INDEX_DIR", str(tmp_path))
    calls = []

    def boom():
        calls.append(1)
        raise ImportError("no mini_rag")

    monkeypatch.setattr(mrr, "_load_repo_index_cls", boom)
    assert mrr.build_retriever_from_env() is None
    assert mrr.build_retriever_from_env() is None
    assert len(calls) == 1


def test_index_lock_dir_is_private(tmp_path):
    handle = mrr.acquire_index_lock(tmp_path / "new" / "idx")
    assert handle is not None
    handle.close()
    assert ((tmp_path / "new" / "idx").stat().st_mode & 0o777) == 0o700
