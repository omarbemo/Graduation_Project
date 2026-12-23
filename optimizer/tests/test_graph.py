import json
import logging
from dataclasses import replace

import pytest

from builders import FAILS, VM_ID, Scripted, function_app, vm
from code_samples import APP, repo      # noqa: F401 (`repo` is a fixture)
from mini_rag.doc_index import Passage
from optimizer.code_scan import scan_app, scan_triggers
from optimizer.graph import Deps, build_graph, review_all
from optimizer.models import CodeFiles, FileRef
from optimizer.prices import FunctionPrices, NoPrice
from optimizer.report import write_pdf

PRICES = {"Standard_D4s_v5": .192, "Standard_D2s_v5": .096, "Standard_D8as_v5": .344}
FUNCTIONS = FunctionPrices(gb_second=0.000026, execution=0.0000004)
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

    deps = Deps(
        llm=llm, hourly=hourly, function_prices=lambda region, currency: FUNCTIONS,
        scan_app=lambda item: scan_app(item.repo_path, item.app_path),
        scan_triggers=lambda item: scan_triggers(item.repo_path, item.app_path),
        search=lambda item, options: list(passages), find_files=find_files)
    return deps, llm, asked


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


def test_a_shutdown_searches_the_files_too():
    result, _, asked = review(vm(cpu=0.4, cpu_max=0.5, network=1),
                              answer("shutdown", "shutdown"))
    assert result.outcome == "shutdown" and result.chosen.target == "turned off"
    assert result.files == FOUND and asked == ["turn off"]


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
    assert nodes == {
        "__start__", "check_data", "scan_code", "calculate_options", "search_documents",
        "decide", "check_decision", "check_code", "build_move", "locate_files", "finish",
        "__end__"}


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


# --- a move to Azure Functions ---

MOVE = answer("functions:flex-512", "migrate")
CLEAR = '{"final": {"blockers": []}}'
SLEEP = "import time\n\n@app.get('/slow')\ndef slow():\n    time.sleep(300)\n"
BLOCKED = json.dumps({"final": {"blockers": [
    {"path": "main.py", "quote": "time.sleep(300)", "why": "a request waits too long"}]}})
FOUND_IN_CODE = "the code: a request waits too long (main.py, line 7)"
MOVES = ["functions:flex-512", "functions:flex-2048"]


def movable(repo, **changes):
    """A VM with little to do, whose app the scan lets go."""
    repo({"requirements.txt": "fastapi\n", "main.py": APP + SLEEP})
    return vm(cpu=4, cpu_avg=2, cpu_max=6, repo_path=repo.path, **changes)


def moves_of(result):
    return {o.id: o for o in result.options if o.id.startswith("functions:")}


def test_a_move_whose_code_is_clear_gets_its_files(repo):
    result, llm, asked = review(movable(repo), MOVE, CLEAR)
    assert result.outcome == "migrate" and result.chosen.id == "functions:flex-512"
    assert result.move.name == "web-vm-01-func"
    assert sorted(result.move.files) == ["function_app.py", "host.json", "requirements.txt"]
    assert result.code_checked and result.scan == scan_app(repo.path)
    assert result.calls == len(llm.seen) == 2 and result.reasons
    assert "time.sleep(300)" in llm.seen[1][1].content
    assert result.files is None and asked == []


def test_a_blocked_move_is_decided_again_without_it(repo):
    result, llm, asked = review(movable(repo), MOVE, BLOCKED, KEEP)
    assert result.outcome == "keep" and result.move is None and asked == []
    assert not result.code_checked and result.calls == 3
    for option in moves_of(result).values():
        assert not option.fits and FOUND_IN_CODE in option.problems
    first, _, second = llm.seen
    assert FOUND_IN_CODE not in first[1].content
    assert len(second) == 2 and second[1].content.count(FOUND_IN_CODE) == len(MOVES)
    # What the model found is not the scan's: `build_move` compares that with a new scan.
    assert result.scan == scan_app(repo.path)


def test_a_reason_against_a_move_is_added_to_the_ones_it_has(repo):
    before = review(movable(repo, monthly_cost=50), KEEP)[0]
    after = review(movable(repo, monthly_cost=50), MOVE, BLOCKED, KEEP)[0]
    assert moves_of(before)["functions:flex-2048"].problems
    for option_id, option in moves_of(before).items():
        assert moves_of(after)[option_id].problems == [*option.problems, FOUND_IN_CODE]


def test_the_documents_are_searched_again_for_what_is_left(repo):
    deps, _, _ = make(MOVE, BLOCKED, KEEP)
    asked = []

    def search(item, options):
        asked.append(any(o.action == "migrate" and o.fits for o in options))
        return [PASSAGE]

    deps.search = search
    review_all([movable(repo)], deps)
    assert asked == [True, False]


def test_nothing_found_for_the_second_decision_needs_a_person(repo):
    deps, llm, _ = make(MOVE, BLOCKED, KEEP)
    found = iter([[PASSAGE], []])
    deps.search = lambda item, options: next(found)
    [result] = review_all([movable(repo)], deps).results
    assert result.outcome == "needs_review" and "passages" in result.problems[0]
    assert result.chosen is None and result.calls == len(llm.seen) == 2


def test_the_second_decision_has_all_its_calls(repo):
    result, llm, _ = review(movable(repo), BAD, BAD, MOVE, BLOCKED, BAD, BAD, KEEP)
    assert result.outcome == "keep" and result.calls == len(llm.seen) == 7


def test_the_second_decision_can_fail_too(repo):
    result, llm, _ = review(movable(repo), MOVE, BLOCKED, BAD, BAD, BAD, KEEP)
    assert result.outcome == "needs_review" and result.problems[0] == GAVE_UP
    assert result.chosen is None and result.reasons == []
    assert result.calls == len(llm.seen) == 5


def test_a_blocked_move_cannot_be_chosen_again(repo):
    result, llm, _ = review(movable(repo), MOVE, BLOCKED, MOVE,
                            answer("functions:flex-2048", "migrate"), GOOD)
    assert result.outcome == "modify" and result.calls == len(llm.seen) == 5
    assert "does not fit" in llm.seen[3][-1].content


def test_a_check_that_fails_is_like_a_blocker_but_says_so(repo):
    result, llm, _ = review(movable(repo), MOVE, FAILS, KEEP)
    why = "the code could not be checked: the model gave no answer (ConnectionError)"
    assert result.outcome == "keep" and not result.code_checked and result.calls == 3
    for option in moves_of(result).values():
        assert not option.fits and option.problems == [why]
    assert why in llm.seen[2][1].content


def test_a_figure_that_the_check_made_up_never_counts_as_given(repo):
    invented = json.dumps({"final": {"blockers": [
        {"path": "main.py", "quote": "time.sleep(300)", "why":
         "a request waits 900 seconds and the move costs 412 USD more a month"}]}})
    repeated = KEEP.replace("CPU stays low.", "Moving would cost 412 USD more a month and "
                                              "a request waits 900 seconds.")
    result, llm, _ = review(movable(repo), MOVE, invented, invented, repeated, KEEP)
    assert result.outcome == "keep" and result.calls == len(llm.seen) == 5
    assert "The number 412" in llm.seen[4][-1].content
    assert "The number 900" in llm.seen[4][-1].content
    problems = str([o.problems for o in result.options])
    assert "412" not in problems and "could not be checked" in problems


def test_no_files_when_the_code_changed_after_the_check(repo):
    class Slow(Scripted):
        def _call(self, messages, *args, **kwargs):
            if len(self.seen) == 1:                 # while the model reads the code
                repo({"main.py": APP})
            return super()._call(messages, *args, **kwargs)

    deps, _, asked = make()
    deps.llm = Slow(responses=[MOVE, CLEAR])
    [result] = review_all([movable(repo)], deps).results
    assert result.outcome == "needs_review" and result.move is None
    assert result.problems == ["the code changed since it was checked"]
    assert result.chosen is None and result.reasons == [] and asked == []
    assert moves_of(result) and result.calls == 2


def test_a_move_that_breaks_keeps_what_was_worked_out(repo, monkeypatch):
    def broken(*args):
        raise OSError("disk")

    monkeypatch.setattr("optimizer.graph.build_move", broken)
    result, _, _ = review(movable(repo), MOVE, CLEAR)
    assert result.problems == ["the review stopped with an error (OSError)"]
    assert moves_of(result) and result.scan.entry == "main.py" and result.calls == 2


# --- the code scan and the prices ---

def never(*asked):
    raise AssertionError("asked without a repository")


def test_without_a_repository_nothing_is_scanned_and_no_move_is_offered():
    deps, llm, _ = make(MOVE, KEEP)
    deps = replace(deps, scan_app=never, scan_triggers=never, function_prices=never)
    [result] = review_all([vm(cpu=4, cpu_avg=2, cpu_max=6)], deps).results
    assert result.outcome == "keep" and result.scan is None and moves_of(result) == {}
    assert "is not in the list" in llm.seen[1][-1].content      # the move it asked for
    assert "Azure Functions" not in llm.seen[0][1].content


def test_a_scan_that_finds_something_blocks_the_move(repo):
    repo({"requirements.txt": "fastapi\n",
          "main.py": APP + "import threading\nthreading.Thread(target=print).start()\n"})
    result, llm, _ = review(vm(cpu=4, cpu_avg=2, cpu_max=6, repo_path=repo.path), KEEP)
    assert result.outcome == "keep" and result.scan.blockers and len(llm.seen) == 1
    assert list(moves_of(result)) == MOVES
    assert not any(o.fits for o in moves_of(result).values())


def test_the_warnings_of_the_scan_reach_the_model(repo):
    item = movable(repo)
    repo({"requirements.txt": "fastapi\ntorch\n"})
    result, llm, _ = review(item, KEEP)
    assert result.scan.warnings and result.scan.blockers == []
    assert ("Code: a FastAPI web app; an automatic check found: torch is a large package"
            in llm.seen[0][1].content)


def broken_part(*asked):
    raise OSError("/home/someone")


@pytest.mark.parametrize("part, moves", [("scan_app", MOVES), ("function_prices", [])])
def test_a_scan_or_price_that_fails_leaves_the_other_options(repo, caplog, part, moves):
    deps, _, _ = make(GOOD)
    [result] = review_all([movable(repo)], replace(deps, **{part: broken_part})).results
    assert result.outcome == "modify" and list(moves_of(result)) == moves
    assert not any(o.fits for o in moves_of(result).values())
    assert "OSError" in caplog.text and "someone" not in caplog.text


# --- Function apps ---

TRIGGER = ("import azure.functions as func\napp = func.FunctionApp()\n\n"
           "@app.{}(arg_name='x')\ndef run(x): pass\n")
TO_VM = answer("vm:Standard_D8as_v5", "migrate")


def test_a_function_app_is_kept():
    result, llm, asked = review(function_app(), KEEP)
    assert result.outcome == "keep" and result.chosen.target == "Flex Consumption, 2048 MB"
    assert "Function app" in llm.seen[0][0].content and asked == []


def test_a_function_app_gets_another_memory_size():
    result, _, asked = review(function_app(), answer("memory:512"))
    assert result.outcome == "modify" and result.files == FOUND
    assert asked == ["resize Flex Consumption, 2048 MB to Flex Consumption, 512 MB"]


def test_a_function_app_moves_to_a_vm(repo):
    repo({"function_app.py": TRIGGER.format("route")})
    result, llm, asked = review(function_app(repo_path=repo.path), TO_VM)
    assert result.outcome == "migrate" and result.chosen.target == "Standard_D8as_v5"
    assert asked == ["move from Azure Functions to a VM"] and result.files == FOUND
    assert len(llm.seen) == 1 and result.move is None and not result.code_checked


@pytest.mark.parametrize("trigger, why", [
    (None, "the code was not given"), ("queue_trigger", "started by a queue trigger")])
def test_a_function_app_stays_when_a_vm_cannot_start_it(repo, trigger, why):
    changes = {}
    if trigger:
        repo({"function_app.py": TRIGGER.format(trigger)})
        changes = {"repo_path": repo.path}
    result, llm, _ = review(function_app(**changes), TO_VM, KEEP)
    [option] = [o for o in result.options if o.id == "vm:Standard_D8as_v5"]
    assert result.outcome == "keep" and not option.fits and why in option.problems[0]
    assert "does not fit" in llm.seen[1][-1].content


def test_a_trigger_scan_that_fails_leaves_the_other_options():
    deps, _, _ = make(answer("memory:512"))
    deps = replace(deps, scan_triggers=broken_part)
    [result] = review_all([function_app(repo_path="/somewhere")], deps).results
    [option] = [o for o in result.options if o.id == "vm:Standard_D8as_v5"]
    assert result.outcome == "modify" and "could not be checked" in option.problems[0]


def test_a_function_app_without_a_price_needs_a_person_and_says_why():
    def none(region, currency):
        raise NoPrice(f"No price for Flex Consumption in {region}")

    deps, llm, _ = make()
    [result] = review_all([function_app()], replace(deps, function_prices=none)).results
    assert result.outcome == "needs_review" and llm.seen == []
    assert result.problems == ["No price for Flex Consumption in eastus"]


def test_the_report_agrees_with_the_total_of_every_kind_of_change(repo, tmp_path):
    deps, _, _ = make(GOOD, answer("shutdown", "shutdown"), MOVE, CLEAR, TO_VM, KEEP,
                      BAD, BAD, BAD)
    movable(repo)
    repo({"api/function_app.py": TRIGGER.format("route")})
    run = review_all([
        vm(id="a"), vm(id="b", cpu=0.4, cpu_max=0.5, network=1), movable(repo, id="c"),
        function_app(id="d", repo_path=repo.path, app_path="api"), vm(id="e"), vm(id="f")],
        deps)
    assert [r.outcome for r in run.results] == [
        "modify", "shutdown", "migrate", "migrate", "keep", "needs_review"]
    assert run.monthly_saving == round(70.08 + 140.16 + 107.64 + 156.25, 2)
    write_pdf(run, tmp_path / "report.pdf")         # refuses a total that is not the sum
