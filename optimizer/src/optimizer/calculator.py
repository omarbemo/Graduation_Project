"""Works out what each possible VM size would cost and how loaded it would be.

It never decides. Its figures are printed in the report as they are.
"""
from collections.abc import Callable

from optimizer.functions_cost import INSTANCE_CORES, most_at_once, vm_load_cost
from optimizer.models import AppScan, Finding, Option, ReviewItem, VmLoad
from optimizer.prices import HOURS_PER_MONTH, FunctionPrices, NoPrice
from optimizer.sizes import VmSize, vm_sizes

HourlyPrice = Callable[[str, str, bool, str], float]   # size, region, windows, currency

PRESSURE = 80               # CPU or memory above this: the VM is too small now
CEILING = 80                # no dimension may end up above this
STRICT = {"cpu": 40, "memory": 60, "network": 40}      # shrinking what users wait for
LINUX_ONLY = "today's VM runs Windows and this plan runs Linux, so the app must work on Linux"
LABELS = {"cpu": "CPU", "memory": "memory", "network": "network"}
# Sizes to consider, as multiples of the current vCPUs.
SHRINK_OR_SAME = (0.25, 0.5, 1)
SAME_OR_GROW = (1, 2)
MOST_RESIZES = 6
# A VM counts as unused when its busy CPU is below the first figure and its busiest
# CPU at most the second, both in cores, and its network is below the third, a share
# of what its size can send.
UNUSED_P95_CORES = 3          # CPU percent times vCPUs: 3 is 0.03 of one core busy
UNUSED_MAX_CORES = 2
UNUSED_NETWORK = 0.02
MOVE_MEMORY = (512, 2048)     # MB of the Function instances a VM's app is tried on
# What the first figure of a move's cost stands for. It is no upper limit, so nothing may
# call it the expensive case.
AS_BUSY = "if it were as busy all month as at its highest CPU"
MOST_FINDINGS = 5             # of the blockers or warnings named in one option


def under_pressure(load: VmLoad) -> bool:
    """Rounded like every figure shown, so the advice never contradicts the report."""
    return any(round(value, 1) > PRESSURE for value in (load.cpu_p95, load.memory_p99))


def is_unused(item: ReviewItem) -> bool:
    """Whether nothing seems to use this VM. A figure that is not known says it may be."""
    load, size = item.load, vm_sizes()[item.vm_size]
    if load.cpu_max is None or load.network_p95_mbps is None:
        return False
    return (load.cpu_p95 * size.vcpus < UNUSED_P95_CORES
            and load.cpu_max * size.vcpus <= UNUSED_MAX_CORES
            and load.network_p95_mbps < size.network_mbps * UNUSED_NETWORK)


def vm_options(item: ReviewItem, hourly: HourlyPrice, scan: AppScan | None = None,
               function_prices: FunctionPrices | None = None) -> list[Option]:
    """`keep` first, then the resizes that fit, cheapest first, then turning it off,
    then moving its app to Azure Functions."""
    sizes = vm_sizes()
    current = sizes[item.vm_size]
    current_price = _price(item, current, hourly)
    if current_price is None:
        # Without it no cost or saving can be worked out at all.
        raise NoPrice(f"no price for {current.name} in {item.region}")

    keep = _keep(item, current, current_price)
    pressed = under_pressure(item.load)
    ratios = SAME_OR_GROW if pressed else SHRINK_OR_SAME
    resizes = []
    for size in sizes.values():
        if size == current or size.vcpus / current.vcpus not in ratios:
            continue
        # Azure cannot resize Windows between having and lacking a temporary disk.
        if item.windows and size.temp_disk != current.temp_disk:
            continue
        price = _price(item, size, hourly)
        if price is None:
            continue
        option = _resize(item, current, size, price, current_price, keep)
        # A VM under pressure needs room, at any price. Otherwise the point is to save.
        wanted = option.fits if pressed else option.monthly_cost < keep.monthly_cost
        if wanted:
            resizes.append(option)

    resizes.sort(key=lambda o: (not o.fits, o.monthly_cost, o.target))
    off = [_shutdown(item, keep)] if is_unused(item) else []
    moves = _moves(item, current, keep, scan, function_prices)
    return [keep, *resizes[:MOST_RESIZES], *off, *moves]


def _price(item: ReviewItem, size: VmSize, hourly: HourlyPrice) -> float | None:
    """The hourly price, or None when there is none."""
    windows = item.windows and not item.own_windows_license
    try:
        price = hourly(size.name, item.region, windows, item.currency)
    except NoPrice:
        return None
    return price if price > 0 else None


def _expected(load: VmLoad, current: VmSize, target: VmSize) -> dict[str, float]:
    """The same work as a percentage of the target's capacity."""
    expected = {
        "cpu": load.cpu_p95 * current.vcpus / target.vcpus,
        "memory": load.memory_p99 * current.memory_gib / target.memory_gib,
    }
    if load.network_p95_mbps is not None:
        expected["network"] = load.network_p95_mbps / target.network_mbps * 100
    return {key: round(value, 1) for key, value in expected.items()}


def _limits(item: ReviewItem, current: VmSize, target: VmSize) -> dict[str, float]:
    """Strict only for what gets smaller on a VM that users may be waiting for."""
    shrinks = {
        "cpu": target.vcpus < current.vcpus,
        "memory": target.memory_gib < current.memory_gib,
        "network": target.network_mbps < current.network_mbps,
    }
    if item.load.network_p95_mbps is None:
        del shrinks["network"]
    strict = item.user_facing is not False          # unknown counts as user-facing
    return {key: STRICT[key] if strict and smaller else CEILING
            for key, smaller in shrinks.items()}


def over_limits(expected: dict[str, float], limits: dict[str, float]) -> list[str]:
    return [f"{LABELS[key]} {value:.1f}% is above the {limits[key]}% limit"
            for key, value in expected.items() if value > limits[key]]


def _keep(item: ReviewItem, current: VmSize, price: float) -> Option:
    """Always allowed, but it still says when something is too high today."""
    cost = item.monthly_cost or price * HOURS_PER_MONTH
    expected = _expected(item.load, current, current)
    limits = _limits(item, current, current)
    return Option(
        id="keep", action="keep", target=current.name,
        vcpus=current.vcpus, memory_gib=current.memory_gib,
        monthly_cost=round(cost, 2), saving=0,
        expected=expected, limits=limits, fits=True,
        problems=over_limits(expected, limits), assumptions=_cost_assumptions(item))


def _resize(item: ReviewItem, current: VmSize, target: VmSize,
            price: float, current_price: float, keep: Option) -> Option:
    # The bill carries the owner's discounts and running hours, so scale that.
    if item.monthly_cost:
        cost = item.monthly_cost * price / current_price
    else:
        cost = price * HOURS_PER_MONTH
    cost = round(cost, 2)
    expected = _expected(item.load, current, target)
    limits = _limits(item, current, target)
    problems = over_limits(expected, limits)

    assumptions = _cost_assumptions(item)
    if target.temp_disk != current.temp_disk:
        has = "a" if target.temp_disk else "no"
        assumptions.append(f"has {has} local temporary disk, unlike the current size")

    return Option(
        id=f"resize:{target.name}", action="modify", target=target.name,
        vcpus=target.vcpus, memory_gib=target.memory_gib,
        monthly_cost=cost, saving=round(keep.monthly_cost - cost, 2),
        expected=expected, limits=limits, fits=not problems,
        problems=problems, assumptions=assumptions)


def _shutdown(item: ReviewItem, keep: Option) -> Option:
    in_memory = []
    if round(item.load.memory_p99, 1) > PRESSURE:     # idle CPU, but not surely idle
        in_memory = [f"{item.load.memory_p99:.1f}% of its memory is in use, "
                     "so something may still be running on it"]
    return Option(
        id="shutdown", action="shutdown", target="turned off", vcpus=0, memory_gib=0,
        monthly_cost=0, saving=keep.monthly_cost, expected={}, limits={}, fits=True,
        assumptions=[*_cost_assumptions(item),
                     "the disks and IP addresses still cost money until they are deleted",
                     "the VM must be stopped and deallocated, not only stopped from inside",
                     *in_memory])


def _moves(item: ReviewItem, current: VmSize, keep: Option, scan: AppScan | None,
           prices: FunctionPrices | None) -> list[Option]:
    """None without the code, the prices and the CPU figures a cost is worked out from."""
    load = item.load
    if (scan is None or prices is None or load.cpu_avg is None or load.cpu_max is None
            or under_pressure(load)):
        return []
    return [_move(item, current, keep, scan, prices, memory) for memory in MOVE_MEMORY]


def _move(item: ReviewItem, current: VmSize, keep: Option, scan: AppScan,
          prices: FunctionPrices, memory: int) -> Option:
    cheap, busy = vm_load_cost(item.load.cpu_avg, item.load.cpu_max, current.vcpus,
                               memory, prices)
    problems = finding_texts(scan.blockers)
    if busy > keep.monthly_cost:
        problems.append(f"{AS_BUSY}, it would cost more than today")
    used = current.memory_gib * item.load.memory_p99 / 100
    gib = memory / 1024
    return Option(
        id=f"functions:flex-{memory}", action="migrate",
        target=f"Azure Functions (Flex Consumption, {memory} MB)",
        vcpus=INSTANCE_CORES[memory], memory_gib=int(gib) if gib.is_integer() else gib,
        monthly_cost=busy, saving=round(keep.monthly_cost - busy, 2),
        best_saving=round(keep.monthly_cost - cheap, 2),
        expected={}, limits={}, fits=not problems, problems=problems,
        assumptions=[
            *_cost_assumptions(item),
            "the cost depends on how often the app is called; "
            f"the first figure is the cost {AS_BUSY}",
            _not_counted(most_at_once(keep.monthly_cost, memory, prices)),
            "the free monthly amounts are shared by the whole subscription",
            "only this app was checked; whatever else runs on the VM is not known",
            f"the VM uses {used:.1f} GiB of memory in all; "
            f"whether the app fits in {memory} MB must be tested first",
            *([LINUX_ONLY] if item.windows else []),
            *finding_texts(scan.warnings)])


def _not_counted(most: int) -> str:
    """Why the cost can still be higher, and up to where the move stays cheaper."""
    said = ("the cost is worked out from CPU use only; requests that wait, for example for a "
            "database, and many short requests cost more. ")
    if not most:
        return said + ("One request running all the time, day and night, already costs more "
                       "than today")
    requests = "1 request runs" if most == 1 else f"{most} requests run"
    return said + (f"It stays below today's cost only while on average at most {requests} at "
                   "the same time, day and night")


def finding_texts(findings: list[Finding]) -> list[str]:
    """What the code showed, each with its place. A large app can have hundreds."""
    texts = []
    for finding in findings[:MOST_FINDINGS]:
        place = finding.path + (f", line {finding.line}" if finding.line else "")
        texts.append(f"the code: {finding.what}" + (f" ({place})" if place else ""))
    if len(findings) > MOST_FINDINGS:
        texts.append(f"and {len(findings) - MOST_FINDINGS} more")
    return texts


def _cost_assumptions(item: ReviewItem) -> list[str]:
    if item.monthly_cost:
        return []
    return [f"list price for {HOURS_PER_MONTH} hours, not your bill"]
