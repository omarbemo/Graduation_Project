"""What a load costs on Azure Functions, Flex Consumption plan.

The method is that of `estimate_from_metrics_tool.py` on the Migration branch:
CPU use is turned into busy instances, and each busy second is one execution.
"""
import math
from bisect import bisect_right

from optimizer.prices import HOURS_PER_MONTH, FunctionPrices

INSTANCE_CORES = {512: 0.25, 2048: 1, 4096: 2}          # by instance memory in MB
# Free each month per subscription. The prices do not take these off; see the
# Functions pricing page if they change.
FREE_EXECUTIONS = 250_000
FREE_GB_SECONDS = 100_000
MONTH_SECONDS = HOURS_PER_MONTH * 3600
IDLE_CPU = 5            # percent a VM uses with no work to do, which a function would not


def monthly_cost(gb_seconds: float, executions: float, prices: FunctionPrices) -> float:
    """A month's bill, after the free amounts."""
    return round(max(gb_seconds - FREE_GB_SECONDS, 0) * prices.gb_second
                 + max(executions - FREE_EXECUTIONS, 0) * prices.execution, 2)


def vm_load_cost(cpu_avg: float, cpu_max: float, vcpus: float, memory_mb: int,
                 prices: FunctionPrices) -> tuple[float, float]:
    """The month's cost of a VM's work: with little to do, and as busy all month as at its
    highest CPU.

    Little: only the work above idle, spread evenly. Busy: enough whole instances for the
    busiest moment, running all month. Neither is an upper limit: both count CPU only,
    while a request that waits keeps its instance too.
    """
    cores = INSTANCE_CORES[memory_mb]
    cheap = max(cpu_avg - IDLE_CPU, 0) / 100 * vcpus / cores
    # Rounded first: a float error must not add a whole instance.
    busiest = max(1, math.ceil(round(cpu_max / 100 * vcpus / cores, 6)))
    return _all_month(cheap, memory_mb, prices), _all_month(busiest, memory_mb, prices)


def most_at_once(today: float, memory_mb: int, prices: FunctionPrices) -> int:
    """How many requests can run at once, day and night, for no more than `today` a month.

    One request per instance, which is what Azure does for Python over HTTP unless the
    app is set up otherwise.
    """
    return bisect_right(range(1, 10**9), today,
                        key=lambda requests: _all_month(requests, memory_mb, prices))


def _all_month(instances: float, memory_mb: int, prices: FunctionPrices) -> float:
    seconds = instances * MONTH_SECONDS
    return monthly_cost(seconds * memory_mb / 1024, seconds, prices)
