"""ai_service FastAPI app.

The host service owns the chat model: pass it to ``create_app(llm=...)`` or set
``app.state.llm`` before serving. No LLM is built from environment variables;
without one, POST /locate returns 503 "LLM not configured".
"""
from fastapi import FastAPI
from langchain_core.language_models import BaseChatModel

from ai_service.locator.api import router as locator_router
from ai_service.locator.mini_rag_retriever import build_retriever_from_env
from ai_service.locator.retriever import Retriever


_ENV = object()  # sentinel: "use the retriever from the environment"


def create_app(
    llm: BaseChatModel | None = None, retriever: Retriever | None | object = _ENV
) -> FastAPI:
    """Without `retriever`, use the per-process env retriever (LOCATOR_RAG=1).

    Pass `retriever=None` for no retriever.
    """
    if retriever is _ENV:
        retriever = build_retriever_from_env()
    app = FastAPI(title="ai_service")
    app.state.llm = llm
    app.state.retriever = retriever
    app.include_router(locator_router)
    return app


app = create_app()
