import json

import pytest

from builders import GB_HOUR, function_metrics, function_payload, metric, vm_payload
from optimizer.function_inputs import is_function_app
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


def units(read, **statistics):
    """The load of an app whose execution units have these statistics, in GB-hours."""
    totals = {name: value * GB_HOUR for name, value in statistics.items()}
    metrics = function_metrics()
    metrics[1] = metric("OnDemandFunctionExecutionUnits", **totals)
    return read(function_payload(metrics))


def test_the_highest_value_is_the_busiest_hour(read):
    load = units(read, avg=1, p95=3, max=100).function_load
    assert (load.average_gb, load.busy_gb, load.busiest_gb) == (1, 3, 100)


@pytest.mark.parametrize("statistics", [
    dict(avg=1, p95=3), dict(avg=1, p95=3, max=2.9), dict(avg=5, p95=3, max=4),
    dict(avg=1, p95=3, max=-1), dict(avg=1, p95=3, max=float("inf"))],
    ids=["missing", "below p95", "below the average", "negative", "infinite"])
def test_without_a_usable_highest_value_the_busiest_hour_is_not_known(read, statistics):
    app = units(read, **statistics)
    assert app.function_load.busiest_gb is None and app.missing == []


def test_samples_far_apart_are_hourly_ones_with_gaps(read):
    """120 samples in 30 days: idle hours send nothing. Six-hourly ones would make 12 GB
    look like 2 GB."""
    totals = [metric("OnDemandFunctionExecutionCount", samples=120, avg=1000, p95=1000),
              metric("OnDemandFunctionExecutionUnits", samples=120, avg=12 * GB_HOUR,
                     p95=12 * GB_HOUR, max=12 * GB_HOUR)]
    payload = function_payload(totals)
    payload["metrics"][0]["window"] = {"from": "2026-11-01T00:00:00Z",
                                       "to": "2026-12-01T00:00:00Z"}
    app = read(payload)
    assert (app.function_load.busy_gb, app.function_load.busiest_gb) == (12, 12)
    assert GAPS in app.notes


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


ALWAYS_READY = "the app has always-ready instances, which this version cannot price"
NOT_SAID = ("the data does not say whether the app has always-ready instances; if it has, the "
            "figures here do not hold")


def flex(**properties):
    return {"plan": "FlexConsumption", "instanceMemoryMB": 2048, **properties}


def scaling(instances):
    return {"functionAppConfig": {"scaleAndConcurrency": {"alwaysReady": instances}}}


ONE = [{"name": "http", "instanceCount": 1}]


@pytest.mark.parametrize("properties", [
    flex(alwaysReady=ONE), flex(**scaling(ONE)), flex(alwaysReady=[], **scaling(ONE))])
def test_always_ready_instances_in_the_settings_are_not_supported(read, properties):
    app = read(function_payload(properties=properties))
    assert app.unsupported == ALWAYS_READY
    assert app.function_load is None and app.missing == app.notes == []


@pytest.mark.parametrize("name", ["AlwaysReadyFunctionExecutionUnits", "AlwaysReadyUnits"])
@pytest.mark.parametrize("statistics", [dict(avg=.1), dict(max=3), dict(avg=0, max=3)])
def test_always_ready_instances_in_the_metrics_are_not_supported(read, name, statistics):
    metrics = [*function_metrics(), metric("AlwaysReadyFunctionExecutionCount", avg=0),
               metric(name, **statistics)]
    app = read(function_payload(metrics))           # its settings say that there are none
    assert app.unsupported == ALWAYS_READY
    assert app.function_load is None and app.notes == []


@pytest.mark.parametrize("properties, statistics, said", [
    (flex(), None, True),
    (flex(alwaysReady=None), None, True),
    (flex(functionAppConfig="x"), {}, True),
    (flex(), {"avg": -1, "max": "0"}, True),
    (flex(alwaysReady=[]), None, False),
    (flex(**scaling([])), None, False),
    (flex(), {"avg": 0}, False),
    (flex(), {"max": 0}, False)])
def test_a_note_when_nothing_is_said_about_always_ready_instances(read, properties,
                                                                  statistics, said):
    metrics = function_metrics()
    if statistics is not None:
        metrics.append(metric("AlwaysReadyUnits", **statistics))
    app = read(function_payload(metrics, properties=properties))
    assert app.unsupported is None and app.function_load
    assert app.notes == ([NOT_SAID] if said else [])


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
