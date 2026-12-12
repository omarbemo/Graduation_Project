"""Bounded, read-only LangGraph locator: anchors -> expand -> agent -> finalize."""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path, PurePosixPath
from typing import Any, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langgraph.graph import END, StateGraph

from ai_service.locator.anchors import IAC_GLOBS, Anchors, derive_anchors
from ai_service.locator.graph import RepoGraph
from ai_service.locator.models import Evidence, FileCandidate, LocatorResult, ResourceContext
from ai_service.locator.retriever import Hit, Retriever, filter_hits
from ai_service.locator.safety import is_readable
from ai_service.locator.search import (
    EXCLUDED_DIRS,
    _clean,
    _files_matching,
    _rg,
    _run,
    anchor_search,
)
from ai_service.locator.templates import VALUE_GLOBS, find_name_templates

log = logging.getLogger(__name__)

MAX_READ_LINES = 200
MAX_GREP_MATCHES = 50
LINE_CHARS = 200
EXPAND_TOP = 10
GRAPH_SCORE = 0.3
# Graph relations are stated from the source file's side ("function_app.py imports X").
# Evidence sits on the neighbour, so it is worded from the neighbour's side.
EDGE_WORDING = {"imports": "imported by", "imported_by": "imports"}
PROXIMITY_BONUS = 1.0
AGENT_SCORE = 1.0
# Inferred search: the model lists kept files most relevant first. A small step per
# position keeps that order after sorting (otherwise equal scores sort by path).
ORDER_STEP = 0.01
PROMPT_CANDIDATES = 40
MAX_RESULT_FILES = 50
MAX_REASON_CHARS = 200
MAX_LLM_ERRORS = 3
SEARCH_MAX_STEPS = 15

PROTOCOL = """You locate the source files that implement an Azure resource. You are read-only.
Reply with exactly ONE JSON object per turn and nothing else:
  {"tool": "read_file", "args": {"path": "<repo-relative>", "start": 1, "end": 200}}
  {"tool": "grep", "args": {"term": "<fixed string>"}}
  {"tool": "list_dir", "args": {"path": "<repo-relative dir, '.' for root>"}}
  {"final": [{"path": "<repo-relative>", "reason": "<one line>"}]}
read_file returns at most 200 lines. Only keep files you saw in the candidates or read."""

SEARCH_PROTOCOL = PROTOCOL.split("read_file returns")[0] + """read_file returns at most 200 lines.
The resource's literal name was NOT found in the repository. Find the files that define or
deploy this resource anyway (the name is probably built from a template, variables or
parameters). Start from the listed files; use grep and list_dir to look further.
Every file you keep needs a "reason" that quotes how the name is built or referenced
(for example a name template plus the variable value). You may keep only files you have
read with read_file. List the kept files most relevant first.
If you cannot justify any file, reply {"final": []}."""

CORRECTION = (
    'Your reply was not a valid JSON object. Reply with exactly one JSON object: '
    '{"tool": ..., "args": {...}} or {"final": [{"path": ..., "reason": ...}]}.'
)


class State(TypedDict, total=False):
    anchors: Anchors
    candidates: list[FileCandidate]
    graph_used: bool
    reason: str
    kept: list[dict] | None
    reads: list[str]
    semantic_hits: list[Hit]


# ---------------------------------------------------------------- tools


class ToolError(Exception):
    pass


def _resolve(repo: Path, raw: Any) -> tuple[Path, str]:
    """Resolve a model-supplied path inside repo; raise ToolError on escape."""
    if not isinstance(raw, str):
        raise ToolError("path must be a string")
    rel = raw.strip().replace("\\", "/") or "."
    if PurePosixPath(rel).is_absolute() or ".." in PurePosixPath(rel).parts:
        raise ToolError(f"path '{raw}' is outside the repository")
    root = repo.resolve()
    current = root
    for part in PurePosixPath(rel).parts:
        if part == ".":
            continue
        current = current / part
        if current.is_symlink():
            raise ToolError(f"path '{raw}' goes through a symlink")
    try:
        posix = current.resolve().relative_to(root).as_posix()
    except ValueError:
        raise ToolError(f"path '{raw}' is outside the repository") from None
    return current, posix


def _read_file(repo: Path, args: dict, reads: list[str]) -> str:
    target, rel = _resolve(repo, args.get("path"))
    if not is_readable(target):
        raise ToolError(f"'{rel}' cannot be read (secret, binary, symlink, too large or missing)")
    try:
        start = max(int(args.get("start", 1)), 1)
        end = int(args.get("end", start + MAX_READ_LINES - 1))
    except (TypeError, ValueError):
        raise ToolError("start/end must be integers") from None
    end = min(max(end, start), start + MAX_READ_LINES - 1)
    try:
        lines = target.read_text(errors="replace").splitlines()[start - 1 : end]
    except OSError:
        raise ToolError(f"'{rel}' could not be read") from None
    if rel not in reads:
        reads.append(rel)
    body = "\n".join(f"{start + i}: {line}" for i, line in enumerate(lines))
    return f"{rel} lines {start}-{start + len(lines) - 1}:\n{body}"


def _grep(repo: Path, args: dict) -> str:
    term = args.get("term")
    if not isinstance(term, str) or not term:
        raise ToolError("term must be a non-empty string")
    try:
        out = _run(_rg(), repo, ["--json", "-F", "--", term, "."])
    except RuntimeError:
        raise ToolError("search failed") from None
    matches: list[str] = []
    for raw in out.splitlines():
        event = json.loads(raw)
        if event.get("type") != "match":
            continue
        data = event["data"]
        path, text = data["path"].get("text"), data["lines"].get("text")
        if path is None or text is None or not is_readable(repo / _clean(path)):
            continue
        matches.append(f"{_clean(path)}:{data['line_number']}: {text.strip()[:LINE_CHARS]}")
        if len(matches) >= MAX_GREP_MATCHES:
            break
    return "\n".join(matches) or "no matches"


def _list_dir(repo: Path, args: dict) -> str:
    target, rel = _resolve(repo, args.get("path", "."))
    if not target.is_dir():
        raise ToolError(f"'{rel}' is not a directory")
    entries: list[str] = []
    for child in sorted(target.iterdir()):
        if child.is_symlink() or child.name in EXCLUDED_DIRS:
            continue
        if child.is_dir():
            entries.append(child.name + "/")
        elif is_readable(child):
            entries.append(child.name)
    return "\n".join(entries) or "(empty)"


def _run_tool(repo: Path, name: Any, args: Any, reads: list[str]) -> str:
    if not isinstance(args, dict):
        args = {}
    try:
        if name == "read_file":
            return _read_file(repo, args, reads)
        if name == "grep":
            return _grep(repo, args)
        if name == "list_dir":
            return _list_dir(repo, args)
        raise ToolError(f"unknown tool '{name}'")
    except ToolError as exc:
        return f"error: {exc}"


# ---------------------------------------------------------------- parsing


def _parse(text: str) -> dict | None:
    """Extract the first JSON object from a reply (tolerates ``` fences / prose)."""
    text = re.sub(r"```(?:json)?", "", text)
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            obj, _ = decoder.raw_decode(text, match.start())
        except ValueError:
            continue
        if isinstance(obj, dict) and ("tool" in obj or "final" in obj or "answer" in obj):
            return obj
    return None


def _valid_final(value: Any) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [
        {
            "path": item["path"].strip(),
            "reason": str(item.get("reason", "")).strip()[:MAX_REASON_CHARS],
        }
        for item in value
        if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"].strip()
    ]


TRIMMED = "[earlier tool output removed to fit the model's input limit; read it again if needed]"
CUT = "\n[cut to fit the model's input limit; read a smaller range]"
CHARS_PER_TOKEN = 3  # conservative: code and JSON tokenize densely
MESSAGE_OVERHEAD = 4


def _tokens(message: BaseMessage) -> int:
    return len(str(message.content)) // CHARS_PER_TOKEN + MESSAGE_OVERHEAD


def prompt_budget() -> int | None:
    """LOCATOR_MAX_PROMPT_TOKENS: input-token cap per model call (unset or invalid = no cap)."""
    try:
        value = int(os.environ.get("LOCATOR_MAX_PROMPT_TOKENS", ""))
    except ValueError:
        return None
    return value if value > 0 else None


def fit_budget(messages: list[BaseMessage], max_tokens: int | None) -> list[BaseMessage]:
    """Return a copy of messages that fits max_tokens (estimated).

    The system prompt, the first request and the newest message are kept. Older tool
    outputs (HumanMessages after the first) are replaced, oldest first, by a short
    marker. If that is not enough, the newest message is cut to fit.
    """
    if max_tokens is None or sum(_tokens(m) for m in messages) <= max_tokens:
        return list(messages)
    out = list(messages)
    total = sum(_tokens(m) for m in out)
    for i in range(2, len(out) - 1):
        if total <= max_tokens:
            break
        m = out[i]
        if isinstance(m, HumanMessage) and len(str(m.content)) > len(TRIMMED):
            total -= _tokens(m)
            out[i] = HumanMessage(TRIMMED)
            total += _tokens(out[i])
    if total > max_tokens and out:
        last = out[-1]
        room = max_tokens - (total - _tokens(last)) - MESSAGE_OVERHEAD - len(CUT) // CHARS_PER_TOKEN - 1
        text = str(last.content)[: max(room, 0) * CHARS_PER_TOKEN] + CUT
        out[-1] = type(last)(text)
    return out


def invoke_guarded(
    llm: BaseChatModel, messages: list[BaseMessage], errors: int, correction: str = CORRECTION
) -> tuple[Any, int]:
    """Call the model; a provider failure never propagates.

    Returns (reply, consecutive_errors). reply is None on failure, in which case
    `correction` is appended to messages. Only the exception type is logged.
    """
    try:
        reply = llm.invoke(fit_budget(messages, prompt_budget()))
    except Exception as exc:  # noqa: BLE001 - any provider failure is non-fatal
        log.warning("LLM call failed: %s", type(exc).__name__)
        messages.append(HumanMessage(correction))
        return None, errors + 1
    if not str(reply.content).strip():  # e.g. a reasoning model that put nothing in content
        log.warning("LLM returned an empty reply")
        messages.append(HumanMessage(correction))
        return None, errors + 1
    return reply, 0


def _agent_loop(
    llm: BaseChatModel,
    messages: list[BaseMessage],
    repo: Path,
    max_steps: int,
    reads: list[str],
) -> tuple[list[dict] | None, bool]:
    """Run the JSON tool loop. Returns (kept, hit_step_cap); kept None on cap or errors."""
    steps = errors = 0
    while steps < max_steps:
        reply, errors = invoke_guarded(llm, messages, errors)
        steps += 1
        if reply is None:
            if errors >= MAX_LLM_ERRORS:
                return None, False
            continue
        text = str(reply.content)
        messages.append(AIMessage(text))
        parsed = _parse(text)
        if parsed is not None and "final" in parsed:
            return _valid_final(parsed["final"]), False
        if parsed is None:
            messages.append(HumanMessage(CORRECTION))
        else:
            messages.append(
                HumanMessage(_run_tool(repo, parsed.get("tool"), parsed.get("args"), reads))
            )
    return None, True


# ---------------------------------------------------------------- ranking


def _is_name_hit(c: FileCandidate, name: str) -> bool:
    prefix = f"term '{name}':"
    return name in PurePosixPath(c.path).parts or any(
        e.kind == "name_template" or (e.kind == "anchor_match" and e.detail.startswith(prefix))
        for e in c.evidence
    )


def _merge(a: list[FileCandidate], b: list[FileCandidate]) -> list[FileCandidate]:
    by_path = {c.path: c for c in a}
    for c in b:
        old = by_path.get(c.path)
        by_path[c.path] = (
            c
            if old is None
            else FileCandidate(
                path=c.path, score=old.score + c.score, evidence=old.evidence + c.evidence
            )
        )
    return _sorted(list(by_path.values()))


def _glob_only(c: FileCandidate) -> bool:
    return all(e.kind == "anchor_match" and e.detail.startswith("glob '") for e in c.evidence)


def _within(directory: PurePosixPath, ancestor: PurePosixPath) -> bool:
    return directory == ancestor or ancestor in directory.parents


def _apply_proximity(candidates: list[FileCandidate], name: str) -> list[FileCandidate]:
    """Monorepo proximity: favour files near name hits, drop unrelated glob-only files.

    A file is near a name hit when its directory is inside a name-hit directory, or
    is a non-root ancestor of one (e.g. app/host.json above app/Trigger/__init__.py).
    Glob-only files are dropped only when the name is localised to a service folder,
    i.e. some name-hit directory also holds a category (non-IaC) glob match.
    """
    hit_dirs = {
        PurePosixPath(c.path).parent for c in candidates if _is_name_hit(c, name)
    } - {PurePosixPath(".")}
    if not hit_dirs:
        return candidates

    def near(c: FileCandidate) -> bool:
        own = PurePosixPath(c.path).parent
        return any(
            _within(own, d) or (own != PurePosixPath(".") and _within(d, own)) for d in hit_dirs
        )

    def category_glob(c: FileCandidate) -> bool:
        return any(
            e.detail.startswith("glob '") and e.detail[6:-1] not in IAC_GLOBS for e in c.evidence
        )

    localised = any(near(c) and category_glob(c) for c in candidates)
    result: list[FileCandidate] = []
    for c in candidates:
        if near(c):
            result.append(c.model_copy(update={"score": c.score + PROXIMITY_BONUS}))
        elif not (localised and _glob_only(c)):
            result.append(c)
    return result


def _sorted(candidates: list[FileCandidate]) -> list[FileCandidate]:
    return sorted(candidates, key=lambda c: (-c.score, c.path))


def _top(candidates: list[FileCandidate]) -> list[FileCandidate]:
    return _sorted(candidates)[:MAX_RESULT_FILES]


def _evidence_label(e: Evidence) -> str:
    """Describe evidence without any file content (term snippets are stripped)."""
    if e.kind == "anchor_match" and e.detail.startswith("term '"):
        label = e.detail.split("':", 1)[0] + "'"
        return f"{label} (line {e.line})" if e.line is not None else label
    return e.detail[:100]


def _prompt(resource: ResourceContext, intent: str, candidates: list[FileCandidate]) -> str:
    rows = []
    for c in candidates[:PROMPT_CANDIDATES]:
        details = "; ".join(_evidence_label(e) for e in c.evidence[:3])
        rows.append(f"- {c.path} (score {c.score:g}): {details}")
    return (
        f"Change intent: {intent}\n"
        f"Resource: name={resource.name} type={resource.type} category={resource.category}\n"
        "Candidate files (path, score, evidence):\n" + "\n".join(rows)
    )


def _seed_paths(
    repo: Path, anchors: Anchors, hits: list[Hit] | None = None
) -> list[str]:
    """Readable files the search agent starts from (paths only, capped)."""
    seeds: list[str] = []
    seen: set[str] = set()
    for hit in filter_hits(repo, hits or []):  # retriever hits first so the cap keeps them
        if hit.path not in seen:
            seen.add(hit.path)
            seeds.append(hit.path)
    rg = _rg()
    globbed: set[str] = set()
    for glob in [*anchors.file_globs, *VALUE_GLOBS]:
        for path in _files_matching(rg, repo, glob):
            if path not in seen and is_readable(repo / path):
                globbed.add(path)
    seeds.extend(sorted(globbed))
    return seeds[:PROMPT_CANDIDATES]


def _search_prompt(resource: ResourceContext, intent: str, seeds: list[str]) -> str:
    return (
        f"Change intent: {intent}\n"
        f"Resource: name={resource.name} type={resource.type} category={resource.category}\n"
        "The literal name was not found. Files to start from (paths only):\n"
        + "\n".join(f"- {p}" for p in seeds)
    )


# ---------------------------------------------------------------- graph


def locate(
    resource: ResourceContext,
    repo: Path,
    graph: RepoGraph,
    llm: BaseChatModel,
    change_intent: str,
    max_steps: int = 25,
    allow_inferred: bool = False,
    retriever: Retriever | None = None,
) -> LocatorResult:
    repo = Path(repo)

    name = resource.name

    def anchors_node(state: State) -> State:
        anchors = derive_anchors(resource)
        candidates = anchor_search(repo, anchors)
        # Review Focus 1: glob/RG/tag hits alone are guesses. Without at least one
        # resource-name hit (term or path segment) return no_anchor, no LLM calls.
        anchored = bool(name) and any(_is_name_hit(c, name) for c in candidates)
        reason = "ok"
        if not anchored:
            # Names built at deploy time (e.g. "${var.prefix}-func"): deterministic templates.
            templated = find_name_templates(repo, name)
            if templated:
                candidates = _merge(candidates, templated)
                anchored, reason = True, "inferred"
        return {
            "anchors": anchors,
            "candidates": candidates if anchored else [],
            "graph_used": False,
            "reason": reason if anchored else "no_anchor",
        }

    def expand_node(state: State) -> State:
        by_path = {c.path: c for c in state["candidates"]}
        used = graph.available()
        if used:
            sources = [c.path for c in state["candidates"][:EXPAND_TOP]]
            edges = graph.neighbors_many(sources, depth=1)
            for src in sources:
                for raw, relation in edges.get(src, []):
                    try:  # graph output is untrusted: keep it inside the repo
                        target, neighbor = _resolve(repo, raw)
                    except ToolError:
                        continue
                    if not is_readable(target):
                        continue
                    wording = EDGE_WORDING.get(relation, f"linked ({relation}) to")
                    edge = Evidence(kind="graph_edge", detail=f"{wording} {src}")
                    old = by_path.get(neighbor)
                    by_path[neighbor] = FileCandidate(
                        path=neighbor,
                        score=(old.score if old else 0.0) + GRAPH_SCORE,
                        evidence=(old.evidence if old else []) + [edge],
                    )
        ranked = _sorted(_apply_proximity(list(by_path.values()), name))
        return {"candidates": ranked, "graph_used": used}

    def agent_node(state: State) -> State:
        reads: list[str] = []
        messages: list[BaseMessage] = [
            SystemMessage(PROTOCOL),
            HumanMessage(_prompt(resource, change_intent, state["candidates"])),
        ]
        kept, capped = _agent_loop(llm, messages, repo, max_steps, reads)
        out: State = {"kept": kept, "reads": reads}
        if capped:
            out["reason"] = "step_cap"
        return out

    def semantic_node(state: State) -> State:
        hits: list[Hit] = []
        if retriever:
            try:
                hits = filter_hits(
                    repo, retriever.search(repo, f"{name} {resource.type} {resource.category}")
                )
            except Exception as exc:  # noqa: BLE001 - retriever failures are non-fatal
                log.warning("retriever failed: %s", type(exc).__name__)
                hits = []
        return {"semantic_hits": hits}

    def search_node(state: State) -> State:
        reads: list[str] = []
        hits = state.get("semantic_hits", [])
        messages: list[BaseMessage] = [
            SystemMessage(SEARCH_PROTOCOL),
            HumanMessage(_search_prompt(
                    resource, change_intent, _seed_paths(repo, state["anchors"], hits)
                )),
        ]
        kept, _ = _agent_loop(llm, messages, repo, SEARCH_MAX_STEPS, reads)
        found: dict[str, FileCandidate] = {}
        for item in kept or []:
            try:
                _, path = _resolve(repo, item["path"])
            except ToolError:
                continue
            if path not in reads or not item["reason"] or path in found:
                continue
            ev = Evidence(kind="agent_inferred", detail=item["reason"])
            found[path] = FileCandidate(path=path, score=AGENT_SCORE, evidence=[ev])
        if not found:
            return {"candidates": [], "reason": "no_anchor"}
        last = len(found) - 1
        for i, c in enumerate(found.values()):  # first kept ranks highest
            c.score = round(AGENT_SCORE + ORDER_STEP * (last - i), 2)
        return {"candidates": _top(list(found.values())), "reason": "inferred"}

    def finalize_node(state: State) -> State:
        candidates = state["candidates"]
        kept = state.get("kept")
        if state["reason"] == "step_cap" or not kept:
            return {"candidates": _top(candidates)}
        by_path = {c.path: c for c in candidates}
        allowed = set(by_path) | set(state.get("reads") or [])
        result: dict[str, FileCandidate] = {}
        for item in kept:
            path = _clean(item["path"])
            if path not in allowed or path in result:
                continue
            ev = Evidence(kind="agent_read", detail=item["reason"] or "kept by agent")
            old = by_path.get(path)
            result[path] = FileCandidate(
                path=path,
                score=(old.score if old else 0.0) + AGENT_SCORE,
                evidence=(old.evidence if old else []) + [ev],
            )
        return {"candidates": _top(list(result.values()) or candidates)}

    builder = StateGraph(State)
    builder.add_node("anchors", anchors_node)
    builder.add_node("expand", expand_node)
    builder.add_node("agent", agent_node)
    builder.add_node("semantic_retrieve", semantic_node)
    builder.add_node("search", search_node)
    builder.add_node("finalize", finalize_node)
    builder.set_entry_point("anchors")

    def after_anchors(s: State) -> str:
        if s["reason"] != "no_anchor":
            return "expand"
        return "semantic_retrieve" if allow_inferred and name else END

    builder.add_conditional_edges("anchors", after_anchors)
    builder.add_edge("semantic_retrieve", "search")
    builder.add_edge("search", END)
    builder.add_edge("expand", "agent")
    builder.add_edge("agent", "finalize")
    builder.add_edge("finalize", END)

    final = builder.compile().invoke({})
    return LocatorResult(
        resource_id=resource.id,
        files=final.get("candidates", []),
        graph_used=final.get("graph_used", False),
        reason=final["reason"],
    )
