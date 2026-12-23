import pytest

from builders import vm
from optimizer.calculator import is_unused, under_pressure, vm_options
from optimizer.models import AppScan, Finding, VmLoad
from optimizer.prices import FunctionPrices, NoPrice

PRICES = {
    "Standard_D4s_v5": .192, "Standard_D2s_v5": .096, "Standard_D8s_v5": .384,
    "Standard_D4as_v5": .172, "Standard_D2as_v5": .086, "Standard_E2s_v5": .126,
    "Standard_E4s_v5": .252, "Standard_F2s_v2": .0846, "Standard_F4s_v2": .169,
}
NO_BILL = "list price for 730 hours, not your bill"


def price_list(prices):
    def hourly(size, region, windows, currency):
        if size not in prices:
            raise NoPrice(f"no price for {size}")
        return prices[size]

    return hourly


hourly = price_list(PRICES)


def by_id(options, option_id):
    [option] = [o for o in options if o.id == option_id]
    return option


def targets(options):
    return [o.target for o in options]


def test_shrink_options_for_a_quiet_vm():
    options = vm_options(vm(), hourly)
    assert targets(options) == [
        "Standard_D4s_v5", "Standard_D2as_v5", "Standard_D2s_v5", "Standard_E2s_v5",
        "Standard_F4s_v2", "Standard_D4as_v5", "Standard_F2s_v2"]
    d2s = by_id(options, "resize:Standard_D2s_v5")
    assert (d2s.monthly_cost, d2s.saving) == (70.08, 70.08)
    assert d2s.expected == {"cpu": 36.0, "memory": 52.0}
    assert d2s.limits == {"cpu": 40, "memory": 60}
    assert (d2s.action, d2s.vcpus, d2s.memory_gib) == ("modify", 2, 8)
    assert d2s.fits and d2s.problems == [] and d2s.assumptions == []
    f2s = by_id(options, "resize:Standard_F2s_v2")
    assert not f2s.fits and "memory 104.0%" in f2s.problems[0]


def test_keep_shows_the_current_figures():
    keep = vm_options(vm(), hourly)[0]
    assert (keep.id, keep.action, keep.target) == ("keep", "keep", "Standard_D4s_v5")
    assert (keep.monthly_cost, keep.saving, keep.fits) == (140.16, 0, True)
    assert keep.expected == {"cpu": 18.0, "memory": 26.0}
    assert keep.limits == {"cpu": 80, "memory": 80}
    assert keep.problems == [] and keep.assumptions == []


def test_cost_scales_the_bill_by_the_price_ratio():
    options = vm_options(vm(monthly_cost=100.0), hourly)
    d2s = by_id(options, "resize:Standard_D2s_v5")
    assert (options[0].monthly_cost, d2s.monthly_cost, d2s.saving) == (100.0, 50.0, 50.0)


def test_limits_are_looser_when_not_user_facing():
    for user_facing, limit, fits in ((None, 40, False), (True, 40, False), (False, 80, True)):
        options = vm_options(vm(cpu=35, user_facing=user_facing), hourly)
        d2s = by_id(options, "resize:Standard_D2s_v5")
        assert (d2s.expected["cpu"], d2s.limits["cpu"], d2s.fits) == (70.0, limit, fits)


def test_same_capacity_is_not_held_to_the_strict_limit():
    options = vm_options(vm(cpu=55, memory=40), hourly)
    d4as = by_id(options, "resize:Standard_D4as_v5")
    assert d4as.fits and d4as.limits == {"cpu": 80, "memory": 80}
    assert not by_id(options, "resize:Standard_D2s_v5").fits


@pytest.mark.parametrize("memory, expected, fits", [
    (30, 60.0, True),        # exactly at the limit
    (30.02, 60.0, True),     # shown as 60.0, so it must not read as too high
    (30.1, 60.2, False),
])
def test_the_figure_shown_is_the_figure_compared(memory, expected, fits):
    d2s = by_id(vm_options(vm(memory=memory), hourly), "resize:Standard_D2s_v5")
    assert (d2s.expected["memory"], d2s.fits) == (expected, fits)


def test_network_is_a_share_of_each_size():
    options = vm_options(vm(network=2500), hourly)
    assert options[0].expected["network"] == 20.0 and options[0].limits["network"] == 80
    d2s = by_id(options, "resize:Standard_D2s_v5")          # same network, 12500
    assert (d2s.expected["network"], d2s.limits["network"]) == (20.0, 80)
    f2s = by_id(options, "resize:Standard_F2s_v2")          # less network, 5000
    assert (f2s.expected["network"], f2s.limits["network"]) == (50.0, 40)
    assert "network 50.0% is above the 40% limit" in f2s.problems


def test_no_network_figure_leaves_the_key_out():
    for option in vm_options(vm(), hourly):
        assert "network" not in option.expected and "network" not in option.limits


@pytest.mark.parametrize("cpu, memory, pressed", [
    (80, 80, False), (80.04, 26, False), (80.1, 26, True), (18, 81, True),
])
def test_under_pressure(cpu, memory, pressed):
    assert under_pressure(VmLoad(cpu_p95=cpu, memory_p99=memory)) is pressed


def test_pressure_offers_larger_sizes_that_cost_more():
    item = vm(cpu=85, memory=70, vm_size="Standard_D2s_v5", monthly_cost=70.08)
    options = vm_options(item, hourly)
    assert by_id(options, "resize:Standard_D4s_v5").saving == -70.08
    assert all(o.fits for o in options)
    assert options[0].problems == ["CPU 85.0% is above the 80% limit"]
    assert targets(options) == [
        "Standard_D2s_v5", "Standard_F4s_v2", "Standard_D4as_v5", "Standard_D4s_v5",
        "Standard_E4s_v5"]


def test_windows_never_crosses_the_temp_disk_line():
    options = vm_options(vm(windows=True), hourly)
    assert not [t for t in targets(options) if "_F" in t]
    assert "Standard_D2s_v5" in targets(options)


def test_linux_is_told_when_the_temp_disk_changes():
    f4s = by_id(vm_options(vm(), hourly), "resize:Standard_F4s_v2")
    assert f4s.assumptions == ["has a local temporary disk, unlike the current size"]
    options = vm_options(vm(vm_size="Standard_F4s_v2"), hourly)
    d2as = by_id(options, "resize:Standard_D2as_v5")
    assert d2as.assumptions == ["has no local temporary disk, unlike the current size"]


@pytest.mark.parametrize("windows, own_license, priced_as_windows", [
    (False, False, False), (True, False, True), (True, True, False),
])
def test_own_windows_license_is_priced_like_linux(windows, own_license, priced_as_windows):
    asked = set()

    def record(size, region, windows, currency):
        asked.add((region, windows, currency))
        return hourly(size, region, windows, currency)

    options = vm_options(vm(windows=windows, own_windows_license=own_license,
                            currency="EUR"), record)
    assert asked == {("eastus", priced_as_windows, "EUR")}
    # The disk rule follows the operating system, whoever owns the licence.
    assert ("Standard_F4s_v2" in targets(options)) is not windows


@pytest.mark.parametrize("bill", [None, 0])
def test_no_bill_uses_the_list_price(bill):
    options = vm_options(vm(monthly_cost=bill), hourly)
    assert options[0].monthly_cost == 140.16
    assert by_id(options, "resize:Standard_D2s_v5").monthly_cost == 70.08
    assert all(NO_BILL in o.assumptions for o in options)


def test_idle_vm():
    options = vm_options(vm(cpu=0), hourly)
    assert by_id(options, "resize:Standard_D2s_v5").expected["cpu"] == 0.0


@pytest.mark.parametrize("price", [None, 0, -1])
def test_unpriced_candidate_is_skipped(price):
    prices = {**PRICES, "Standard_D2s_v5": price}
    if price is None:
        del prices["Standard_D2s_v5"]
    options = vm_options(vm(), price_list(prices))
    assert "Standard_D2s_v5" not in targets(options)
    assert "Standard_D2as_v5" in targets(options)


@pytest.mark.parametrize("price", [None, 0])
def test_unpriced_current_size_raises(price):
    prices = {**PRICES, "Standard_D4s_v5": price}
    if price is None:
        del prices["Standard_D4s_v5"]
    with pytest.raises(NoPrice):
        vm_options(vm(), price_list(prices))


def test_equal_costs_are_ordered_by_name_and_only_six_are_kept():
    # D16s_v5 may shrink to every 4, 8 and 16 vCPU size: more than six, all one price.
    prices = dict.fromkeys(
        ["Standard_F8s_v2", "Standard_E8s_v5", "Standard_D8s_v5", "Standard_D8as_v5",
         "Standard_E4s_v5", "Standard_D4s_v5", "Standard_D4as_v5"], .1)
    prices["Standard_D16s_v5"] = .8
    options = vm_options(vm(cpu=5, memory=5, vm_size="Standard_D16s_v5"), price_list(prices))
    assert targets(options)[1:] == sorted(set(prices) - {"Standard_D16s_v5"})[:6]


def test_an_unused_vm_can_be_turned_off():
    options = vm_options(vm(cpu=0.4, cpu_max=0.5, network=1), hourly)
    off = options[-1]
    assert (off.id, off.action, off.monthly_cost, off.saving) == ("shutdown", "shutdown", 0, 140.16)
    assert (off.target, off.vcpus, off.memory_gib) == ("turned off", 0, 0)
    assert off.fits and off.expected == {} and off.limits == {}
    assert off.best_saving is None
    assert any("disks and IP addresses still cost money" in a for a in off.assumptions)
    assert any("stopped and deallocated" in a for a in off.assumptions)


def test_turning_off_saves_the_list_price_when_there_is_no_bill():
    off = vm_options(vm(cpu=0.4, cpu_max=0.5, network=1, monthly_cost=None), hourly)[-1]
    assert off.saving == 140.16 and NO_BILL in off.assumptions


@pytest.mark.parametrize("load", [
    dict(cpu=0.75, cpu_max=0.5, network=1),     # 3% over four cores is not below 3%
    dict(cpu=0.4, cpu_max=0.51, network=1),     # one busier moment
    dict(cpu=0.4, cpu_max=0.5, network=250),    # 2% of 12,500 Mbps
    dict(cpu=0.4, cpu_max=0.5, network=None),   # could be sending all day
    dict(cpu=0.4, cpu_max=None, network=1),
])
def test_a_vm_that_may_be_used_is_not_turned_off(load):
    item = vm(**load)
    assert not is_unused(item)
    assert "shutdown" not in [o.id for o in vm_options(item, hourly)]


def test_whole_cores_stay_whole_numbers():
    """The prompt prints them: "4 vCPUs", not "4.0 vCPUs"."""
    keep = vm_options(vm(), hourly)[0]
    assert (str(keep.vcpus), str(keep.memory_gib)) == ("4", "16")


@pytest.mark.parametrize("error", [KeyError("size"), LookupError("a bug")])
def test_a_bug_in_the_prices_is_not_taken_for_a_missing_price(error):
    def hourly(*args):
        raise error

    with pytest.raises(type(error)) as raised:
        vm_options(vm(), hourly)
    assert raised.value is error


@pytest.mark.parametrize("memory, said", [(80, False), (80.04, False), (91.5, True)])
def test_turning_off_a_vm_that_holds_much_in_memory_says_so(memory, said):
    off = vm_options(vm(cpu=0.4, cpu_max=0.5, network=1, memory=memory), hourly)[-1]
    text = f"{memory:.1f}% of its memory is in use, so something may still be running on it"
    assert (off.id, text in off.assumptions) == ("shutdown", said)


# --- moving to Azure Functions ---

FUNCTIONS = FunctionPrices(gb_second=0.000026, execution=0.0000004)
CLEAR = AppScan(entry="main.py", module="main", app_object="app", files=["main.py"])
MOVES = ["functions:flex-512", "functions:flex-2048"]


def quiet(**changes):
    return vm(**{"cpu": 4, "cpu_avg": 2, "cpu_max": 6, **changes})


def moves(item=None, scan=CLEAR, prices=FUNCTIONS):
    options = vm_options(item or quiet(), hourly, scan, prices)
    return [o for o in options if o.action == "migrate"]


def found(count, line=7):
    return [Finding(path=f"app/{n}.py", line=line, what=f"problem {n}") for n in range(count)]


BUSY = "if it were as busy all month as at its highest CPU"
LINUX = "today's VM runs Windows and this plan runs Linux, so the app must work on Linux"


def at_once(most):
    return ("the cost is worked out from CPU use only; requests that wait, for example for a "
            "database, and many short requests cost more. It stays below today's cost only "
            f"while on average at most {most} run at the same time, day and night")


def test_a_move_to_functions_costs_what_its_highest_cpu_would_all_month():
    small, large = moves()
    assert [small.id, large.id] == MOVES
    assert small.target == "Azure Functions (Flex Consumption, 512 MB)"
    assert large.target == "Azure Functions (Flex Consumption, 2048 MB)"
    assert (small.monthly_cost, small.saving, small.best_saving) == (32.52, 107.64, 140.16)
    assert large.monthly_cost == 135.01
    assert small.fits and large.fits and small.problems == large.problems == []
    assert small.expected == small.limits == {}
    assert (str(small.vcpus), str(small.memory_gib)) == ("0.25", "0.5")
    assert (str(large.vcpus), str(large.memory_gib)) == ("1", "2")


def test_a_move_says_what_its_figures_rest_on():
    small, large = moves()
    assert small.assumptions == [
        f"the cost depends on how often the app is called; the first figure is the cost {BUSY}",
        at_once("4 requests"),
        "the free monthly amounts are shared by the whole subscription",
        "only this app was checked; whatever else runs on the VM is not known",
        "the VM uses 4.2 GiB of memory in all; whether the app fits in 512 MB must be "
        "tested first"]
    assert "fits in 2048 MB" in large.assumptions[-1]
    assert at_once("1 request").replace("run at", "runs at") in large.assumptions


def test_a_move_that_one_request_all_day_makes_dearer_says_so():
    small, _ = moves(quiet(monthly_cost=30))
    assert ("the cost is worked out from CPU use only; requests that wait, for example for a "
            "database, and many short requests cost more. One request running all the time, day "
            "and night, already costs more than today") in small.assumptions
    assert not small.fits


@pytest.mark.parametrize("changes, said", [
    (dict(windows=True), True), (dict(windows=True, own_windows_license=True), True),
    (dict(), False)])
def test_a_move_from_windows_says_that_the_plan_runs_linux(changes, said):
    assert [LINUX in option.assumptions for option in moves(quiet(**changes))] == [said] * 2


def test_a_move_that_may_cost_more_does_not_fit():
    small, large = moves(quiet(cpu_max=30))
    assert (small.monthly_cost, large.monthly_cost) == (173.38, 272.71)
    for option in (small, large):
        assert not option.fits
        assert option.problems == [f"{BUSY}, it would cost more than today"]


def test_moves_come_after_turning_off():
    ids = [o.id for o in vm_options(vm(cpu=0.4, cpu_avg=0.2, cpu_max=0.5, network=1),
                                    hourly, CLEAR, FUNCTIONS)]
    assert ids[-3:] == ["shutdown", *MOVES]


def test_a_blocker_keeps_a_move_from_fitting():
    scan = AppScan(blockers=[Finding(path="app/jobs.py", line=3, what="starts a thread"),
                             Finding(path="db.py", what="uses SQLite"),
                             Finding(path="", what="no FastAPI app was found")])
    for option in moves(scan=scan):
        assert not option.fits
        assert option.problems == ["the code: starts a thread (app/jobs.py, line 3)",
                                   "the code: uses SQLite (db.py)",
                                   "the code: no FastAPI app was found"]


def test_only_five_blockers_are_named():
    small = moves(quiet(cpu_max=30), AppScan(blockers=found(120)))[0]
    assert len(small.problems) == 7
    assert small.problems[4:] == ["the code: problem 4 (app/4.py, line 7)", "and 115 more",
                                  f"{BUSY}, it would cost more than today"]


@pytest.mark.parametrize("count, last", [(5, "the code: problem 4 (app/4.py, line 7)"),
                                         (8, "and 3 more")])
def test_warnings_are_assumptions_and_do_not_block(count, last):
    small = moves(scan=CLEAR.model_copy(update={"warnings": found(count)}))[0]
    assert small.fits and small.assumptions[-1] == last
    assert len(small.assumptions) == 5 + min(count, 6)


@pytest.mark.parametrize("item, scan, prices", [
    (quiet(cpu_max=None), CLEAR, FUNCTIONS),
    (quiet(cpu_avg=None), CLEAR, FUNCTIONS),
    (quiet(), None, FUNCTIONS),
    (quiet(), CLEAR, None),
    (quiet(memory=81), CLEAR, FUNCTIONS),
])
def test_no_move_without_code_figures_and_room(item, scan, prices):
    assert moves(item, scan, prices) == []


@pytest.mark.parametrize("bill", [None, 0])
def test_a_move_without_a_bill_says_that_it_compares_list_prices(bill):
    assert all(NO_BILL in option.assumptions for option in moves(quiet(monthly_cost=bill)))
    assert not any(NO_BILL in option.assumptions for option in moves())
