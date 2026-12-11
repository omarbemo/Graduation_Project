from fastapi import FastAPI
from langchain_core.language_models import BaseChatModel

from ai_service.locator.api import router as locator_router


def create_app(llm: BaseChatModel | None = None) -> FastAPI:
    app = FastAPI(title="ai_service")
    app.state.llm = llm
    app.include_router(locator_router)
    return app


app = create_app()
