"""Works out what each possible VM size would cost and how loaded it would be.

It never decides. Its figures are printed in the report as they are.
"""
from collections.abc import Callable

from optimizer.models import Option, ReviewItem, VmLoad
from optimizer.prices import HOURS_PER_MONTH
from optimizer.sizes import VmSize, vm_sizes

HourlyPrice = Callable[[str, str, bool, str], float]   # size, region, windows, currency

PRESSURE = 80               # CPU or memory above this: the VM is too small now
CEILING = 80                # no dimension may end up above this
STRICT = {"cpu": 40, "memory": 60, "network": 40}      # shrinking what users wait for
LABELS = {"cpu": "CPU", "memory": "memory", "network": "network"}
# Sizes to consider, as multiples of the current vCPUs.
SHRINK_OR_SAME = (0.25, 0.5, 1)
SAME_OR_GROW = (1, 2)
MOST_RESIZES = 6
# A VM counts as unused below all three: the busy CPU and the busiest CPU in cores,
# and the network as a share of what its size can send.
UNUSED_P95_CORES = 3          # CPU percent times vCPUs: 3 is 0.03 of one core busy
UNUSED_MAX_CORES = 2
UNUSED_NETWORK = 0.02


class NoPrice(LookupError):
    """No price for the current size: nothing can be compared with it."""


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


def vm_options(item: ReviewItem, hourly: HourlyPrice) -> list[Option]:
    """`keep` first, then the resizes that fit, cheapest first, then turning it off."""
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
    return [keep, *resizes[:MOST_RESIZES], *off]


def _price(item: ReviewItem, size: VmSize, hourly: HourlyPrice) -> float | None:
    """The hourly price, or None when there is none."""
    windows = item.windows and not item.own_windows_license
    try:
        price = hourly(size.name, item.region, windows, item.currency)
    except LookupError:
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


def _problems(expected: dict[str, float], limits: dict[str, float]) -> list[str]:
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
        problems=_problems(expected, limits), assumptions=_cost_assumptions(item))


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
    problems = _problems(expected, limits)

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
    return Option(
        id="shutdown", action="shutdown", target="turned off", vcpus=0, memory_gib=0,
        monthly_cost=0, saving=keep.monthly_cost, expected={}, limits={}, fits=True,
        assumptions=[*_cost_assumptions(item),
                     "the disks and IP addresses still cost money until they are deleted",
                     "the VM must be stopped and deallocated, not only stopped from inside"])


def _cost_assumptions(item: ReviewItem) -> list[str]:
    if item.monthly_cost:
        return []
    return [f"list price for {HOURS_PER_MONTH} hours, not your bill"]
