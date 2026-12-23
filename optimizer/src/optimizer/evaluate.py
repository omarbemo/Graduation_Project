"""Reviews the example resources and counts the decisions that match the expected ones.

One resource is reviewed at a time, so that each gets its own time and its line is
printed before the next one starts.
"""
import json
import time
from pathlib import Path

from optimizer.graph import Deps, review_all
from optimizer.models import ReviewItem, ReviewResult, RunResult

# Beside `src/`, so only a checkout of the repository has it.
EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def load_examples() -> tuple[Path, dict]:
    """The path of the example input, and the expected answers by resource name."""
    resources, answers = EXAMPLES / "resources.json", EXAMPLES / "expected.json"
    if not resources.is_file():
        raise ValueError(f"there are no examples in {EXAMPLES}; `evaluate` works "
                         "only in a checkout of the repository")
    try:
        expected = json.loads(answers.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read {answers.name}: {error}") from error
    if not isinstance(expected, dict):
        raise ValueError(f"{answers.name} must be one object, by resource name")
    return resources, expected


def check_names(items: list[ReviewItem], expected: dict) -> None:
    """Every resource needs an answer and every answer a resource, or counts mislead."""
    names = [item.name for item in items]
    wrong = [f"no expected answer for {name}" for name in names if name not in expected]
    wrong += [f"no resource for {name}" for name in expected if name not in names]
    wrong += [f"two resources named {name}" for name in sorted(set(names))
              if names.count(name) > 1]
    wrong += [f'{name} needs "outcome" and "options"' for name, answer in expected.items()
              if not (isinstance(answer, dict) and {"outcome", "options"} <= answer.keys())]
    if wrong:
        raise ValueError(f"the examples do not line up: {', '.join(wrong)}")


def score(run: RunResult, expected: dict) -> list[tuple[str, bool, str]]:
    """(name, matched, what happened) for each result of the run."""
    rows = []
    for result in run.results:
        answer = expected[result.item.name]
        outcomes = answer["outcome"]            # one, or a list when several are right
        outcomes = [outcomes] if isinstance(outcomes, str) else outcomes
        allowed = answer["options"]             # None: any option of a right outcome
        matched = result.outcome in outcomes and (
            allowed is None or (result.chosen is not None and result.chosen.id in allowed))
        rows.append((result.item.name, matched, _happened(result)))
    return rows


def _happened(result: ReviewResult) -> str:
    if result.chosen and result.chosen.action != "keep":
        return f"{result.outcome} {result.chosen.id}"
    if result.outcome == "needs_review":
        return f"{result.outcome} ({' '.join(result.problems)})"
    return result.outcome


def measure(items: list[ReviewItem], expected: dict, deps: Deps, runs: int) -> RunResult:
    """Prints a line per resource and a total per run; returns the last run."""
    width = max(len(item.name) for item in items)
    for number in range(1, runs + 1):
        results, matches, calls, seconds = [], 0, 0, 0.0
        for item in items:
            started = time.perf_counter()
            one = review_all([item], deps)
            took = time.perf_counter() - started
            [(name, matched, happened)] = score(one, expected)
            [result] = one.results
            # Flushed, so that a log keeps what is done even if the run is stopped.
            print(f"run {number}: {name:<{width}}  {'matched' if matched else 'MISSED '}  "
                  f"calls {result.calls}  {took:6.1f} s  {happened}", flush=True)
            results.append((one, result))
            matches += matched
            calls += result.calls
            seconds += took
        print(f"run {number} total: {matches} of {len(items)} matched, "
              f"{calls} calls, {seconds:.1f} s", flush=True)
    last = results[-1][0]
    return last.model_copy(update={
        "results": [result for _, result in results],
        "monthly_saving": round(sum(one.monthly_saving for one, _ in results), 2)})
