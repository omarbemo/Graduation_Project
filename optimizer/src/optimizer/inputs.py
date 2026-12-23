"""Turns the backend's JSON file into checked ReviewItems.

Figures that cannot be trusted count as missing, so that no later step can
base advice on them.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

from optimizer import function_inputs
from optimizer.functions_cost import INSTANCE_CORES
from optimizer.models import ReviewItem, VmLoad
from optimizer.readings import MIN_SAMPLES, sample_interval
from optimizer.readings import number as _number
from optimizer.readings import same as _same
from optimizer.sizes import VmSize, vm_sizes

VM_TYPE = "Microsoft.Compute/virtualMachines"
MIN_HOURS = 167      # 7 days, allowing for one late sample
GIB = 2**30


def load_request(path: Path) -> list[ReviewItem]:
    """Raises ValueError when the file as a whole cannot be trusted."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read {path.name}: {error}") from error
    if not isinstance(data, dict) or not isinstance(data.get("resources"), list):
        raise ValueError(f"{path.name} has no 'resources' list")

    resources = _rows(data, "resources")
    items = [_read_resource(resource, path.parent) for resource in resources]
    _check_duplicates(items)

    metrics, costs = _rows(data, "metrics"), _rows(data, "costs")
    bills = [_find_bill(item, costs) for item in items]
    currency = _one_currency(bills)
    for item, bill in zip(items, bills):
        item.currency = currency
        item.monthly_cost = _monthly_cost(item, bill)
        if item.unsupported is None:
            _check_metrics(item, [m for m in metrics if _is_about(m, item)])
    return items


def _rows(data: dict, key: str) -> list[dict]:
    rows = data.get(key)
    if rows is None:
        return []
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError(f"'{key}' must be a list of objects")
    return rows


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


# --- the resource itself ---

def _read_resource(resource: dict, folder: Path) -> ReviewItem:
    fields = {}
    for field in ("id", "name", "type", "region", "azureResourceId"):
        value = resource.get(field)
        if field == "region" and isinstance(value, str):
            # "East US" is written "eastus" by the price service, which knows no other form.
            value = "".join(value.split()).lower()
        if not isinstance(value, str) or not value:
            who = resource.get("name") or resource.get("id") or "without a name"
            raise ValueError(f"resource {who}: missing field '{field}'")
        fields[field] = value

    repo = resource.get("repoPath")
    user_facing = resource.get("userFacing")
    app_path = resource.get("appPath")
    auth = resource.get("functionsAuth")
    auth = "function" if auth is None else auth
    if auth not in ("function", "anonymous"):
        # A guess could open an app to everyone.
        raise ValueError(f"resource {fields['name']}: functionsAuth must be "
                         "'function' or 'anonymous'")

    function_app = function_inputs.is_function_app(resource)
    return ReviewItem(
        id=fields["id"], name=fields["name"], type=fields["type"],
        region=fields["region"],
        azure_resource_id=fields["azureResourceId"],
        **(_function_fields(resource) if function_app else _vm_fields(resource)),
        user_facing=user_facing if isinstance(user_facing, bool) else None,
        repo_path=folder / repo if isinstance(repo, str) and repo else None,
        app_path=app_path if isinstance(app_path, str) and app_path else None,
        functions_auth=auth,
        raw=resource)


def _vm_fields(resource: dict) -> dict:
    properties = _dict(resource.get("properties"))
    size = resource.get("vmSize")
    hardware_size = _dict(properties.get("hardwareProfile")).get("vmSize")
    size = size or hardware_size
    size = size if isinstance(size, str) else None
    size = next((known for known in vm_sizes() if _same(known, size)), size)
    windows, own_license, notes = _read_os(properties)
    return {"vm_size": size, "windows": windows, "own_windows_license": own_license,
            "notes": notes,
            "unsupported": _why_unsupported(resource, size, hardware_size)}


def _function_fields(resource: dict) -> dict:
    memory = _number(_dict(resource.get("properties")).get("instanceMemoryMB"))
    return {"kind": "function_app",
            "instance_memory_mb": int(memory) if memory in INSTANCE_CORES else None,
            "unsupported": function_inputs.why_unsupported(resource)}


def _why_unsupported(resource: dict, size, hardware_size) -> str | None:
    if not _same(resource["type"], VM_TYPE):
        return ("this version reviews only virtual machines and Function apps, "
                f"not {resource['type']}")
    if resource.get("deletedAt"):
        return "the resource has been deleted"
    if hardware_size and not _same(size, hardware_size):
        return f"vmSize ({size}) and hardwareProfile ({hardware_size}) disagree"
    if not size:
        return "the VM size is not given"
    if size not in vm_sizes():
        return f"VM size {size} is not in the size table"
    return None


def _read_os(properties: dict) -> tuple[bool, bool, list[str]]:
    """Is it Windows, does it bring its own licence, and any note for the report."""
    disk = _dict(_dict(properties.get("storageProfile")).get("osDisk"))
    os_type = disk.get("osType") or properties.get("osType")
    if not os_type:
        return False, False, ["operating system not given, priced as Linux"]
    if not _same(os_type, "Windows"):
        return False, False, []
    # Azure Hybrid Benefit: the licence is already owned, so only compute is billed.
    if str(properties.get("licenseType")).lower().startswith("windows_"):
        return True, True, ["Windows with its own licence, priced as Linux"]
    return True, False, []


def _check_duplicates(items: list[ReviewItem]) -> None:
    for field in ("id", "azure_resource_id"):
        seen = set()
        for item in items:
            value = getattr(item, field)
            if value.lower() in seen:
                raise ValueError(f"duplicate resource ID: {value}")
            seen.add(value.lower())


# --- the bill ---

def _find_bill(item: ReviewItem, costs: list[dict]) -> dict:
    rows = [row for row in costs
            if _same(row.get("azureResourceId"), item.azure_resource_id)]
    if len(rows) > 1:
        raise ValueError(f"two cost rows for resource {item.name}")
    return rows[0] if rows else {}


def _one_currency(bills: list[dict]) -> str:
    """One currency for the whole file, so that totals can be added up."""
    found = {str(bill.get("currency") or "USD").upper() for bill in bills if bill}
    if len(found) > 1:
        raise ValueError(f"mixed currencies in 'costs': {', '.join(sorted(found))}")
    return found.pop() if found else "USD"


def _monthly_cost(item: ReviewItem, bill: dict) -> float | None:
    cost = bill.get("monthlyCost")
    if isinstance(cost, (int, float)) and cost < 0:
        raise ValueError(f"negative cost for resource {item.name}")
    return _number(cost) or None     # a bill of 0 says nothing about the price


# --- the metrics ---

def _is_about(entry: dict, item: ReviewItem) -> bool:
    return (_same(entry.get("azureResourceId"), item.azure_resource_id)
            or _same(entry.get("resourceId"), item.id))


def _window(entry: dict) -> tuple[datetime, datetime] | None:
    """The entry's time window, or None when it cannot be read."""
    window = _dict(entry.get("window"))
    try:
        start, end = (datetime.fromisoformat(window[key]) for key in ("from", "to"))
        return (start, end) if start <= end else None
    except (KeyError, TypeError, ValueError):
        return None


def _hours(window: tuple[datetime, datetime] | None) -> float:
    return (window[1] - window[0]).total_seconds() / 3600 if window else 0


def _rank(entry: dict) -> tuple:
    """Which entry to use: a readable window, then the longest, then the newest."""
    window = _window(entry)
    if window is None:
        return (False,)
    end = window[1]
    # A time without a zone is taken as UTC, so that all ends can be compared.
    return True, _hours(window), end if end.tzinfo else end.replace(tzinfo=timezone.utc)


def _check_metrics(item: ReviewItem, entries: list[dict]) -> None:
    """Fill in the load, or say why the data is not enough."""
    entry = max(entries, key=_rank, default={})
    window = _window(entry)
    item.hours_of_data = _hours(window)
    if window:
        item.first_day, item.last_day = (moment.date() for moment in window)
    if item.hours_of_data < MIN_HOURS:
        item.missing.append(
            f"{int(item.hours_of_data)} hours of data, at least 7 days needed")

    metrics = entry.get("metrics")
    found = {str(m.get("name")): _dict(m.get("statistics"))
             for m in (metrics if isinstance(metrics, list) else [])
             if isinstance(m, dict) and m.get("available") is not False}
    if item.kind == "function_app":
        function_inputs.read_load(item, found)
    else:
        _check_vm(item, found)


def _check_vm(item: ReviewItem, found: dict) -> None:
    cpu_statistics = found.get("Percentage CPU", {})
    cpu = _number(cpu_statistics.get("p95"), 100)
    memory, memory_statistics = _memory_used(found, vm_sizes()[item.vm_size])
    for label, value, statistics in (("CPU", cpu, cpu_statistics),
                                     ("memory", memory, memory_statistics)):
        samples = _number(statistics.get("sampleCount"))
        if value is None or samples is None:
            item.missing.append(f"no {label} data")
        elif samples < MIN_SAMPLES:
            item.missing.append(
                f"only {samples:g} {label} samples, at least {MIN_SAMPLES} needed")

    if not item.missing:
        average, highest = _cpu_range(cpu_statistics, cpu)
        item.load = VmLoad(cpu_p95=cpu, memory_p99=memory, cpu_avg=average, cpu_max=highest,
                           network_p95_mbps=_network_mbps(item, found))


def _cpu_range(statistics: dict, p95: float) -> tuple[float | None, float | None]:
    """The average and the highest CPU: both, or neither when they cannot be true."""
    highest = _number(statistics.get("max"), 100)
    if highest is None or p95 > highest:
        return None, None
    average = _number(statistics.get("avg"), highest)
    return (None, None) if average is None else (average, highest)


def _memory_used(found: dict, size: VmSize) -> tuple[float | None, dict]:
    """Percent of memory used at the busiest moment, and the statistics it came from."""
    name = "Available Memory Percentage"
    total = 100
    if name not in found:
        name, total = "Available Memory Bytes", size.memory_gib * GIB
    statistics = found.get(name, {})
    lowest = statistics.get("p1")
    if lowest is None:
        lowest = statistics.get("min")
    lowest = _number(lowest, total)
    used = None if lowest is None else 100 - lowest / total * 100
    return used, statistics


def _network_mbps(item: ReviewItem, found: dict) -> float | None:
    """The busy outbound rate. Network is optional, so a bad figure only leaves a note."""
    statistics = found.get("Network Out Total")
    if statistics is None:
        return None
    sent = _number(statistics.get("p95"))
    samples = _number(statistics.get("sampleCount"))
    why = "no usable figure"
    if sent is not None and samples is not None:
        if samples < MIN_SAMPLES:
            why = f"only {samples:g} samples, at least {MIN_SAMPLES} needed"
        else:
            seconds = sample_interval(item.hours_of_data, samples)
            if seconds is None:
                why = "samples are less than a minute apart"
            else:
                rate = _number(float(sent) * 8 / 1e6 / seconds)
                if rate is not None:
                    return rate
    item.notes.append(f"network not checked: {why}")
    return None
