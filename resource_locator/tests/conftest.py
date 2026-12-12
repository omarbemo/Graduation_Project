"""Keep the test suite off the real Mini-RAG retriever.

LOCATOR_RAG is removed at import time, before any test module imports
ai_service.main (whose module-level `app = create_app()` would otherwise build the
real retriever and load models). Tests that need it set it with monkeypatch.
"""
import os

import pytest

os.environ.pop("LOCATOR_RAG", None)
os.environ.pop("LOCATOR_MAX_PROMPT_TOKENS", None)  # a shell budget must not trim test prompts

from ai_service.locator import mini_rag_retriever as _mrr  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_rag_singleton():
    _mrr._reset_retriever_cache()
    yield
    _mrr._reset_retriever_cache()
