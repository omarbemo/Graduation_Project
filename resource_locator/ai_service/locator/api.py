import logging
import os
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from langchain_core.language_models import BaseChatModel
from pydantic import BaseModel, Field, ValidationError

from ai_service.locator.agent import locate
from ai_service.locator.ask import AskResult, ask
from ai_service.locator.graph import NullGraph, RepowiseGraph
from ai_service.locator.models import LocatorResult, ResourceContext
from ai_service.locator.review import CritiqueDisabledError, review_diff

log = logging.getLogger(__name__)
router = APIRouter()


class LocateRequest(BaseModel):
    resource: dict
    repo_path: str
    change_intent: str
    allow_inferred: bool = True


class AskRequest(BaseModel):
    repo_path: str
    question: str = Field(min_length=1, max_length=2000)


class ReviewRequest(BaseModel):
    repo_path: str
    intent: str


class ReviewResponse(BaseModel):
    passed: bool
    findings: list[dict]
    raw: dict


def get_llm(request: Request) -> BaseChatModel:
    """The chat model the host service injected.

    The locator never builds an LLM from environment variables: the host passes
    it to ``create_app(llm=...)`` (or sets ``app.state.llm``). Without it,
    /locate answers 503 "LLM not configured".
    """
    llm = getattr(request.app.state, "llm", None)
    if llm is None:
        raise HTTPException(status_code=503, detail="LLM not configured")
    return llm


def _resolve_repo(repo_path: str) -> Path:
    root_env = os.environ.get("LOCATOR_REPO_ROOT")
    if not root_env:
        raise HTTPException(status_code=400, detail="LOCATOR_REPO_ROOT is not configured")
    root = Path(root_env).resolve()
    repo = Path(repo_path).resolve()
    if not repo.is_relative_to(root):
        raise HTTPException(status_code=400, detail="repo_path is outside the allowed root")
    if not repo.is_dir():
        raise HTTPException(status_code=400, detail="repo_path is not a directory")
    return repo


@router.post("/locate", response_model=LocatorResult)
def locate_endpoint(
    body: LocateRequest, request: Request, llm: BaseChatModel = Depends(get_llm)
) -> LocatorResult:
    repo = _resolve_repo(body.repo_path)
    try:
        resource = ResourceContext.from_backend(body.resource)
    except KeyError as exc:
        raise HTTPException(status_code=422, detail=f"resource missing field: {exc.args[0]}") from None
    except ValidationError as exc:
        fields = ", ".join(".".join(str(p) for p in e["loc"]) for e in exc.errors())
        raise HTTPException(status_code=422, detail=f"invalid resource field(s): {fields}") from None
    graph = RepowiseGraph(repo)
    if not graph.available():
        graph = NullGraph()
    try:
        return locate(
            resource,
            repo,
            graph,
            llm,
            body.change_intent,
            allow_inferred=body.allow_inferred,
            retriever=getattr(request.app.state, "retriever", None),
        )
    except RuntimeError:
        log.exception("locate failed for resource %s", resource.id)
        raise HTTPException(
            status_code=503, detail="locator failed: ripgrep unavailable or search error"
        ) from None


@router.post("/ask", response_model=AskResult)
def ask_endpoint(body: AskRequest, request: Request, llm: BaseChatModel = Depends(get_llm)) -> AskResult:
    repo = _resolve_repo(body.repo_path)
    return ask(repo, body.question, llm, retriever=getattr(request.app.state, "retriever", None))


@router.post("/review", response_model=ReviewResponse)
def review_endpoint(body: ReviewRequest) -> ReviewResponse:
    repo = _resolve_repo(body.repo_path)
    try:
        result = review_diff(repo, body.intent)
    except CritiqueDisabledError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except RuntimeError:
        log.exception("review failed")
        raise HTTPException(status_code=502, detail="review failed") from None
    return ReviewResponse(passed=result.passed, findings=result.findings, raw=result.raw)
