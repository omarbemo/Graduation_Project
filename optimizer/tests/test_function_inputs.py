import json

import pytest

from builders import (GB_HOUR, function_app, function_metrics, function_payload, metric,
                      vm_payload)
from optimizer.function_inputs import is_function_app
from optimizer.graph import review_all
from optimizer.inputs import load_request

COUNT, UNITS, MEMORY = "execution count", "execution units", "memory in use"


@pytest.fixture
def read(tmp_path):
    """Load a payload and return its only item."""
    def load(payload):
        path = tmp_path / "request.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        [item] = load_request(path)
        return item

    return load


def test_reads_a_function_app(read):
    app = read(function_payload(function_metrics(count=1000, units=6 * GB_HOUR)))
    assert (app.kind, app.vm_size, app.instance_memory_mb) == ("function_app", None, 2048)
    assert app.unsupported is None and app.missing == [] and app.notes == []
    assert app.load is None and app.monthly_cost == 100
    load = app.function_load
    # 730 hourly samples in a month.
    assert (load.executions_month, load.gb_seconds_month) == (730_000, 15_768_000)
    assert (load.busy_gb, load.memory_mb) == (6, 200)


def test_the_monthly_figures_use_the_average_and_busy_gb_the_p95(read):
    metrics = [metric("OnDemandFunctionExecutionCount", avg=10, p95=1),
               metric("OnDemandFunctionExecutionUnits", avg=GB_HOUR, p95=3 * GB_HOUR)]
    load = read(function_payload(metrics)).function_load
    assert (load.executions_month, load.gb_seconds_month, load.busy_gb) == (
        7300, 2_628_000, 3)


def hourly_totals(samples):
    return [metric("OnDemandFunctionExecutionCount", samples=samples, avg=1000, p95=1000),
            metric("OnDemandFunctionExecutionUnits", samples=samples, avg=6 * GB_HOUR,
                   p95=6 * GB_HOUR)]


GAPS = "some hours have no figures, so the monthly load may be higher than shown"


def test_the_monthly_load_is_only_what_was_measured(read):
    app = read(function_payload(hourly_totals(120)))
    load = app.function_load
    assert load.executions_month == pytest.approx(730_000 * 120 / 168)
    assert load.gb_seconds_month == pytest.approx(15_768_000 * 120 / 168)
    assert load.busy_gb == 6                    # the shorter interval is the safe side
    assert GAPS in app.notes and app.notes.count(GAPS) == 1


def test_one_sample_more_than_the_window_does_not_double_the_load(read):
    payload = function_payload(hourly_totals(169))
    payload["metrics"][0]["window"]["to"] = "2026-12-07T23:00:00Z"      # 167 hours
    load = read(payload).function_load
    assert load.executions_month == pytest.approx(730_000 * 169 / 167)
    assert load.gb_seconds_month == pytest.approx(15_768_000 * 169 / 167)


@pytest.mark.parametrize("samples, noted", [(168, False), (160, False), (159, True)])
def test_a_note_when_more_than_5_percent_of_the_samples_are_missing(read, samples, noted):
    metrics = [*hourly_totals(samples), metric("MemoryWorkingSet", max=200 * 2**20)]
    assert read(function_payload(metrics)).notes == ([GAPS] if noted else [])


@pytest.mark.parametrize("type_, kind, expected", [
    ("Microsoft.Web/sites", "functionapp", True),
    ("microsoft.web/sites", "FunctionApp,linux", True),
    ("Microsoft.Web/sites", "app,linux", False),
    ("Microsoft.Web/sites", None, False),
    ("Microsoft.Web/serverfarms", "functionapp", False)])
def test_what_counts_as_a_function_app(type_, kind, expected):
    assert is_function_app({"type": type_, "kind": kind}) is expected


def test_the_kind_may_be_among_the_properties(read):
    properties = {"kind": "functionapp", "plan": "flexconsumption", "instanceMemoryMB": 512}
    app = read(function_payload(kind=None, properties=properties))
    assert (app.kind, app.unsupported, app.instance_memory_mb) == ("function_app", None, 512)


def test_the_plan_may_be_beside_the_properties(read):
    app = read(function_payload(plan="FlexConsumption",
                                properties={"instanceMemoryMB": 4096}))
    assert app.unsupported is None


@pytest.mark.parametrize("properties, words", [
    ({"plan": "Consumption", "instanceMemoryMB": 2048}, "observed memory"),
    ({"plan": "Y1", "instanceMemoryMB": 2048}, "observed memory"),
    ({"plan": "ElasticPremium", "instanceMemoryMB": 2048}, "not ElasticPremium"),
    ({"instanceMemoryMB": 2048}, "plan is not given"),
    ({"plan": "FlexConsumption", "instanceMemoryMB": 1024}, "512, 2048 or 4096"),
    ({"plan": "FlexConsumption", "instanceMemoryMB": [512]}, "512, 2048 or 4096"),
    ({"plan": "FlexConsumption"}, "512, 2048 or 4096")])
def test_an_unsupported_app_says_why(read, properties, words):
    app = read(function_payload(properties=properties))
    assert words in app.unsupported
    assert app.function_load is None and app.missing == []


def test_a_deleted_app_is_unsupported(read):
    assert "deleted" in read(function_payload(deletedAt="2026-12-01")).unsupported


@pytest.mark.parametrize("statistics, words", [
    ({"avg": 1, "p95": 1, "samples": None}, "no {} data"),
    ({"p95": 1}, "no {} data"),
    ({"avg": 1}, "no {} data"),
    ({"avg": -1, "p95": 1}, "no {} data"),
    ({"avg": 1e308, "p95": 1e308}, "no {} data"),
    ({"avg": 1, "p95": 1, "samples": 83}, "only 83 {} samples, at least 84 needed"),
    ({"avg": 1, "p95": 1, "samples": 100_000}, "{} samples are less than a minute apart")])
@pytest.mark.parametrize("index, label", [(0, COUNT), (1, UNITS)])
def test_a_figure_that_cannot_be_used_is_missing(read, statistics, words, index, label):
    metrics = function_metrics()
    metrics[index] = metric(metrics[index]["name"], **statistics)
    app = read(function_payload(metrics))
    assert app.missing == [words.format(label)]
    assert app.function_load is None


def test_too_short_a_window_is_missing(read):
    payload = function_payload()
    payload["metrics"][0]["window"]["to"] = "2026-12-02T00:00:00Z"
    app = read(payload)
    assert app.missing[0] == "24 hours of data, at least 7 days needed"
    assert app.function_load is None


def test_a_window_that_gives_no_interval_is_missing(read):
    payload = function_payload()
    del payload["metrics"][0]["window"]
    app = read(payload)
    assert f"{COUNT} samples are less than a minute apart" in app.missing


@pytest.mark.parametrize("memory", [
    None, {}, {"max": 0}, {"max": "1"}, {"max": (2048 + 272) * 2**20 + 1}])
def test_unusable_memory_is_unknown_with_a_note(read, memory):
    metrics = function_metrics()[:2]
    if memory is not None:
        metrics.append(metric("MemoryWorkingSet", **memory))
    app = read(function_payload(metrics))
    assert app.function_load.memory_mb is None and app.missing == []
    assert app.notes == [f"{MEMORY} not known: no usable figure"]


def test_the_platforms_extra_memory_is_accepted(read):
    app = read(function_payload(function_metrics(memory=(2048 + 272) * 2**20)))
    assert app.function_load.memory_mb == 2320


def test_a_bad_app_does_not_stop_the_others(tmp_path):
    payload, other = function_payload([]), vm_payload()
    for key in ("resources", "metrics", "costs"):
        payload[key] += other[key]
    path = tmp_path / "request.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    app, vm = load_request(path)
    assert app.missing == [f"no {COUNT} data", f"no {UNITS} data"]
    assert vm.kind == "vm" and vm.load.cpu_p95 == 18


def test_the_graph_does_not_review_function_apps_yet():
    # No step is given anything to work with: none of them may be reached.
    [result] = review_all([function_app()], deps=None).results
    assert result.outcome == "needs_review"
    assert result.problems == ["Function apps cannot be reviewed yet"]
