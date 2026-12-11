"""Build or remove the Mini-RAG index for one repo (needs `uv pip install -e ../Mini-RAG`).

  uv run --no-sync python scripts/index_repo.py --repo <path> [--embedder onnx|cohere]
  uv run --no-sync python scripts/index_repo.py --repo <path> --delete

Exits 2 if a running server holds the index lock. Syncing never uses the reranker,
so it is never loaded here.
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # scripts/ is not a package

from demo import ROOT, load_dotenv  # noqa: E402

from ai_service.locator.mini_rag_retriever import (  # noqa: E402
    DEFAULT_INDEX_DIR,
    _load_repo_index_cls,
    acquire_index_lock,
    list_index_files,
)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--delete", action="store_true", help="remove this repo from the index")
    ap.add_argument("--embedder", choices=["onnx", "cohere"], default=None)
    a = ap.parse_args()
    load_dotenv(ROOT / ".env")

    index_dir = Path(os.environ.get("LOCATOR_RAG_INDEX_DIR") or DEFAULT_INDEX_DIR).expanduser()
    embedder = a.embedder or os.environ.get("LOCATOR_RAG_EMBEDDER", "onnx")
    repo = Path(a.repo).resolve()

    try:
        lock = acquire_index_lock(index_dir)
    except ImportError:  # no fcntl (Windows)
        print("index locking needs macOS/Linux")
        return 1
    except OSError as exc:
        print(f"cannot use index dir {index_dir} ({type(exc).__name__}); check LOCATOR_RAG_INDEX_DIR is writable")
        return 1
    if lock is None:
        print("index is in use by a running server; it will index automatically")
        return 2
    try:
        try:
            repo_index_cls = _load_repo_index_cls()
        except ImportError:
            print("Mini-RAG is not installed; run: uv pip install -e ../Mini-RAG")
            return 1
        try:
            index = repo_index_cls.default(index_dir, embedder=embedder, rerank=False)
        except Exception as exc:  # noqa: BLE001 - e.g. offline model download
            print(f"could not load the index/models ({type(exc).__name__}); check network and disk for the first model download")
            return 1
        if a.delete:
            index.delete(repo)
            print(f"deleted {repo} from the index")
            return 0
        stats = index.sync(repo, list_index_files(repo))
        print(
            f"files indexed: {stats.indexed_files}\n"
            f"files removed: {stats.removed_files}\n"
            f"files unchanged: {stats.unchanged_files}\n"
            f"chunks: {stats.chunks}\n"
            f"seconds: {stats.seconds:.1f}"
        )
        return 0
    finally:
        lock.close()


if __name__ == "__main__":
    sys.exit(main())
