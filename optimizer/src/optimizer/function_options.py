"""What each way of running a Function app would cost and how loaded it would be.

Like the calculator for VMs, it never decides.
"""
from optimizer.calculator import (CEILING, STRICT, HourlyPrice, finding_texts,
                                  over_limits)
from optimizer.functions_cost import INSTANCE_CORES, monthly_cost
from optimizer.models import Finding, FunctionLoad, Option, ReviewItem
from optimizer.prices import HOURS_PER_MONTH, FunctionPrices, NoPrice
from optimizer.sizes import VmSize, vm_sizes

MOST_VMS = 3
BUSY_GB_PER_CORE = 2        # Flex gives 1 core with 2,048 MB
# Why a VM cannot be sized: it would be too small in the hours that matter.
NOT_KNOWN = "the busiest hour is not known: no highest value of the execution units"
UNEVEN = "the load is very uneven: a few hours carry most of it"


def function_options(item: ReviewItem, hourly: HourlyPrice, prices: FunctionPrices,
                     triggers: list[Finding] | None) -> list[Option]:
    """`keep` first, then the other memory sizes, then the VM sizes, cheapest first.

    `triggers`: what the code shows that a VM would not run; None without the code.
    """
    today = _list_price(item, item.instance_memory_mb, prices)
    keep = _keep(item, today)
    memory = [_memory(item, size, keep, today, prices) for size in _other_sizes(item)]
    return [keep, *(option for option in memory if option),
            *_vms(item, keep, hourly, triggers)]


def _list_price(item: ReviewItem, instance_mb: int, prices: FunctionPrices) -> float:
    """A month of today's load on instances of this size, each run lasting as long."""
    load = item.function_load
    gb_seconds = load.gb_seconds_month * instance_mb / item.instance_memory_mb
    return monthly_cost(gb_seconds, load.executions_month, prices)


def _keep(item: ReviewItem, list_price: float) -> Option:
    cost = item.monthly_cost or list_price
    assumptions = [] if item.monthly_cost else ["list price of this load, not your bill"]
    return _flex(item, item.instance_memory_mb, id="keep", action="keep",
                 limit=CEILING, monthly_cost=round(cost, 2), saving=0,
                 assumptions=assumptions)


def _other_sizes(item: ReviewItem) -> list[int]:
    """Every smaller size, and the next larger one when memory runs short today."""
    today, memory = item.instance_memory_mb, item.function_load.memory_mb
    sizes = [size for size in INSTANCE_CORES if size < today]
    if memory is not None and round(memory / today * 100, 1) > CEILING:
        sizes += [size for size in INSTANCE_CORES if size > today][:1]
    return sizes


def _memory(item: ReviewItem, size: int, keep: Option, today: float,
            prices: FunctionPrices) -> Option | None:
    """The same load on another instance size. None when it could save nothing."""
    assumptions = keep.assumptions
    listed = _list_price(item, size, prices)
    if size < item.instance_memory_mb:
        if not today:
            return None
        # The bill carries the owner's discounts, so scale that.
        cheap = round(keep.monthly_cost * listed / today, 2)
        if cheap >= keep.monthly_cost:
            return None
        # With as much less CPU, a run can take as much longer: then nothing is saved.
        expensive = keep.monthly_cost
        assumptions = [*assumptions,
                       "with less CPU a run can take longer; then nothing is saved"]
        strict = item.user_facing is not False      # unknown counts as user-facing
        limit = STRICT["memory"] if strict else CEILING
    else:
        # A larger size may finish sooner, but that is not sure. Added, not scaled: both
        # list prices are what is left after the free amounts, so near those the ratio
        # between them has no limit.
        expensive = round(keep.monthly_cost + listed - today, 2)
        cheap = keep.monthly_cost
        limit = CEILING
    best = round(keep.monthly_cost - cheap, 2) if cheap != expensive else None
    return _flex(item, size, id=f"memory:{size}", action="modify", limit=limit,
                 monthly_cost=expensive, saving=round(keep.monthly_cost - expensive, 2),
                 best_saving=best, assumptions=assumptions)


def _flex(item: ReviewItem, size: int, limit: int, **figures) -> Option:
    expected, limits = {}, {}
    memory = item.function_load.memory_mb
    if memory is not None:
        expected = {"memory": round(memory / size * 100, 1)}
        limits = {"memory": limit}
    problems = over_limits(expected, limits)
    # Keeping is always possible; getting smaller blind is not.
    if memory is None and size < item.instance_memory_mb:
        problems = ["the memory in use is not known"]
    gib = size / 1024
    return Option(
        target=f"Flex Consumption, {size} MB", vcpus=INSTANCE_CORES[size],
        memory_gib=int(gib) if gib.is_integer() else gib,
        expected=expected, limits=limits,
        fits=figures["action"] == "keep" or not problems, problems=problems, **figures)


def _vms(item: ReviewItem, keep: Option, hourly: HourlyPrice,
         triggers: list[Finding] | None) -> list[Option]:
    """The cheapest sizes that carry the busiest hour and cost less than today."""
    found = []
    for size in vm_sizes().values():
        option = _vm(item, size, keep, hourly)
        if option and option.fits and option.monthly_cost < keep.monthly_cost:
            found.append(option)
    found.sort(key=lambda o: (o.monthly_cost, o.target))

    if triggers is None:
        blockers = ["the code was not given, so its triggers are not known"]
    else:
        blockers = finding_texts(triggers)
    blockers += _load_problems(item.function_load)
    # Added after the choice of sizes: the reader still sees what a move would cost.
    return [o.model_copy(update={"problems": list(blockers), "fits": not blockers})
            for o in found[:MOST_VMS]]


def _load_problems(load: FunctionLoad) -> list[str]:
    problems = [NOT_KNOWN] if load.busiest_gb is None else []
    return problems + ([UNEVEN] if load.average_gb > load.busy_gb else [])


def _vm(item: ReviewItem, size: VmSize, keep: Option,
        hourly: HourlyPrice) -> Option | None:
    try:
        price = hourly(size.name, item.region, False, item.currency)     # Linux
    except NoPrice:
        return None
    if price <= 0:
        return None
    load = item.function_load
    known = load.busiest_gb is not None
    # Without the busiest hour, the sizes shown follow what is known.
    busiest = load.busiest_gb if known else max(load.busy_gb, load.average_gb)
    # One instance can need more memory than all of them use on average.
    one = item.instance_memory_mb if load.memory_mb is None else load.memory_mb
    expected = {"cpu": round(busiest / BUSY_GB_PER_CORE / size.vcpus * 100, 1),
                "memory": round(max(busiest, one / 1024) / size.memory_gib * 100, 1)}
    strict = item.user_facing is not False
    limits = {key: STRICT[key] if strict else CEILING for key in expected}
    cost = round(price * HOURS_PER_MONTH, 2)
    listed = [] if item.monthly_cost else [
        f"list price for {HOURS_PER_MONTH} hours, not your bill"]
    sized = ["sized for the busiest hour measured; shorter peaks inside an hour are not "
             "seen"] if known else []
    return Option(
        id=f"vm:{size.name}", action="migrate", target=size.name,
        vcpus=size.vcpus, memory_gib=size.memory_gib,
        monthly_cost=cost, saving=round(keep.monthly_cost - cost, 2),
        expected=expected, limits=limits, fits=not over_limits(expected, limits),
        assumptions=[*listed, *sized,
                     "the disk and IP address of a VM are not included",
                     "updates, monitoring and scaling become your job",
                     "the code must be changed by hand"])
