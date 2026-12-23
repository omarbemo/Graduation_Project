import pytest

from builders import function_app
from optimizer.function_options import function_options
from optimizer.models import Finding
from optimizer.prices import FunctionPrices, NoPrice

PRICES = FunctionPrices(gb_second=0.000026, execution=0.0000004)
HOURLY = {"Standard_D8as_v5": 0.344, "Standard_D8s_v5": 0.384, "Standard_E8s_v5": 0.504,
          "Standard_D16as_v5": 0.5, "Standard_D4as_v5": 0.172}
SIZED = "sized for the busiest hour measured; shorter peaks inside an hour are not seen"
NOT_KNOWN = "the busiest hour is not known: no highest value of the execution units"
UNEVEN = "the load is very uneven: a few hours carry most of it"
QUEUE = Finding(path="function_app.py", line=4, what="a queue trigger")


def hourly(size, region, windows, currency):
    assert not windows
    if size not in HOURLY:
        raise NoPrice(size)
    return HOURLY[size]


def options(item, triggers=()):
    triggers = None if triggers is None else list(triggers)
    return {o.id: o for o in function_options(item, hourly, PRICES, triggers)}


def test_keep_is_the_list_price_without_a_bill():
    keep = options(function_app())["keep"]
    assert (keep.action, keep.target) == ("keep", "Flex Consumption, 2048 MB")
    assert (keep.vcpus, keep.memory_gib, keep.saving) == (1, 2, 0)
    assert keep.monthly_cost == 407.37
    assert (keep.expected, keep.limits) == ({"memory": 9.8}, {"memory": 80})
    assert keep.assumptions == ["list price of this load, not your bill"]
    assert keep.fits and keep.problems == []


def test_keep_uses_the_bill_and_counts_the_executions():
    assert options(function_app(monthly_cost=99))["keep"].monthly_cost == 99
    assert options(function_app(executions=1_250_000))["keep"].monthly_cost == 407.77


def test_keep_without_a_memory_figure():
    keep = options(function_app(memory=None))["keep"]
    assert (keep.expected, keep.limits, keep.problems) == ({}, {}, [])


def test_a_vm_that_carries_the_busy_load():
    found = options(function_app())
    vm = found["vm:Standard_D8as_v5"]
    assert (vm.action, vm.target) == ("migrate", "Standard_D8as_v5")
    assert (vm.vcpus, vm.memory_gib) == (8, 32)
    assert (vm.monthly_cost, vm.saving, vm.best_saving) == (251.12, 156.25, None)
    assert vm.expected == {"cpu": 37.5, "memory": 18.8}
    assert vm.limits == {"cpu": 40, "memory": 60}
    assert vm.fits and vm.problems == []
    assert vm.assumptions == [
        "list price for 730 hours, not your bill",
        SIZED,
        "the disk and IP address of a VM are not included",
        "updates, monitoring and scaling become your job",
        "the code must be changed by hand"]
    # D4as has 75% CPU, above the limit. E8s also fits, but at 367.92 it is the dearest
    # of the four that do, so the cap of three drops it.
    assert [i for i in found if i.startswith("vm:")] == [
        "vm:Standard_D8as_v5", "vm:Standard_D8s_v5", "vm:Standard_D16as_v5"]


def vms(item, triggers=()):
    return {i: o for i, o in options(item, triggers).items() if i.startswith("vm:")}


def test_a_vm_is_sized_for_the_busiest_hour():
    found = vms(function_app(busy_gb=1, busiest_gb=6))
    assert found == vms(function_app(busy_gb=6, busiest_gb=6)) != {}
    # One busy hour a night: 100 GB need about 50 cores, and no size here has them.
    assert vms(function_app(busy_gb=.1, busiest_gb=100)) == {}


def test_a_vm_has_room_for_what_one_instance_uses():
    def memory(item):
        return vms(item)["vm:Standard_D4as_v5"].expected["memory"]

    assert memory(function_app(busy_gb=1.2, memory=200, instance=4096)) == 7.5
    assert memory(function_app(busy_gb=1.2, memory=3900, instance=4096)) == 23.8
    assert memory(function_app(busy_gb=1.2, memory=None, instance=4096)) == 25   # all of it


@pytest.mark.parametrize("load, problems", [
    (dict(busiest_gb=None), [NOT_KNOWN]),
    (dict(average_gb=6.1), [UNEVEN]),
    (dict(average_gb=6.1, busiest_gb=None), [NOT_KNOWN, UNEVEN]),
    (dict(average_gb=6), [])])
def test_a_vm_does_not_fit_a_load_that_is_not_known_well_enough(load, problems):
    vm = vms(function_app(**load))["vm:Standard_D8as_v5"]
    assert vm.problems == problems and vm.fits is (not problems)
    assert vms(function_app(**load), [QUEUE])["vm:Standard_D8as_v5"].problems == [
        "the code: a queue trigger (function_app.py, line 4)", *problems]


def test_without_the_busiest_hour_the_sizes_follow_what_is_known():
    vm = vms(function_app(busy_gb=6, busiest_gb=None))["vm:Standard_D8as_v5"]
    assert vm.expected == {"cpu": 37.5, "memory": 18.8}
    assert SIZED not in vm.assumptions          # it is not, and the problem says so
    # The average is above P95, so at least that much is needed.
    uneven = vms(function_app(busy_gb=.1, average_gb=6, busiest_gb=None))
    assert uneven["vm:Standard_D8as_v5"].expected == {"cpu": 37.5, "memory": 18.8}


def test_keeping_and_the_memory_do_not_need_the_busiest_hour():
    known, unknown = options(function_app()), options(function_app(busiest_gb=None))
    for option_id in ("keep", "memory:512"):
        assert known[option_id] == unknown[option_id] and known[option_id].fits


def test_the_limits_are_higher_when_no_user_waits():
    vm = options(function_app(user_facing=False))["vm:Standard_D4as_v5"]
    assert vm.expected["cpu"] == 75 and vm.limits == {"cpu": 80, "memory": 80}
    assert vm.fits


def test_no_vm_that_costs_more_than_today():
    assert list(options(function_app(monthly_cost=200))) == ["keep", "memory:512"]


def test_a_trigger_stops_the_vm_options():
    vm = options(function_app(), [QUEUE])["vm:Standard_D8as_v5"]
    assert not vm.fits
    assert vm.problems == ["the code: a queue trigger (function_app.py, line 4)"]


def test_without_the_code_the_vm_options_do_not_fit():
    vm = options(function_app(), None)["vm:Standard_D8as_v5"]
    assert not vm.fits
    assert vm.problems == ["the code was not given, so its triggers are not known"]


def test_smaller_memory_is_a_range():
    small = options(function_app())["memory:512"]
    assert (small.action, small.target) == ("modify", "Flex Consumption, 512 MB")
    assert (small.vcpus, small.memory_gib) == (0.25, 0.5)
    assert (small.expected, small.limits) == ({"memory": 39.1}, {"memory": 60})
    assert small.fits
    # Cheap: a quarter of the GB-seconds, less the free ones. 407.37 - 99.89.
    assert (small.monthly_cost, small.saving, small.best_saving) == (407.37, 0, 307.48)


def test_smaller_memory_scales_the_bill():
    small = options(function_app(monthly_cost=100))["memory:512"]
    assert (small.monthly_cost, small.saving, small.best_saving) == (100, 0, 75.48)


def test_memory_that_does_not_fit_the_smaller_size():
    small = options(function_app(memory=400))["memory:512"]
    assert not small.fits
    assert small.problems == ["memory 78.1% is above the 60% limit"]
    assert options(function_app(memory=400, user_facing=False))["memory:512"].fits


def test_unknown_memory_cannot_get_smaller():
    small = options(function_app(memory=None))["memory:512"]
    assert not small.fits and small.problems == ["the memory in use is not known"]
    assert small.expected == {}


def test_every_smaller_size_is_offered_but_only_the_next_larger_one():
    assert [i for i in options(function_app(instance=4096)) if i.startswith("memory")] == [
        "memory:512", "memory:2048"]
    assert [i for i in options(function_app(instance=512, memory=500))
            if i.startswith("memory")] == ["memory:2048"]


def test_larger_memory_only_under_pressure():
    assert "memory:4096" not in options(function_app(memory=1638))     # 80.0%
    large = options(function_app(memory=1843))["memory:4096"]         # 90.0%
    assert (large.action, large.expected, large.limits) == (
        "modify", {"memory": 45}, {"memory": 80})
    assert large.fits
    # Expensive: runs as long as today with twice the memory.
    assert (large.monthly_cost, large.saving, large.best_saving) == (817.34, -409.97, 0)


def test_inside_the_free_amounts_only_keep_is_left():
    item = function_app(gb_seconds=90_000, executions=200_000, busy_gb=0.1)
    assert list(options(item)) == ["keep"]
    assert options(item)["keep"].monthly_cost == 0


def test_larger_memory_when_today_is_free():
    large = options(function_app(gb_seconds=90_000, busy_gb=0.1, memory=1900))["memory:4096"]
    assert (large.monthly_cost, large.saving) == (2.08, -2.08)


@pytest.mark.parametrize("gb_seconds, cost", [
    (90_000, 7.08), (100_500, 7.62), (101_000, 7.62)])
def test_larger_memory_near_the_free_amounts_adds_only_the_extra(gb_seconds, cost):
    item = function_app(gb_seconds=gb_seconds, busy_gb=0.1, memory=1900, monthly_cost=5)
    assert options(item)["memory:4096"].monthly_cost == cost


def test_each_vm_option_has_its_own_problems():
    first, *others = vms(function_app(), [QUEUE]).values()
    assert len(others) == 2
    first.problems.append("only this one")
    assert all(len(o.problems) == 1 for o in others)


def test_a_price_error_that_is_no_missing_price_is_not_hidden():
    def broken(*args):
        raise KeyError("a bug")

    with pytest.raises(KeyError):
        function_options(function_app(), broken, PRICES, [])
