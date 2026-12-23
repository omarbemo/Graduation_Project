import json

import pytest

from builders import VM_ID, good_metrics, metric, vm_payload, window
from optimizer.inputs import load_request
from optimizer.sizes import VmSize, vm_sizes

GIB = 2**30


@pytest.fixture
def write(tmp_path):
    def save(payload):
        path = tmp_path / "request.json"
        path.write_text(payload if isinstance(payload, str) else json.dumps(payload),
                        encoding="utf-8")
        return path

    return save


@pytest.fixture
def read(write):
    """Load a payload and return its only item."""
    def load(payload):
        [item] = load_request(write(payload))
        return item

    return load


def with_metrics(*metrics, hours=168, **changes):
    payload = vm_payload(**changes)
    payload["metrics"] = [window(list(metrics), hours)]
    return payload


CPU = metric("Percentage CPU", p95=18)
MEMORY = metric("Available Memory Percentage", min=74)


def test_size_table():
    sizes = vm_sizes()
    assert len(sizes) == 16
    assert sizes["Standard_D4s_v5"] == VmSize("Standard_D4s_v5", 4, 16, 12500, False)
    assert sizes["Standard_E16s_v5"] == VmSize("Standard_E16s_v5", 16, 128, 12500, False)
    assert sizes["Standard_F2s_v2"] == VmSize("Standard_F2s_v2", 2, 4, 5000, True)


def test_reads_a_vm(read):
    payload = vm_payload()
    vm = read(payload)
    assert (vm.load.cpu_p95, vm.load.memory_p99, vm.monthly_cost) == (18, 26, 140.16)
    assert vm.missing == [] and vm.unsupported is None and vm.notes == []
    assert (vm.vm_size, vm.windows, vm.hours_of_data) == ("Standard_D4s_v5", False, 168)
    assert (vm.user_facing, vm.repo_path, vm.currency) == (None, None, "USD")
    assert vm.load.network_p95_mbps is None
    assert vm.raw == payload["resources"][0]


def test_ids_match_in_any_letter_case(read):
    payload = vm_payload()
    payload["metrics"][0]["azureResourceId"] = VM_ID.upper()
    del payload["metrics"][0]["resourceId"]
    payload["costs"][0]["azureResourceId"] = VM_ID.lower()
    vm = read(payload)
    assert (vm.load.cpu_p95, vm.monthly_cost, vm.missing) == (18, 140.16, [])


def test_type_and_size_match_in_any_letter_case(read):
    vm = read(vm_payload(type="microsoft.compute/virtualmachines", vmSize="standard_d4S_V5"))
    assert vm.unsupported is None
    assert vm.vm_size == "Standard_D4s_v5"


def test_size_can_come_from_the_properties(read):
    assert read(vm_payload(vmSize=None)).vm_size == "Standard_D4s_v5"


def test_three_hours_is_not_enough(read):
    vm = read(with_metrics(metric("Percentage CPU", samples=3, p95=30),
                           metric("Available Memory Percentage", samples=3, min=74), hours=3))
    assert "3 hours of data, at least 7 days needed" in vm.missing[0]
    assert vm.load is None
    assert vm.hours_of_data == 3


@pytest.mark.parametrize("hours, enough", [(167, True), (166, False)])
def test_the_window_limit(read, hours, enough):
    assert (read(with_metrics(CPU, MEMORY, hours=hours)).missing == []) is enough


@pytest.mark.parametrize("short", ["Percentage CPU", "Available Memory Percentage"])
def test_each_required_metric_needs_84_samples(read, short):
    metrics = good_metrics()
    for m in metrics:
        if m["name"] == short:
            m["statistics"]["sampleCount"] = 83
    vm = read(with_metrics(*metrics))
    [reason] = vm.missing
    assert "83" in reason and "at least 84" in reason
    assert vm.load is None


def test_84_samples_are_enough(read):
    vm = read(with_metrics(metric("Percentage CPU", samples=84, p95=18),
                           metric("Available Memory Percentage", samples=84, min=74)))
    assert vm.missing == []


def test_the_longest_window_is_used(read):
    payload = vm_payload()
    short = window([metric("Percentage CPU", p95=99)], hours=3)
    payload["metrics"].insert(0, short)
    payload["metrics"].append(short)
    vm = read(payload)
    assert (vm.load.cpu_p95, vm.hours_of_data) == (18, 168)


def test_no_metrics_at_all(read):
    payload = vm_payload()
    del payload["metrics"]
    vm = read(payload)
    assert vm.load is None and vm.missing


def test_no_memory_metric_is_missing_data(read):
    vm = read(with_metrics(CPU))
    assert vm.missing == ["no memory data"]
    assert vm.load is None


def test_an_unavailable_metric_is_ignored(read):
    vm = read(with_metrics(CPU, {**MEMORY, "available": False}))
    assert vm.missing == ["no memory data"]


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), -1, 101, "18", True, 10**400])
def test_an_unusable_cpu_figure_is_missing_data(read, bad):
    vm = read(with_metrics(metric("Percentage CPU", p95=bad), MEMORY))
    assert vm.missing == ["no CPU data"]
    assert vm.load is None


@pytest.mark.parametrize("statistics", [{}, {"min": float("nan")}, {"min": 101},
                                        {"p1": float("nan"), "min": 74}])
def test_an_unusable_memory_figure_is_missing_data(read, statistics):
    vm = read(with_metrics(CPU, metric("Available Memory Percentage", **statistics)))
    assert vm.missing == ["no memory data"]
    assert vm.load is None


def test_p1_is_preferred_to_min(read):
    vm = read(with_metrics(CPU, metric("Available Memory Percentage", p1=60, min=10)))
    assert vm.load.memory_p99 == 40


def test_free_bytes_are_converted(read):
    vm = read(with_metrics(CPU, metric("Available Memory Bytes", min=4 * GIB)))
    assert vm.load.memory_p99 == 75


def test_more_free_bytes_than_the_vm_has_is_unusable(read):
    vm = read(with_metrics(CPU, metric("Available Memory Bytes", min=17 * GIB)))
    assert vm.missing == ["no memory data"]


def test_memory_percentage_wins_over_bytes(read):
    vm = read(with_metrics(CPU, metric("Available Memory Bytes", min=4 * GIB), MEMORY))
    assert vm.load.memory_p99 == 26


def with_network(read, samples=168, p95=7_500_000_000):
    return read(with_metrics(CPU, MEMORY, metric("Network Out Total", samples, p95=p95)))


@pytest.mark.parametrize("samples", [168, 84])  # gaps must not lower the rate
def test_network_rate(read, samples):
    vm = with_network(read, samples)
    assert round(vm.load.network_p95_mbps, 1) == 16.7
    assert vm.notes == []


def test_network_samples_far_apart_are_hourly_ones_with_gaps(read):
    payload = with_metrics(CPU, MEMORY, metric("Network Out Total", 120, p95=7_500_000_000))
    payload["metrics"][0]["window"]["from"] = "2026-11-08T00:00:00.000Z"        # 30 days
    assert round(read(payload).load.network_p95_mbps, 1) == 16.7


def test_network_rate_with_a_5_minute_interval(read):
    vm = with_network(read, samples=2016, p95=625_000_000)
    assert round(vm.load.network_p95_mbps, 1) == 16.7


@pytest.mark.parametrize("end", ["2026-12-07T23:00:00.000Z",     # 167 hours, first to last sample
                                 "2026-12-07T23:59:55.000Z"])    # 5 seconds short of 168
def test_a_slightly_short_window_does_not_double_the_rate(read, end):
    payload = with_metrics(CPU, MEMORY, metric("Network Out Total", p95=7_500_000_000))
    payload["metrics"][0]["window"]["to"] = end
    assert round(read(payload).load.network_p95_mbps, 1) == 16.7


@pytest.mark.parametrize("samples, p95, why", [
    (83, 100, "only 83 samples, at least 84 needed"),
    (0, 100, "only 0 samples"),
    (None, 100, "no usable figure"),
    (168, float("nan"), "no usable figure"),
    (168, -5, "no usable figure"),
    (168, 1e308, "no usable figure"),
    (168, 10**308, "no usable figure"),
    (168 * 60 + 2, 100, "less than a minute apart")])
def test_an_unusable_network_figure_is_noted(read, samples, p95, why):
    vm = with_network(read, samples, p95)
    assert vm.load.network_p95_mbps is None and vm.missing == []
    [note] = vm.notes
    assert note.startswith("network not checked") and why in note


def test_samples_one_minute_apart_are_usable(read):
    vm = with_network(read, samples=168 * 60 + 1, p95=125_000_000)
    assert round(vm.load.network_p95_mbps, 1) == 16.7


def test_no_network_metric_needs_no_note(read):
    vm = read(vm_payload())
    assert vm.load.network_p95_mbps is None and vm.notes == []


@pytest.mark.parametrize("cost", [0, None, float("nan")])
def test_zero_bill_means_no_bill(read, cost):
    payload = vm_payload()
    payload["costs"][0]["monthlyCost"] = cost
    assert read(payload).monthly_cost is None


def test_no_costs_means_no_bill(read):
    payload = vm_payload()
    del payload["costs"]
    vm = read(payload)
    assert (vm.monthly_cost, vm.currency) == (None, "USD")


def test_data_for_other_resources_is_ignored(read):
    payload = vm_payload()
    other = VM_ID.replace("web-vm-01", "other-vm")
    payload["metrics"].append({**window([metric("Percentage CPU", p95=99)], hours=300),
                               "resourceId": "vm-9", "azureResourceId": other})
    payload["costs"] += [{"azureResourceId": other, "monthlyCost": -1, "currency": "EUR"}] * 2
    vm = read(payload)
    assert (vm.load.cpu_p95, vm.monthly_cost, vm.currency) == (18, 140.16, "USD")


def test_a_resource_without_a_bill_uses_the_files_currency(write):
    payload = vm_payload()
    payload["costs"][0]["currency"] = "eur"
    payload["resources"].append({**payload["resources"][0], "id": "vm-2",
                                 "azureResourceId": VM_ID + "-2"})
    assert [vm.currency for vm in load_request(write(payload))] == ["EUR", "EUR"]


@pytest.mark.parametrize("change, words", [
    ({"type": "Microsoft.Web/sites"}, "virtual machines and Function apps"),
    ({"vmSize": "Standard_D2s_v3", "properties": {}}, "Standard_D2s_v3"),
    ({"vmSize": "Standard_D2s_v5"}, "disagree"),
    ({"vmSize": None, "properties": None}, "size"),
    ({"deletedAt": "2026-12-01T00:00:00Z"}, "deleted")])
def test_unsupported_is_reported_not_raised(read, change, words):
    vm = read(vm_payload(**change))
    assert words in vm.unsupported
    assert vm.load is None and vm.missing == []


def test_an_unsupported_resource_does_not_stop_the_others(write):
    payload = vm_payload()
    app = {"id": "app-1", "azureResourceId": VM_ID + "-app", "name": "app",
           "type": "Microsoft.Web/sites", "region": "eastus"}
    payload["resources"].insert(0, app)
    first, second = load_request(write(payload))
    assert first.unsupported and first.vm_size is None
    assert second.unsupported is None and second.load.cpu_p95 == 18


def test_a_missing_os_is_linux_with_a_note(read):
    vm = read(vm_payload(properties={}))
    assert vm.windows is False
    assert "Linux" in vm.notes[0]


@pytest.mark.parametrize("properties, windows, own_license", [
    ({"osType": "Windows"}, True, False),
    ({"storageProfile": {"osDisk": {"osType": "windows"}}}, True, False),
    ({"osType": "Windows", "licenseType": "Windows_Server"}, True, True),
    ({"osType": "Linux"}, False, False),
    ({"osType": "Linux", "licenseType": "Windows_Server"}, False, False)])
def test_operating_system(read, properties, windows, own_license):
    vm = read(vm_payload(properties=properties))
    assert (vm.windows, vm.own_windows_license) == (windows, own_license)
    assert ("Windows with its own licence, priced as Linux" in vm.notes) is own_license


@pytest.mark.parametrize("value, expected", [(True, True), (False, False), ("false", None)])
def test_user_facing(read, value, expected):
    assert read(vm_payload(userFacing=value)).user_facing is expected


def test_repo_path_is_relative_to_the_input_file(read, tmp_path):
    assert read(vm_payload(repoPath="repos/web")).repo_path == tmp_path / "repos" / "web"
    elsewhere = tmp_path.parent / "elsewhere"
    assert read(vm_payload(repoPath=str(elsewhere))).repo_path == elsewhere


@pytest.mark.parametrize("field", ["id", "azureResourceId", "name", "type", "region"])
def test_a_missing_field_is_named(write, field):
    payload = vm_payload()
    del payload["resources"][0][field]
    with pytest.raises(ValueError, match=f"'{field}'") as error:
        load_request(write(payload))
    assert ("vm-1" if field == "name" else "web-vm-01") in str(error.value)


def duplicate_id(p):
    p["resources"].append({**p["resources"][0], "id": "VM-1", "azureResourceId": "/other"})


def duplicate_azure_id(p):
    p["resources"].append({**p["resources"][0], "id": "vm-2",
                           "azureResourceId": VM_ID.upper()})


def negative_cost(p):
    p["costs"][0]["monthlyCost"] = -1


def two_cost_rows(p):
    p["costs"].append({**p["costs"][0], "azureResourceId": VM_ID.upper()})


def mixed_currency(p):
    p["resources"].append({**p["resources"][0], "id": "vm-2", "azureResourceId": VM_ID + "-2"})
    p["costs"].append({"azureResourceId": VM_ID + "-2", "monthlyCost": 5, "currency": "EUR"})


@pytest.mark.parametrize("break_it, words", [
    (duplicate_id, "duplicate resource ID"),
    (duplicate_azure_id, "duplicate resource ID"),
    (negative_cost, "negative cost"),
    (two_cost_rows, "two cost rows"),
    (mixed_currency, "mixed currencies"),
    (lambda p: p.pop("resources"), "'resources' list"),
    (lambda p: p.update(metrics={}), "'metrics'"),
    (lambda p: p.update(costs=[3]), "'costs'")])
def test_bad_files_are_named(write, break_it, words):
    payload = vm_payload()
    break_it(payload)
    with pytest.raises(ValueError, match=words):
        load_request(write(payload))


@pytest.mark.parametrize("text", ["not json", "[]"])
def test_a_file_that_is_not_a_request(write, text):
    with pytest.raises(ValueError, match="request.json"):
        load_request(write(text))


def test_a_file_that_is_not_there(tmp_path):
    with pytest.raises(ValueError, match="nowhere.json"):
        load_request(tmp_path / "nowhere.json")


def test_values_of_the_wrong_kind_do_not_crash(read):
    assert "size" in read(vm_payload(vmSize=["x"], properties={})).unsupported
    assert read(with_metrics({"name": ["x"]}, CPU, MEMORY)).missing == []


@pytest.mark.parametrize("region", [" ", "\t\n"])
def test_a_region_of_white_space_is_a_missing_field(write, region):
    with pytest.raises(ValueError, match="web-vm-01: missing field 'region'"):
        load_request(write(vm_payload(region=region)))


def test_reads_the_average_and_the_highest_cpu(read):
    cpu = metric("Percentage CPU", avg=4, p95=18, max=30)
    load = read(with_metrics(cpu, MEMORY)).load
    assert (load.cpu_avg, load.cpu_max) == (4, 30)


@pytest.mark.parametrize("statistics", [
    dict(avg=20, max=10),           # the average above the maximum
    dict(avg=4, max=101),
    dict(avg=-1, max=30),
    dict(avg=4, max=17),            # P95 above the maximum
    dict(avg=4),
    dict(max=30),
])
def test_average_and_highest_cpu_that_cannot_be_trusted_are_left_out(read, statistics):
    vm = read(with_metrics(metric("Percentage CPU", p95=18, **statistics), MEMORY))
    assert (vm.load.cpu_avg, vm.load.cpu_max) == (None, None)
    assert vm.missing == [] and vm.load.cpu_p95 == 18


@pytest.mark.parametrize("region", ["East US", "EastUS", "EASTUS", " east\tus "])
def test_the_region_is_read_as_the_price_service_writes_it(read, region):
    assert read(vm_payload(region=region)).region == "eastus"


def dated(cpu, start, end):
    """An entry whose window is given as it stands."""
    entry = window([metric("Percentage CPU", p95=cpu), MEMORY])
    entry["window"] = {"from": start, "to": end}
    return entry


OLDER = dated(11, "2026-11-01T00:00:00Z", "2026-11-08T00:00:00Z")
NEWER = dated(22, "2026-12-07T00:00:00Z", "2026-12-14T00:00:00Z")


@pytest.mark.parametrize("entries", [[OLDER, NEWER], [NEWER, OLDER]],
                         ids=["older first", "newer first"])
def test_of_two_windows_of_equal_length_the_newer_one_wins(read, entries):
    payload = vm_payload()
    payload["metrics"] = entries
    assert read(payload).load.cpu_p95 == 22


def test_a_window_without_a_time_zone_can_be_compared(read):
    payload = vm_payload()
    payload["metrics"] = [dated(11, "2026-11-01T00:00:00", "2026-11-08T00:00:00"), NEWER]
    assert read(payload).load.cpu_p95 == 22


@pytest.mark.parametrize("bad", [("soon", "later"),
                                 ("2026-12-20T00:00:00Z", "2026-12-19T00:00:00Z")])
def test_a_window_that_cannot_be_read_never_wins(read, bad):
    payload = vm_payload()
    payload["metrics"] = [dated(99, *bad),
                          dated(18, "2026-12-07T00:00:00Z", "2026-12-07T00:00:00Z")]
    item = read(payload)
    assert str(item.first_day) == "2026-12-07"


def test_the_days_of_the_used_window_are_kept(read):
    payload = vm_payload()
    payload["metrics"] = [OLDER, NEWER]
    item = read(payload)
    assert (str(item.first_day), str(item.last_day)) == ("2026-12-07", "2026-12-14")


def test_without_a_window_there_are_no_days(read):
    payload = vm_payload()
    del payload["metrics"]
    item = read(payload)
    assert (item.first_day, item.last_day) == (None, None)


def test_reads_where_the_app_is_and_who_may_call_it(read):
    plain = read(vm_payload())
    assert (plain.app_path, plain.functions_auth) == (None, "function")
    item = read(vm_payload(appPath="backend/app/main.py", functionsAuth="anonymous"))
    assert (item.app_path, item.functions_auth) == ("backend/app/main.py", "anonymous")
    assert read(vm_payload(functionsAuth=None, appPath="")).functions_auth == "function"


@pytest.mark.parametrize("auth", ["Anonymous", "admin", "", True, ["anonymous"]])
def test_a_functions_auth_that_must_be_guessed_stops_the_run(read, auth):
    with pytest.raises(ValueError, match="web-vm-01.*functionsAuth"):
        read(vm_payload(functionsAuth=auth))
