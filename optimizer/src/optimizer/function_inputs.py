"""A Function app's settings and metrics, checked like those of a VM."""
from optimizer.functions_cost import INSTANCE_CORES
from optimizer.models import FunctionLoad, ReviewItem
from optimizer.prices import HOURS_PER_MONTH
from optimizer.readings import MIN_SAMPLES, number, same, sample_interval

SITE_TYPE = "Microsoft.Web/sites"
# The plan names Azure uses for classic Consumption.
CLASSIC_PLANS = ("consumption", "dynamic", "y1")
CLASSIC = ("the classic Consumption plan is not supported: it bills by observed memory, "
           "so its CPU use cannot be worked out. Microsoft calls it legacy and retires "
           "it on Linux on 30 September 2028")
# These instances are billed all day, apart from the on-demand ones whose prices are known here.
ALWAYS_READY = "the app has always-ready instances, which this version cannot price"
NOT_SAID = ("the data does not say whether the app has always-ready instances; if it has, the "
            "figures here do not hold")
# A total of memory size times running time, in MB-milliseconds, for one GB-second.
UNITS_PER_GB_SECOND = 1_024_000
PLATFORM_MB = 272           # what the platform uses on top of the instance memory
TOTALS = (("execution count", "OnDemandFunctionExecutionCount"),
          ("execution units", "OnDemandFunctionExecutionUnits"))
MIB = 2**20
MOST_TOTAL = 1e300          # a month of such samples is still a finite figure
MOST_SHORT = 0.05           # of the samples expected, before a note says some are missing
GAPS = "some hours have no figures, so the monthly load may be higher than shown"


def is_function_app(resource: dict) -> bool:
    properties = resource.get("properties")
    kind = resource.get("kind")
    if not kind and isinstance(properties, dict):
        kind = properties.get("kind")
    return same(resource.get("type"), SITE_TYPE) and "functionapp" in str(kind).lower()


def why_unsupported(resource: dict) -> str | None:
    """Why this Function app cannot be reviewed, or None when it can."""
    properties = resource.get("properties")
    properties = properties if isinstance(properties, dict) else {}
    if resource.get("deletedAt"):
        return "the resource has been deleted"
    plan = properties.get("plan") or resource.get("plan")
    if not isinstance(plan, str) or not plan:
        return "the plan is not given"
    if plan.lower() in CLASSIC_PLANS:
        return CLASSIC
    if not same(plan, "FlexConsumption"):
        return f"only the Flex Consumption plan is supported, not {plan}"
    if number(properties.get("instanceMemoryMB")) not in INSTANCE_CORES:
        return "instanceMemoryMB must be 512, 2048 or 4096"
    return ALWAYS_READY if any(_always_ready_settings(properties)) else None


def _always_ready_settings(properties: dict) -> list[list]:
    """The lists of always-ready instances. Only an empty one says that there are none."""
    scaling = properties
    for name in ("functionAppConfig", "scaleAndConcurrency"):
        scaling = scaling.get(name)
        scaling = scaling if isinstance(scaling, dict) else {}
    given = (properties.get("alwaysReady"), scaling.get("alwaysReady"))
    return [instances for instances in given if isinstance(instances, list)]


def read_load(item: ReviewItem, found: dict) -> None:
    """Fill in the load, or say why the data is not enough.

    `found` holds the statistics of each metric by its name.
    """
    always_ready = [number(statistics.get(which)) for name, statistics in found.items()
                    if name.startswith("AlwaysReady") for which in ("avg", "max")]
    if any(always_ready):
        item.unsupported = ALWAYS_READY
        return
    totals = [_total(item, label, found.get(name, {})) for label, name in TOTALS]
    if item.missing:
        return
    (count, _, count_samples, _), (units, busy_units, units_samples, seconds) = totals
    if any(samples < item.hours_of_data * 3600 / apart * (1 - MOST_SHORT)
           for _, _, samples, apart in totals):
        item.notes.append(GAPS)
    properties = item.raw["properties"]         # a dict: the memory size was read from it
    if 0 not in always_ready and not _always_ready_settings(properties):
        item.notes.append(NOT_SAID)
    # What was measured, spread over a month: a missing sample can then only make
    # the load smaller, and with it what a change seems to save.
    # Multiplied by the month last, so that whole figures stay whole.
    hours = item.hours_of_data
    highest = number(found["OnDemandFunctionExecutionUnits"].get("max"), MOST_TOTAL)
    if highest is not None and highest < max(units, busy_units):        # cannot be true
        highest = None
    item.function_load = FunctionLoad(
        executions_month=count * count_samples / hours * HOURS_PER_MONTH,
        gb_seconds_month=(units / UNITS_PER_GB_SECOND * units_samples
                          / hours * HOURS_PER_MONTH),
        average_gb=units / UNITS_PER_GB_SECOND / seconds,
        busy_gb=busy_units / UNITS_PER_GB_SECOND / seconds,
        busiest_gb=(None if highest is None
                    else highest / UNITS_PER_GB_SECOND / seconds),
        memory_mb=_memory_mb(item, found.get("MemoryWorkingSet", {})))


def _total(item: ReviewItem, label: str,
           statistics: dict) -> tuple[float, float, float, int] | None:
    """Average and busy total of one sample, how many there are and the seconds of one."""
    average = number(statistics.get("avg"), MOST_TOTAL)
    busy = number(statistics.get("p95"), MOST_TOTAL)
    samples = number(statistics.get("sampleCount"), MOST_TOTAL)
    if average is None or busy is None or samples is None:
        item.missing.append(f"no {label} data")
    elif samples < MIN_SAMPLES:
        item.missing.append(
            f"only {samples:g} {label} samples, at least {MIN_SAMPLES} needed")
    else:
        seconds = sample_interval(item.hours_of_data, samples)
        if seconds:
            return average, busy, samples, seconds
        item.missing.append(f"{label} samples are less than a minute apart")
    return None


def _memory_mb(item: ReviewItem, statistics: dict) -> float | None:
    """The highest use of one instance. It is optional, so a bad figure leaves a note."""
    highest = number(statistics.get("max"), (item.instance_memory_mb + PLATFORM_MB) * MIB)
    if highest:
        return highest / MIB
    item.notes.append("memory in use not known: no usable figure")
    return None
