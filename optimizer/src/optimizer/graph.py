"""The workflow: one LangGraph graph reviews one resource, a loop runs them all.

    check_data ─ no data or unsupported ──────────────► finish
    calculate_options ─ no price for the current size ─► finish
    search_documents ─ nothing found ─────────────────► finish
    decide ◄─┐
    check_decision ─ invalid, calls left ─┘
         ├─ modify ─► locate_files ──────────────────► finish
         └─ anything else, or still invalid ─────────► finish
"""
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
from typing import TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from mini_rag.doc_index import Passage
from optimizer.calculator import HourlyPrice, vm_options
from optimizer.decision import (check_decision, correction, plain_quote, printable,
                                read_reply, start_messages)
from optimizer.models import (CHANGES, CitedReason, CodeFiles, Decision, Option, Outcome,
                              Reason, ReviewItem, ReviewResult, RunResult)
from optimizer.prices import NoPrice

log = logging.getLogger(__name__)

MAX_CALLS = 3                       # the first answer and two retries
NO_ANSWER = "The model gave no answer."
# The problems are worded for the model; this tells a reader of the report so.
GAVE_UP = (f"The model gave no answer that passed the checks in {MAX_CALLS} calls; "
           "the reasons for refusing its last answer follow.")
NO_PASSAGES = ("the document search found no passages, "
               "so there is no basis for a decision")


@dataclass
class Deps:
    """Everything from outside, so that tests can replace it."""
    llm: BaseChatModel
    hourly: HourlyPrice
    search: Callable[[ReviewItem, list[Option]], list[Passage]]
    find_files: Callable[[ReviewItem, str], CodeFiles]     # second: the change in words


class State(TypedDict, total=False):
    """What the steps of one review hand to each other."""
    item: ReviewItem
    options: list[Option]
    passages: list[Passage]
    messages: list[BaseMessage]     # the conversation with the model
    prompt_text: str                # the first request: the only source of figures
    calls: int
    reply: str                      # the last answer; empty when there was none
    failure: str                    # the type of the last call's error; empty when none
    decision: Decision              # set only once it has passed the checks
    outcome: Outcome                # set by whichever step settles it
    problems: list[str]
    files: CodeFiles
    result: ReviewResult


def build_graph(deps: Deps) -> CompiledStateGraph:
    graph = StateGraph(State)
    graph.add_node("check_data", _check_data)
    graph.add_node("calculate_options", partial(_calculate_options, deps))
    graph.add_node("search_documents", partial(_search_documents, deps))
    graph.add_node("decide", partial(_decide, deps))
    graph.add_node("check_decision", _check_answer)
    graph.add_node("locate_files", partial(_locate_files, deps))
    graph.add_node("finish", _finish)

    graph.add_edge(START, "check_data")
    graph.add_conditional_edges("check_data", _after_check_data,
                                ["calculate_options", "finish"])
    graph.add_conditional_edges("calculate_options", _after_options,
                                ["search_documents", "finish"])
    graph.add_conditional_edges("search_documents", _after_search, ["decide", "finish"])
    graph.add_edge("decide", "check_decision")
    graph.add_conditional_edges("check_decision", _after_check,
                                ["decide", "locate_files", "finish"])
    graph.add_edge("locate_files", "finish")
    graph.add_edge("finish", END)
    return graph.compile()


def review_all(items: list[ReviewItem], deps: Deps) -> RunResult:
    graph = build_graph(deps)
    results = [_review(graph, item) for item in items]
    saving = sum(r.chosen.saving for r in results if r.outcome in CHANGES)
    return RunResult(
        created_at=datetime.now(timezone.utc),
        currency=items[0].currency if items else "USD",
        results=results, monthly_saving=round(saving, 2))


def _review(graph: CompiledStateGraph, item: ReviewItem) -> ReviewResult:
    """One broken resource must not stop the others."""
    state: State = {"item": item}
    try:
        # Streamed, so that what was worked out before an error is not lost.
        for state in graph.stream(state, stream_mode="values"):
            pass
        return state["result"]
    except Exception as error:
        # No name, and no error text above debug level: either can be private.
        log.error("review of resource %s failed: %s",
                  printable(item, item.id), type(error).__name__)
        log.debug("where it failed", exc_info=True)
        return ReviewResult(
            item=item, outcome="needs_review", options=state.get("options", []),
            calls=state.get("calls", 0),
            problems=[f"the review stopped with an error ({type(error).__name__})"])


# --- the steps ---

def _check_data(state: State) -> State:
    item = state["item"]
    if item.unsupported:
        return {"outcome": "needs_review", "problems": [item.unsupported]}
    if item.missing:
        return {"outcome": "insufficient_data", "problems": item.missing}
    if item.kind == "function_app":     # Task 8 gives them their own steps
        return {"outcome": "needs_review",
                "problems": ["Function apps cannot be reviewed yet"]}
    return {}


def _calculate_options(deps: Deps, state: State) -> State:
    try:
        return {"options": vm_options(state["item"], deps.hourly)}
    except NoPrice as error:                # says which size
        return {"outcome": "needs_review", "problems": [str(error)]}


def _search_documents(deps: Deps, state: State) -> State:
    passages = deps.search(state["item"], state["options"])
    if not passages:
        return {"outcome": "needs_review", "problems": [NO_PASSAGES]}
    messages = start_messages(state["item"], state["options"], passages)
    return {"passages": passages, "messages": messages, "calls": 0,
            "prompt_text": "\n".join(str(m.content) for m in messages)}


def _decide(deps: Deps, state: State) -> State:
    """One model call. A call that fails still counts.

    The whole prompt is sent: a cut one could lose the passages that argue against
    a change. A model that cannot take it gives no answer.
    """
    reply, failure = "", ""
    try:
        reply = str(deps.llm.invoke(state["messages"]).content)
    except Exception as error:
        failure = type(error).__name__      # never its text, which may repeat a key
        log.warning("model call failed: %s", failure)
    return {"reply": reply, "failure": failure, "calls": state["calls"] + 1}


def _check_answer(state: State) -> State:
    """Accept the answer, ask again, or give up after the last call."""
    answered = bool(state["reply"].strip())
    decision, problems = None, [NO_ANSWER]
    if answered:
        decision, problems = read_reply(state["reply"])
    if decision:
        problems = check_decision(decision, state["options"], state["passages"],
                                  state["prompt_text"])
    if not problems:
        return {"outcome": decision.action, "decision": decision, "problems": []}
    if state["calls"] >= MAX_CALLS:
        # For the reader only; the model is not told what went wrong with the call.
        if state["failure"]:
            problems = [f"{NO_ANSWER.rstrip('.')} ({state['failure']})."]
        return {"outcome": "needs_review", "problems": [GAVE_UP, *problems]}
    bad_answer = [AIMessage(state["reply"])] if answered else []
    return {"messages": [*state["messages"], *bad_answer,
                         HumanMessage(correction(problems))]}


def _locate_files(deps: Deps, state: State) -> State:
    item, decision = state["item"], state["decision"]
    target = _chosen(state["options"], decision).target
    return {"files": deps.find_files(item, f"resize {item.vm_size} to {target}")}


def _finish(state: State) -> State:
    result = ReviewResult(
        item=state["item"], outcome=state["outcome"], options=state.get("options", []),
        files=state.get("files"), problems=state.get("problems", []),
        calls=state.get("calls", 0))
    decision = state.get("decision")
    if decision:
        passages = {p.id: p for p in state["passages"]}
        result.chosen = _chosen(result.options, decision)
        result.reasons = [_cite(r, passages[r.passage_id]) for r in decision.reasons]
        result.risks = decision.risks
    return {"result": result}


def _chosen(options: list[Option], decision: Decision) -> Option:
    return next(o for o in options if o.id == decision.option_id)


def _cite(reason: Reason, passage: Passage) -> CitedReason:
    """The report prints exactly the words that were checked."""
    return CitedReason(text=reason.text, quote=plain_quote(reason.quote),
                       title=passage.title, url=passage.url, updated=passage.updated)


# --- where to go next ---

def _after_check_data(state: State) -> str:
    return "finish" if "outcome" in state else "calculate_options"


def _after_options(state: State) -> str:
    return "finish" if "outcome" in state else "search_documents"


def _after_search(state: State) -> str:
    return "finish" if "outcome" in state else "decide"


def _after_check(state: State) -> str:
    if "outcome" not in state:
        return "decide"
    return "locate_files" if state["outcome"] == "modify" else "finish"
