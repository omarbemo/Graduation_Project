"""Scoring the examples, and the measurement loop with a scripted model."""
import json
from dataclasses import replace
from datetime import datetime, timezone
from itertools import count

import pytest

import optimizer.evaluate as evaluate
from builders import FAILS, vm
from optimizer.calculator import vm_options
from optimizer.code_scan import scan_app, scan_triggers
from optimizer.function_options import function_options
from optimizer.inputs import load_request
from optimizer.models import Option, ReviewResult, RunResult
from optimizer.prices import FunctionPrices
from test_graph import BAD, GOOD, KEEP, make


def option(target="Standard_D2s_v5", action="modify"):
    identifier = "keep" if action == "keep" else f"resize:{target}"
    return Option(id=identifier, action=action, target=target, vcpus=2, memory_gib=8,
                  monthly_cost=70, saving=70, expected={}, limits={}, fits=True)


def result(name, outcome, chosen=None, **fields):
    return ReviewResult(item=vm(name=name), outcome=outcome, chosen=chosen, **fields)


def run_of(*results):
    return RunResult(created_at=datetime.now(timezone.utc), currency="USD",
                     results=list(results), monthly_saving=0)


def scored(one, outcome, options=None):
    [(name, matched, happened)] = evaluate.score(
        run_of(one), {one.item.name: {"outcome": outcome, "options": options}})
    assert name == one.item.name
    return matched, happened


# --- score ---

def test_a_right_outcome_with_a_wrong_option_is_not_matched():
    one = result("a", "modify", option("Standard_E2s_v5"))
    assert scored(one, "modify", ["resize:Standard_D2s_v5"]) == (
        False, "modify resize:Standard_E2s_v5")


def test_one_of_the_allowed_options_is_matched():
    one = result("a", "modify", option())
    assert scored(one, "modify", ["resize:Standard_D4s_v5", "resize:Standard_D2s_v5"]) == (
        True, "modify resize:Standard_D2s_v5")


def test_no_options_allows_any_option():
    one = result("a", "modify", option("Standard_E2s_v5"))
    assert scored(one, "modify") == (True, "modify resize:Standard_E2s_v5")


def test_a_wrong_outcome_is_not_matched_whatever_the_options():
    one = result("a", "keep", option("Standard_D4s_v5", action="keep"))
    assert scored(one, "modify") == (False, "keep")


@pytest.mark.parametrize("outcome, matched", [
    ("keep", True), ("modify", True), ("shutdown", False)])
def test_one_of_several_outcomes_is_matched(outcome, matched):
    one = result("a", outcome, option(action="keep" if outcome == "keep" else outcome))
    assert scored(one, ["keep", "modify"])[0] == matched


def test_an_outcome_without_a_choice():
    one = result("a", "insufficient_data", problems=["no memory data"])
    assert scored(one, "insufficient_data") == (True, "insufficient_data")


def test_a_result_for_a_person_says_why():
    one = result("a", "needs_review", problems=["It gave up.", "no JSON"])
    assert scored(one, "keep") == (False, "needs_review (It gave up. no JSON)")


@pytest.mark.parametrize("names, said", [
    (["web-vm-01", "other-vm"], "no expected answer for other-vm"),
    ([], "no resource for web-vm-01")])
def test_names_that_do_not_line_up(names, said):
    with pytest.raises(ValueError, match=said):
        evaluate.check_names([vm(name=name) for name in names],
                             {"web-vm-01": {"outcome": "keep", "options": None}})


@pytest.mark.parametrize("answer", [
    None, "keep", {}, {"outcome": "keep"}, {"options": None}])
def test_an_answer_without_an_outcome_or_options(answer):
    with pytest.raises(ValueError, match='web-vm-01 needs "outcome" and "options"'):
        evaluate.check_names([vm()], {"web-vm-01": answer})


# --- the measurement ---

EXPECTED = {"first": {"outcome": "modify", "options": None},
            "second": {"outcome": "modify", "options": None}}


def items():
    return [vm(name="first"), vm(name="second", id="vm-2")]


@pytest.fixture
def clock(monkeypatch):
    """Each look at the clock is 10 seconds after the one before."""
    ticks = count(0, 10)
    monkeypatch.setattr(evaluate.time, "perf_counter", lambda: next(ticks))


def test_one_line_per_resource_and_run_and_one_total(clock, capsys):
    deps, llm, _ = make(GOOD, KEEP, BAD, GOOD, GOOD)
    last = evaluate.measure(items(), EXPECTED, deps, runs=2)
    assert [line.split() for line in capsys.readouterr().out.splitlines()] == [
        "run 1: first matched calls 1 10.0 s modify resize:Standard_D2s_v5".split(),
        "run 1: second MISSED calls 1 10.0 s keep".split(),
        "run 1 total: 1 of 2 matched, 2 calls, 20.0 s".split(),
        "run 2: first matched calls 2 10.0 s modify resize:Standard_D2s_v5".split(),
        "run 2: second matched calls 1 10.0 s modify resize:Standard_D2s_v5".split(),
        "run 2 total: 2 of 2 matched, 3 calls, 20.0 s".split()]
    assert [r.outcome for r in last.results] == ["modify", "modify"]
    assert len(llm.seen) == 5


def test_the_last_run_is_returned_with_its_own_saving():
    deps, _, _ = make(GOOD, GOOD, GOOD, KEEP)
    last = evaluate.measure(items(), EXPECTED, deps, runs=2)
    assert [r.outcome for r in last.results] == ["modify", "keep"]
    assert last.monthly_saving == 70.08 and last.currency == "USD"


def test_each_line_is_printed_before_the_next_review(capsys):
    """So that a run that is stopped half way keeps what it has finished."""
    deps, _, _ = make(GOOD)
    seen = []

    def search(item, options):
        seen.append(capsys.readouterr().out)
        return deps.search(item, options)

    evaluate.measure(items(), EXPECTED, replace(deps, search=search), runs=1)
    assert seen[0] == "" and "first" in seen[1]


def test_a_failed_call_is_counted():
    deps, _, _ = make(FAILS, GOOD, GOOD)
    last = evaluate.measure(items(), EXPECTED, deps, runs=1)
    assert [r.calls for r in last.results] == [2, 1]


# --- what a rule without a model would get ---

FUNCTIONS = FunctionPrices(gb_second=.000026, execution=.0000004)     # also written in


def rule(item) -> ReviewResult:
    """"The cheapest option without problems, or keep". Code alone handles short data."""
    if item.missing:
        return ReviewResult(item=item, outcome="insufficient_data")
    if item.kind == "function_app":
        triggers = scan_triggers(item.repo_path) if item.repo_path else None
        options = function_options(item, written_prices, FUNCTIONS, triggers)
    else:
        scan = scan_app(item.repo_path, item.app_path) if item.repo_path else None
        options = vm_options(item, written_prices, scan, FUNCTIONS)
    fitting = [o for o in options if o.action != "keep" and not o.problems]
    chosen = min(fitting, key=lambda o: o.monthly_cost, default=options[0])
    return ReviewResult(item=item, outcome=chosen.action, options=options, chosen=chosen)


def written_prices(size, region, windows, currency):
    """Written in: close to East US Linux list prices. The test needs only their order."""
    per_two_vcpus = {"D": .096, "D_as": .086, "E": .126, "F": .0846}
    name = size.removeprefix("Standard_")
    family = "D_as" if "as_v5" in name else name[0]
    vcpus = int("".join(filter(str.isdigit, name.split("_")[0])))
    return per_two_vcpus[family] * vcpus / 2


def test_a_rule_without_a_model_misses_only_what_a_tag_explains():
    path, expected = evaluate.load_examples()
    found = load_request(path)
    evaluate.check_names(found, expected)
    rows = evaluate.score(run_of(*(rule(item) for item in found)), expected)
    assert [name for name, matched, _ in rows if not matched] == ["billing-vm-07", "docs-vm-09"]
    assert len(rows) == 14


def test_missing_examples_are_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(evaluate, "EXAMPLES", tmp_path / "nowhere")
    with pytest.raises(ValueError, match="only in a checkout"):
        evaluate.load_examples()


@pytest.mark.parametrize("text", [None, "{", "[]"])
def test_unusable_expected_answers_are_reported(tmp_path, monkeypatch, text):
    (tmp_path / "resources.json").write_text(json.dumps({"resources": []}))
    if text is not None:
        (tmp_path / "expected.json").write_text(text)
    monkeypatch.setattr(evaluate, "EXAMPLES", tmp_path)
    with pytest.raises(ValueError, match="expected.json"):
        evaluate.load_examples()
