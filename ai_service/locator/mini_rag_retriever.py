"""Adapter from the locator's Retriever protocol to Mini-RAG's RepoIndex (duck-typed)."""
from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from ai_service.locator.retriever import Hit
from ai_service.locator.safety import is_readable
from ai_service.locator.search import RG_PATH_ARGS, _clean, _rg, _run

log = logging.getLogger(__name__)

MAX_INDEX_FILES = 5000
MAX_INDEX_BYTES = 50_000_000
SYNC_INTERVAL_SECONDS = 60.0
DEFAULT_WAIT_SECONDS = 20.0


def list_index_files(repo: Path) -> list[str]:
    """Safety-filtered, sorted, size-capped repo-relative file list for indexing."""
    out = _run(_rg(), repo, ["--files", "."], base=RG_PATH_ARGS)
    paths = sorted({_clean(line) for line in out.splitlines() if line})
    readable = [p for p in paths if is_readable(repo / p)]
    kept: list[str] = []
    total = 0
    for p in readable:
        if len(kept) >= MAX_INDEX_FILES:
            break
        try:
            size = (repo / p).stat().st_size
        except OSError:
            continue
        if total + size > MAX_INDEX_BYTES:
            break
        kept.append(p)
        total += size
    if len(kept) < len(readable):
        log.warning(
            "index file list capped: kept %d of %d files (%d bytes)",
            len(kept), len(readable), total,
        )
    return kept


def make_read_lines(repo: Path) -> Callable[[str, int, int], str | None]:
    def read_lines(path: str, start: int, end: int) -> str | None:
        from ai_service.locator.agent import ToolError, _resolve  # agent imports retriever

        try:
            target, _ = _resolve(repo, path)
            if not is_readable(target):
                return None
            text = target.read_text(encoding="utf-8", errors="replace")
        except (ToolError, OSError):
            return None
        lines = text.splitlines()
        return "\n".join(lines[max(start, 1) - 1 : max(end, 0)])

    return read_lines


@dataclass
class _RepoState:
    lock: threading.Lock = field(default_factory=threading.Lock)
    last_sync: float | None = None
    has_synced: bool = False
    thread: threading.Thread | None = None


class MiniRagRetriever:
    def __init__(
        self,
        index: Any,
        wait_seconds: float = DEFAULT_WAIT_SECONDS,
        sync_interval: float = SYNC_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._index = index
        self._wait = wait_seconds
        self._interval = sync_interval
        self._clock = clock
        self._states_lock = threading.Lock()
        self._states: dict[Path, _RepoState] = {}
        self._lock_handle: IO | None = None

    def _run_sync(self, repo: Path, st: _RepoState) -> None:
        # The caller acquired st.lock for us; always release it and record the time.
        ok = False
        try:
            self._index.sync(repo, list_index_files(repo))
            ok = True
        except Exception as exc:  # noqa: BLE001 - non-fatal by design
            log.warning("mini-rag sync failed: %s", type(exc).__name__)
        finally:
            if ok:
                st.has_synced = True
            st.last_sync = self._clock()
            st.lock.release()

    def _maybe_start_sync(self, repo: Path) -> _RepoState:
        with self._states_lock:
            st = self._states.setdefault(repo, _RepoState())
            running = st.thread is not None and st.thread.is_alive()
            due = st.last_sync is None or self._clock() - st.last_sync >= self._interval
            # Non-blocking: if a search holds the lock, skip; next call retries.
            if not running and due and st.lock.acquire(blocking=False):
                thread = threading.Thread(
                    target=self._run_sync, args=(repo, st), daemon=True, name="mini-rag-sync"
                )
                try:
                    thread.start()
                except BaseException:
                    st.lock.release()
                    raise
                st.thread = thread
            return st

    def search(self, repo: Path, query: str, k: int = 10) -> list[Hit]:
        repo = repo.resolve()
        deadline = time.monotonic() + self._wait
        with self._states_lock:
            st = self._states.setdefault(repo, _RepoState())
        if not st.has_synced:
            # First sync: wait for it up to the budget, else run without hints.
            st = self._maybe_start_sync(repo)
            thread = st.thread
            if thread is not None:
                thread.join(max(deadline - time.monotonic(), 0))
            if not st.has_synced:
                log.info("index not ready for %s", repo)
                return []
            return self._search_locked(repo, st, query, k, deadline)
        # Already indexed: search the existing index first, then start a due re-sync
        # in the background. Sync and search share st.lock (RepoIndex is not
        # thread-safe), so a search never waits behind a whole re-sync.
        try:
            return self._search_locked(repo, st, query, k, deadline)
        finally:
            self._maybe_start_sync(repo)

    def _search_locked(
        self, repo: Path, st: _RepoState, query: str, k: int, deadline: float
    ) -> list[Hit]:
        # Wait only for other searches (short); give up at once if a sync holds the lock.
        while not st.lock.acquire(timeout=min(0.05, max(deadline - time.monotonic(), 0))):
            syncing = st.thread is not None and st.thread.is_alive()
            if syncing or time.monotonic() >= deadline:
                log.info("index busy for %s", repo)
                return []
        try:
            found = self._index.search(repo, query, k, make_read_lines(repo))
            return [Hit(h.path, h.start, h.end, h.score) for h in found]
        except Exception as exc:  # noqa: BLE001
            log.warning("mini-rag search failed: %s", type(exc).__name__)
            return []
        finally:
            st.lock.release()


DEFAULT_INDEX_DIR = "~/.cache/ai_service_locator/rag"


def acquire_index_lock(index_dir: Path) -> IO | None:
    """Take the exclusive index lock; the caller keeps the handle open. None if held."""
    import fcntl  # POSIX only; imported here so the module loads on Windows

    index_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle = open(index_dir / "locator.lock", "a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def _load_repo_index_cls() -> Any:
    from mini_rag.repo_index import RepoIndex  # optional dependency, imported lazily

    return RepoIndex


_env_lock = threading.Lock()
_env_cache: list[MiniRagRetriever | None] = []  # empty = not built yet in this process


def build_retriever_from_env() -> MiniRagRetriever | None:
    """The per-process Mini-RAG retriever when LOCATOR_RAG=1, else None.

    Built once and cached, failures included: the index lock is per process, so a
    second build in the same process would fail with "lock held". Unset LOCATOR_RAG
    returns None without caching or loading anything.
    """
    if os.environ.get("LOCATOR_RAG") != "1":
        return None
    with _env_lock:
        if not _env_cache:
            _env_cache.append(_build_retriever_from_env())
        return _env_cache[0]


def _reset_retriever_cache() -> None:
    """Forget the cached retriever and release its index lock (tests)."""
    with _env_lock:
        for r in _env_cache:
            if r is not None and r._lock_handle is not None:
                r._lock_handle.close()
        _env_cache.clear()


def _build_retriever_from_env() -> MiniRagRetriever | None:
    """Build the Mini-RAG retriever; any failure logs and returns None."""
    if os.environ.get("LOCATOR_RAG") != "1":
        return None
    index_dir = Path(os.environ.get("LOCATOR_RAG_INDEX_DIR") or DEFAULT_INDEX_DIR).expanduser()
    embedder = os.environ.get("LOCATOR_RAG_EMBEDDER", "onnx")
    rerank = os.environ.get("LOCATOR_RAG_RERANK", "1") != "0"
    try:
        wait = float(os.environ.get("LOCATOR_RAG_WAIT_SECONDS", DEFAULT_WAIT_SECONDS))
    except ValueError:
        wait = DEFAULT_WAIT_SECONDS
    try:
        repo_index_cls = _load_repo_index_cls()
    except ImportError as exc:
        log.warning("mini-rag unavailable: %s", type(exc).__name__)
        return None
    handle = None
    try:
        handle = acquire_index_lock(index_dir)
        if handle is None:
            log.warning("mini-rag index lock is held by another process; retriever disabled")
            return None
        retriever = MiniRagRetriever(
            repo_index_cls.default(index_dir, embedder=embedder, rerank=rerank), wait_seconds=wait
        )
    except Exception as exc:  # noqa: BLE001 - e.g. offline model download
        log.warning("mini-rag setup failed: %s", type(exc).__name__)
        if handle is not None:
            handle.close()
        return None
    retriever._lock_handle = handle  # keep the lock for the life of the retriever
    return retriever
