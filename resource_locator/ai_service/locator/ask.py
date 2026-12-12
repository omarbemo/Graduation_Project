"""Read-only Q&A over a repo: same tools as the locator, plus optional semantic search."""
from __future__ import annotations

from pathlib import Path

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from pydantic import BaseModel

from ai_service.locator.agent import (
    MAX_LLM_ERRORS,
    ToolError,
    _resolve,
    _list_dir,
    _parse,
    _run_tool,
    invoke_guarded,
)
from ai_service.locator.retriever import Retriever, filter_hits

MAX_ANSWER_CHARS = 4000
MAX_SOURCES = 20
SEARCH_HITS = 10
ASK_CORRECTION = (
    'Your reply was not a valid JSON object. Reply with exactly one JSON object: '
    '{"tool": ..., "args": {...}} or {"answer": "<text>", "sources": [{"path": ..., "start": ..., "end": ...}]}.'
)
READ_FIRST = (
    "You have not read any file yet. Use read_file on the files that show the answer, "
    "then answer only from what you read."
)
FALLBACK_ANSWER = "I could not find an answer within the step limit."

PROTOCOL = """You answer questions about a code repository. You are read-only.
Reply with exactly ONE JSON object per turn and nothing else:
  {"tool": "read_file", "args": {"path": "<repo-relative>", "start": 1, "end": 200}}
  {"tool": "grep", "args": {"term": "<fixed string>"}}
  {"tool": "list_dir", "args": {"path": "<repo-relative dir, '.' for root>"}}
%s  {"answer": "<text>", "sources": [{"path": "<repo-relative>", "start": 1, "end": 20}]}
read_file returns at most 200 lines. Answer only from files you read. Cite your sources.
If the files do not show the answer, say you don't know."""

SEARCH_LINE = '  {"tool": "search", "args": {"query": "<natural language>"}}\n'


class AskSource(BaseModel):
    path: str
    start: int | None = None
    end: int | None = None


class AskResult(BaseModel):
    answer: str
    sources: list[AskSource]
    steps: int


def _search(repo: Path, retriever: Retriever, args: object) -> str:
    query = args.get("query") if isinstance(args, dict) else None
    if not isinstance(query, str) or not query.strip():
        return "error: query must be a non-empty string"
    try:
        hits = filter_hits(repo, retriever.search(repo, query, SEARCH_HITS))[:SEARCH_HITS]
    except Exception:  # noqa: BLE001 - retriever failures are non-fatal
        return "error: search failed"
    lines = [
        f"{h.path}:{h.start}-{h.end}" if h.start is not None and h.end is not None else h.path
        for h in hits
    ]
    return "\n".join(lines) or "no matches"


def _sources(repo: Path, value: object, reads: list[str]) -> list[AskSource]:
    """Keep only well-formed sources for files read in this run."""
    out: list[AskSource] = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            _, path = _resolve(repo, item.get("path"))
        except ToolError:
            continue
        if path not in reads:
            continue
        pos = {
            k: item[k] if isinstance(item.get(k), int) and not isinstance(item.get(k), bool) else None
            for k in ("start", "end")
        }
        out.append(AskSource(path=path, **pos))
    return out[:MAX_SOURCES]


def ask(
    repo: Path,
    question: str,
    llm: BaseChatModel,
    retriever: Retriever | None = None,
    max_steps: int = 15,
) -> AskResult:
    repo = Path(repo)
    reads: list[str] = []
    messages: list[BaseMessage] = [
        SystemMessage(PROTOCOL % (SEARCH_LINE if retriever else "")),
        HumanMessage(f"Question: {question}\nTop-level files:\n{_list_dir(repo, {'path': '.'})}"),
    ]
    steps = errors = 0
    while steps < max_steps and errors < MAX_LLM_ERRORS:
        reply, errors = invoke_guarded(llm, messages, errors, ASK_CORRECTION)
        steps += 1
        if reply is None:
            continue
        text = str(reply.content)
        messages.append(AIMessage(text))
        parsed = _parse(text)
        if parsed is None:
            messages.append(HumanMessage(ASK_CORRECTION))
        elif "answer" in parsed and not reads:
            messages.append(HumanMessage(READ_FIRST))  # no answers from memory
        elif "answer" in parsed:
            answer = str(parsed["answer"]).strip()[:MAX_ANSWER_CHARS]
            return AskResult(answer=answer, sources=_sources(repo, parsed.get("sources"), reads), steps=steps)
        elif parsed.get("tool") == "search" and retriever is not None:
            messages.append(HumanMessage(_search(repo, retriever, parsed.get("args"))))
        else:
            messages.append(
                HumanMessage(_run_tool(repo, parsed.get("tool"), parsed.get("args"), reads))
            )
    return AskResult(
        answer=FALLBACK_ANSWER, sources=_sources(repo, [{"path": p} for p in reads], reads), steps=steps
    )
