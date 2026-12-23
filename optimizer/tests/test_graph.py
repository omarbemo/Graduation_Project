import json
import logging
from dataclasses import replace

import pytest

from builders import FAILS, VM_ID, Scripted, vm
from mini_rag.doc_index import Passage
from optimizer.graph import Deps, build_graph, review_all
from optimizer.models import CodeFiles, FileRef
from optimizer.prices import NoPrice

PRICES = {"Standard_D4s_v5": .192, "Standard_D2s_v5": .096}
QUOTE = "P95 of CPU and Outbound Network utilization at 40% or lower"
PASSAGE = Passage(id="advisor-resize#4", doc_id="advisor-resize", title="Resize rules",
                  url="https://learn.microsoft.com/x", updated="2026-04-01",
                  heading="Resize recommendations", text=f"- {QUOTE}.", score=1.0)
FOUND = CodeFiles(status="found", files=[FileRef(path="main.tf", line=3, why="defines it")])


def answer(option_id="resize:Standard_D2s_v5", action="modify", quote=QUOTE):
    reason = {"text": "CPU stays low.", "passage_id": "advisor-resize#4", "quote": quote}
    return json.dumps({"final": {"action": action, "option_id": option_id,
                                 "reasons": [reason], "risks": []}})


GOOD = answer()
KEEP = answer("keep", "keep")
BAD = answer(option_id="resize:Standard_X")
def hourly(size, region, windows, currency):
    if region == "nowhere":
        raise RuntimeError("price service down at /home/someone")
    if size not in PRICES:
        raise NoPrice(size)
    return PRICES[size]


def make(*replies, passages=(PASSAGE,), files=FOUND):
    llm = Scripted(responses=list(replies) or [GOOD])
    asked = []

    def find_files(item, change):
        asked.append(change)
        return files

    return Deps(llm, hourly, lambda item, options: list(passages), find_files), llm, asked


def review(item=None, *replies, **kwargs):
    deps, llm, asked = make(*replies, **kwargs)
    [result] = review_all([item or vm()], deps).results
    return result, llm, asked


def test_modify_path():
    result, llm, asked = review()
    assert result.outcome == "modify"
    assert result.chosen.target == "Standard_D2s_v5"
    [reason] = result.reasons
    assert (reason.quote, reason.title, reason.url, reason.updated) == (
        QUOTE, "Resize rules", "https://learn.microsoft.com/x", "2026-04-01")
    assert result.files == FOUND and asked == ["resize Standard_D4s_v5 to Standard_D2s_v5"]
    assert result.problems == [] and len(llm.seen) == 1


def test_the_printed_quote_is_the_checked_one():
    result, _, _ = review(None, answer(quote=f'"**{QUOTE}**..."'))
    assert result.reasons[0].quote == QUOTE


def test_the_search_is_given_the_calculated_options():
    deps, _, _ = make()
    asked = []

    def search(item, options):
        asked.append((item.id, [o.id for o in options]))
        return [PASSAGE]

    deps.search = search
    [result] = review_all([vm()], deps).results
    assert asked == [("vm-1", [o.id for o in result.options])]
    assert "resize:Standard_D2s_v5" in asked[0][1]


def test_keep_does_not_locate_files():
    result, _, asked = review(None, KEEP)
    assert result.outcome == "keep" and result.chosen.id == "keep"
    assert result.files is None and asked == []


@pytest.mark.parametrize("item, outcome, why", [
    (vm(load=None, missing=["3 hours of data, at least 7 days needed"]),
     "insufficient_data", "3 hours of data, at least 7 days needed"),
    (vm(load=None, unsupported="the VM size is not given", missing=["no CPU data"]),
     "needs_review", "the VM size is not given"),
])
def test_short_data_never_calls_the_model(item, outcome, why):
    result, llm, asked = review(item)
    assert (result.outcome, result.problems) == (outcome, [why])
    assert llm.seen == [] and asked == []
    assert result.options == [] and result.chosen is None


def test_no_passages_needs_a_person_without_a_model_call():
    result, llm, _ = review(passages=[])
    assert result.outcome == "needs_review" and llm.seen == []
    assert "passages" in result.problems[0]
    assert result.options and result.chosen is None


GAVE_UP = ("The model gave no answer that passed the checks in 3 calls; "
           "the reasons for refusing its last answer follow.")


def test_bad_answer_is_retried_with_the_problem():
    result, llm, _ = review(None, BAD, GOOD)
    assert result.outcome == "modify" and result.problems == []
    first, second = llm.seen
    assert second[:len(first)] == first
    reply, again = second[len(first):]
    assert reply.content == BAD
    assert "Your answer was not accepted" in again.content
    assert "'resize:Standard_X' is not in the list" in again.content


def test_figures_are_checked_against_the_first_prompt_only():
    """The bad answer's made-up number is repeated in the correction, and stays made up."""
    invented = GOOD.replace("CPU stays low.", "It saves 87 percent.")
    result, _, _ = review(None, invented)
    assert result.outcome == "needs_review" and "87" in result.problems[1]


def test_three_bad_answers_need_a_person():
    result, llm, asked = review(None, BAD, BAD, BAD, GOOD)
    assert result.outcome == "needs_review" and len(llm.seen) == 3
    assert result.problems[0] == GAVE_UP
    assert "not in the list" in result.problems[1]
    assert result.options and result.chosen is None and result.reasons == []
    assert asked == []


@pytest.mark.parametrize("nothing", [FAILS, "  "])
def test_a_call_without_an_answer_is_one_of_the_three(nothing):
    result, llm, _ = review(None, nothing, nothing, nothing, GOOD)
    assert result.outcome == "needs_review" and len(llm.seen) == 3
    why = " (ConnectionError)" if nothing == FAILS else ""
    assert result.problems == [GAVE_UP, f"The model gave no answer{why}."]
    # Our correction, not the locator's, and only one for each failed call.
    sent = llm.seen[1]
    assert len(sent) == len(llm.seen[0]) + 1
    assert "The model gave no answer." in sent[-1].content and '"tool"' not in sent[-1].content


def test_one_failure_does_not_stop_the_others(caplog):
    broken = vm(id="vm-a", region="nowhere")
    function_app = vm(id="vm-b", load=None, unsupported="virtual machines only")
    deps, _, _ = make(GOOD)
    with caplog.at_level(logging.DEBUG):
        run = review_all([broken, function_app, vm(id="vm-c")], deps)
    assert [r.outcome for r in run.results] == ["needs_review", "needs_review", "modify"]
    assert run.monthly_saving == 70.08
    assert run.results[0].problems == ["the review stopped with an error (RuntimeError)"]
    assert "price service down" in caplog.text


def test_an_error_keeps_the_options_already_calculated():
    deps, _, _ = make()

    def search(item, options):
        raise OSError("/home/someone/index is broken")

    deps.search = search
    [result] = review_all([vm()], deps).results
    assert result.problems == ["the review stopped with an error (OSError)"]
    assert result.options[0].id == "keep" and result.chosen is None


def test_run_totals():
    deps, _, _ = make(GOOD, GOOD)
    run = review_all([vm(id="a", currency="EUR"), vm(id="b", currency="EUR")], deps)
    assert run.currency == "EUR" and run.monthly_saving == 140.16
    assert run.created_at.tzinfo is not None


def test_a_shutdown_is_a_change_without_a_file_search():
    result, _, asked = review(vm(cpu=0.4, cpu_max=0.5, network=1),
                              answer("shutdown", "shutdown"))
    assert result.outcome == "shutdown" and result.chosen.target == "turned off"
    assert asked == []


def test_run_total_counts_a_shutdown():
    deps, _, _ = make(answer("shutdown", "shutdown"))
    run = review_all([vm(cpu=0.4, cpu_max=0.5, network=1)], deps)
    assert run.monthly_saving == 140.16


def test_a_bug_in_the_options_is_not_reported_as_a_missing_price():
    result, _, _ = review(vm(vm_size="Standard_Unknown"))       # KeyError: a LookupError
    assert result.problems == ["the review stopped with an error (KeyError)"]


def test_empty_run():
    run = review_all([], make()[0])
    assert (run.results, run.currency, run.monthly_saving) == ([], "USD", 0)


def test_graph_has_the_steps_of_the_diagram():
    nodes = set(build_graph(make()[0]).get_graph().nodes)
    assert {"check_data", "calculate_options", "search_documents", "decide",
            "check_decision", "locate_files", "finish"} <= nodes


@pytest.mark.parametrize("status", ["no_repo", "failed"])
def test_file_trouble_does_not_change_the_decision(status):
    files = CodeFiles(status=status, note="why there are no files")
    result, _, asked = review(files=files)
    assert result.outcome == "modify" and result.files == files and asked
    assert result.chosen.target == "Standard_D2s_v5" and result.reasons


def test_the_locator_limit_does_not_cut_the_decision_prompt(monkeypatch):
    monkeypatch.setenv("LOCATOR_MAX_PROMPT_TOKENS", "3500")
    passages = [PASSAGE] + [
        replace(PASSAGE, id=f"waf-vm#{n}",
                text=f"Exception {n}. " + "Keep the size. " * 93)
        for n in range(1, 8)]
    result, llm, _ = review(None, BAD, GOOD, passages=passages)
    assert result.outcome == "modify" and len(llm.seen) == 2
    for call in llm.seen:
        assert all(p.text in call[1].content for p in passages)
    assert "Your answer was not accepted" in llm.seen[1][-1].content


def test_a_failed_call_logs_only_its_type(caplog):
    review(None, FAILS, GOOD)
    assert "ConnectionError" in caplog.text and "secret detail" not in caplog.text


@pytest.mark.parametrize("replies, calls", [((GOOD,), 1), ((BAD, GOOD), 2),
                                            ((BAD, FAILS, BAD), 3)])
def test_a_result_says_how_many_calls_the_decision_took(replies, calls):
    result, _, _ = review(None, *replies)
    assert result.calls == calls


def test_a_review_that_never_asks_the_model_took_no_call():
    result, _, _ = review(vm(load=None, missing=["no CPU data"]))
    assert result.calls == 0


def test_a_review_that_breaks_keeps_the_count_of_calls():
    def broken(item, change):
        raise OSError("disk")
    deps, _, _ = make(BAD, GOOD)
    [result] = review_all([vm()], replace(deps, find_files=broken)).results
    assert result.outcome == "needs_review" and result.calls == 2


def test_no_price_for_the_current_size_needs_a_person_and_says_why():
    deps, llm, _ = make()
    searched = []
    deps.search = lambda *asked: searched.append(asked)
    [result] = review_all([vm(vm_size="Standard_D8s_v5")], deps).results
    assert result.outcome == "needs_review"
    assert result.problems == ["no price for Standard_D8s_v5 in eastus"]
    assert searched == [] and llm.seen == [] and result.calls == 0


@pytest.mark.parametrize("item_id, shown", [("vm-a", "vm-a"), (VM_ID, "(hidden)")])
def test_a_broken_review_logs_no_name_and_only_a_safe_id(caplog, item_id, shown):
    broken = vm(id=item_id, name="customer-name", region="nowhere")
    with caplog.at_level(logging.DEBUG):
        review(broken)
    [error] = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert error.getMessage() == f"review of resource {shown} failed: RuntimeError"
    assert not error.exc_info
    [trace] = [r for r in caplog.records if r.exc_info]
    assert trace.levelno == logging.DEBUG
