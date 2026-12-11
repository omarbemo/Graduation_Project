"""Real-model check of the Mini-RAG retriever. Needs `uv pip install -e ../Mini-RAG` and network
for the first model download. Run: uv run --no-sync pytest -q -m integration tests/locator/test_mini_rag_integration.py"""
import shutil
from pathlib import Path

import pytest

from ai_service.locator.mini_rag_retriever import MiniRagRetriever

FIXTURE = Path(__file__).parent / "fixtures" / "semantic_app"


@pytest.mark.integration
def test_semantic_app_retrieves_orders_processor(tmp_path):
    pytest.importorskip("mini_rag")
    from mini_rag.repo_index import RepoIndex

    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE, repo)
    index = RepoIndex.default(tmp_path / "index", rerank=False)
    retriever = MiniRagRetriever(index, wait_seconds=600)
    hits = retriever.search(repo, "ord-proc-fn-prod Microsoft.Web/sites function_app", k=5)
    paths = [h.path for h in hits[:5]]
    print("\nranked:", [(h.path, h.start, h.end, round(h.score, 4)) for h in hits])
    assert "orders_processor.py" in paths, f"top-5: {paths}"
