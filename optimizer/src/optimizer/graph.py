"""The workflow: one LangGraph graph reviews one resource, a loop runs them all.

    check_data ─ no data or unsupported ───────────────► finish
    scan_code, only with a repository
    calculate_options ─ no price for what runs today ──► finish
    search_documents ─ nothing found ──────────────────► finish
    decide ◄─┐
    check_decision ─ invalid, calls left ─┘
         ├─ modify, shutdown, move to a VM ─► locate_files ─► finish
         ├─ move to Functions ─► check_code
         │       ├─ clear ─► build_move ───────────────► finish
         │       └─ blocked ─► search_documents, without this move (at most once)
         └─ keep, or still invalid ────────────────────► finish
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
from optimizer.calculator import HourlyPrice, finding_texts, vm_options
from optimizer.code_check import check_code
from optimizer.code_scan import FAILED
from optimizer.decision import (check_decision, correction, plain_quote, printable,
                                read_reply, start_messages)
from optimizer.function_options import function_options
from optimizer.models import (CHANGES, AppScan, CitedReason, CodeFiles, Decision, Finding,
                              Move, Option, Outcome, Reason, ReviewItem, ReviewResult,
                              RunResult)
from optimizer.moves import CodeChanged, build_move
from optimizer.prices import FunctionPrices, NoPrice

log = logging.getLogger(__name__)

MAX_CALLS = 3                       # for one decision: the first answer and two retries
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
    function_prices: Callable[[str, str], FunctionPrices]  # region, currency
    scan_app: Callable[[ReviewItem], AppScan]              # these two only with a repository
    scan_triggers: Callable[[ReviewItem], list[Finding]]
    search: Callable[[ReviewItem, list[Option]], list[Passage]]
    find_files: Callable[[ReviewItem, str], CodeFiles]     # second: the change in words


class State(TypedDict, total=False):
    """What the steps of one review hand to each other."""
    item: ReviewItem
    scan: AppScan                   # of a VM's app; never changed, as `build_move` compares it
    triggers: list[Finding]         # of a Function app
    options: list[Option]
    passages: list[Passage]
    messages: list[BaseMessage]     # the conversation with the model
    prompt_text: str                # its first request: the only source of figures
    calls: int                      # all model calls so far
    tries: int                      # those of this conversation
    reply: str                      # the last answer; empty when there was none
    failure: str                    # the type of the last call's error; empty when none
    decision: Decision | None       # set only once it has passed the checks
    outcome: Outcome | None         # set by whichever step settles it
    problems: list[str]
    code_checked: bool
    move: Move
    files: CodeFiles
    result: ReviewResult


def build_graph(deps: Deps) -> CompiledStateGraph:
    graph = StateGraph(State)
    graph.add_node("check_data", _check_data)
    graph.add_node("scan_code", partial(_scan_code, deps))
    graph.add_node("calculate_options", partial(_calculate_options, deps))
    graph.add_node("search_documents", partial(_search_documents, deps))
    graph.add_node("decide", partial(_decide, deps))
    graph.add_node("check_decision", _check_answer)
    graph.add_node("check_code", partial(_check_code, deps))
    graph.add_node("build_move", _build_move)
    graph.add_node("locate_files", partial(_locate_files, deps))
    graph.add_node("finish", _finish)

    graph.add_edge(START, "check_data")
    graph.add_conditional_edges("check_data", _after_check_data,
                                ["scan_code", "calculate_options", "finish"])
    graph.add_edge("scan_code", "calculate_options")
    graph.add_conditional_edges("calculate_options", _after_options,
                                ["search_documents", "finish"])
    graph.add_conditional_edges("search_documents", _after_search, ["decide", "finish"])
    graph.add_edge("decide", "check_decision")
    graph.add_conditional_edges("check_decision", _after_check,
                                ["decide", "check_code", "locate_files", "finish"])
    graph.add_conditional_edges("check_code", _after_code_check,
                                ["build_move", "search_documents"])
    graph.add_edge("build_move", "finish")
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
    state: State = {"item": item, "calls": 0}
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
        return _result(state, outcome="needs_review", problems=[
            f"the review stopped with an error ({type(error).__name__})"])


def _result(state: State, **settled) -> ReviewResult:
    """What was worked out so far, and how it ended."""
    return ReviewResult(
        item=state["item"], options=state.get("options", []), scan=state.get("scan"),
        code_checked=state.get("code_checked", False), move=state.get("move"),
        files=state.get("files"), calls=state["calls"], **settled)


# --- the steps ---

def _check_data(state: State) -> State:
    item = state["item"]
    if item.unsupported:
        return {"outcome": "needs_review", "problems": [item.unsupported]}
    if item.missing:
        return {"outcome": "insufficient_data", "problems": item.missing}
    return {}


def _scan_code(deps: Deps, state: State) -> State:
    """Without a model. Code that could not be scanned only blocks the move."""
    item = state["item"]
    function_app = item.kind == "function_app"
    try:
        if function_app:
            return {"triggers": deps.scan_triggers(item)}
        return {"scan": deps.scan_app(item)}
    except Exception as error:
        log.error("could not scan the code: %s", type(error).__name__)
        log.debug("where it failed", exc_info=True)
        fault = [Finding(path="", what=FAILED)]
        return {"triggers": fault} if function_app else {"scan": AppScan(blockers=fault)}


def _calculate_options(deps: Deps, state: State) -> State:
    item = state["item"]
    try:
        if item.kind == "function_app":
            prices = deps.function_prices(item.region, item.currency)
            return {"options": function_options(item, deps.hourly, prices,
                                                state.get("triggers"))}
        scan = state.get("scan")
        return {"options": vm_options(item, deps.hourly, scan,
                                      _move_prices(deps, item) if scan else None)}
    except NoPrice as error:                # says which one
        return {"outcome": "needs_review", "problems": [str(error)]}


def _move_prices(deps: Deps, item: ReviewItem) -> FunctionPrices | None:
    """Without them only the move is missing, so nothing here may stop the review."""
    try:
        return deps.function_prices(item.region, item.currency)
    except Exception as error:
        log.warning("no prices for a move to Azure Functions: %s", type(error).__name__)
        return None


def _search_documents(deps: Deps, state: State) -> State:
    """Starts a conversation. After a blocked move this is the second one."""
    passages = deps.search(state["item"], state["options"])
    if not passages:
        return {"outcome": "needs_review", "problems": [NO_PASSAGES]}
    messages = start_messages(state["item"], state["options"], passages, state.get("scan"))
    return {"passages": passages, "messages": messages, "tries": 0,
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
    return {"reply": reply, "failure": failure, "calls": state["calls"] + 1,
            "tries": state["tries"] + 1}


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
    if state["tries"] >= MAX_CALLS:
        # For the reader only; the model is not told what went wrong with the call.
        if state["failure"]:
            problems = [f"{NO_ANSWER.rstrip('.')} ({state['failure']})."]
        return {"outcome": "needs_review", "problems": [GAVE_UP, *problems]}
    bad_answer = [AIMessage(state["reply"])] if answered else []
    return {"messages": [*state["messages"], *bad_answer,
                         HumanMessage(correction(problems))]}


def _check_code(deps: Deps, state: State) -> State:
    """The model reads the code. What it finds, or that it could not, blocks every move
    to Functions, so the next decision cannot lead here again."""
    check = check_code(state["item"], state["scan"], deps.llm)
    checked: State = {"calls": state["calls"] + check.calls, "code_checked": check.clear}
    if check.clear:
        return checked
    problems = [check.problem] if check.problem else finding_texts(check.blockers)
    options = [o.model_copy(update={"fits": False, "problems": [*o.problems, *problems]})
               if _is_to_functions(o.id) else o for o in state["options"]]
    return {**checked, "options": options, "decision": None, "outcome": None}


def _build_move(state: State) -> State:
    option = _option(state["options"], state["decision"].option_id)
    try:
        return {"move": build_move(state["item"], option, state["scan"])}
    except CodeChanged as error:
        return {"outcome": "needs_review", "decision": None, "problems": [str(error)]}


def _locate_files(deps: Deps, state: State) -> State:
    today = _option(state["options"], "keep")
    chosen = _option(state["options"], state["decision"].option_id)
    change = {"modify": f"resize {today.target} to {chosen.target}",
              "shutdown": "turn off",
              "migrate": "move from Azure Functions to a VM"}[chosen.action]
    return {"files": deps.find_files(state["item"], change)}


def _finish(state: State) -> State:
    result = _result(state, outcome=state["outcome"], problems=state.get("problems", []))
    decision = state.get("decision")
    if decision:
        passages = {p.id: p for p in state["passages"]}
        result.chosen = _option(result.options, decision.option_id)
        result.reasons = [_cite(r, passages[r.passage_id]) for r in decision.reasons]
        result.risks = decision.risks
    return {"result": result}


def _option(options: list[Option], option_id: str) -> Option:
    return next(o for o in options if o.id == option_id)


def _is_to_functions(option_id: str) -> bool:
    return option_id.startswith("functions:")


def _cite(reason: Reason, passage: Passage) -> CitedReason:
    """The report prints exactly the words that were checked."""
    return CitedReason(text=reason.text, quote=plain_quote(reason.quote),
                       title=passage.title, url=passage.url, updated=passage.updated)


# --- where to go next ---

def _after_check_data(state: State) -> str:
    if state.get("outcome"):
        return "finish"
    return "scan_code" if state["item"].repo_path else "calculate_options"


def _after_options(state: State) -> str:
    return "finish" if state.get("outcome") else "search_documents"


def _after_search(state: State) -> str:
    return "finish" if state.get("outcome") else "decide"


def _after_check(state: State) -> str:
    if not state.get("outcome"):
        return "decide"
    if state["outcome"] not in CHANGES:
        return "finish"
    to_functions = _is_to_functions(state["decision"].option_id)
    return "check_code" if to_functions else "locate_files"


def _after_code_check(state: State) -> str:
    return "build_move" if state["code_checked"] else "search_documents"
