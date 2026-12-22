"""Rough Functions cost range for a VM, based on its CPU history.
Keep this file next to estimate_saving_tool.py."""
import csv, json, math
from datetime import datetime, timedelta, timezone
from statistics import median

from langchain_core.tools import tool
import estimate_saving_tool as base


def load_metrics(path: str) -> list:
    """Return sorted [(time, cpu%)]. Accepts CSV (timestamp,cpu_percent)
    or the JSON from `az monitor metrics list`."""
    with open(path, encoding="utf-8-sig") as f:
        if path.lower().endswith(".csv"):
            rows = [(r["timestamp"], r["cpu_percent"]) for r in csv.DictReader(f)]
        else:
            data = json.load(f)["value"][0]["timeseries"][0]["data"]
            rows = [(d["timeStamp"], d.get("average")) for d in data]
    points = sorted((datetime.fromisoformat(t.replace("Z", "+00:00")), float(c))
                    for t, c in rows if c is not None and c != "")
    if len(points) != len(rows) or any(not 0 <= c <= 100 for _, c in points):
        raise ValueError("Missing or invalid CPU percentage")
    return points


def cpu_profile(path, resource_id):
    """Return observed seconds, average, peak and optional raw samples."""
    if not path.lower().endswith(".csv"):
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
        if "metrics" in data:
            windows = [w for w in data["metrics"] if not resource_id or
                       w["azureResourceId"].lower() == resource_id.lower()]
            if len(windows) != 1:
                raise ValueError("Expected one matching VM metrics window")
            w = windows[0]
            matches = [m for m in w["metrics"] if m.get("available")
                       and m["name"] == "Percentage CPU" and m["unit"] == "Percent"
                       and m["aggregation"] == "Average" and m["namespace"].lower() == base.VM]
            if len(matches) != 1:
                raise ValueError("Expected one available Percentage CPU summary")
            stats = matches[0]["statistics"]
            start, end = (datetime.fromisoformat(w["window"][k].replace("Z", "+00:00"))
                          for k in ("from", "to"))
            avg, peak = stats["avg"], stats["max"]
            if end <= start or stats["sampleCount"] < 1 or not 0 <= stats["min"] <= avg <= peak <= 100:
                raise ValueError("Invalid CPU summary")
            return (end - start).total_seconds(), avg, peak, None
    points = load_metrics(path)
    if len(points) < 2:
        raise ValueError("Need at least two metric samples")
    steps = [(b[0] - a[0]).total_seconds() for a, b in zip(points, points[1:])]
    step = median(steps)
    if step <= 0 or any(t != step for t in steps):
        raise ValueError("Expected regular CPU samples without gaps or duplicates")
    values = [cpu for _, cpu in points]
    return step * len(values), sum(values) / len(values), max(values), values


@tool("estimate_functions_from_metrics_tool")
def estimate_functions_from_metrics_tool(
        metrics_path: str, vm_vcpus: int, vm_monthly_cost: float, region: str,
        avg_duration_seconds: float = 1.0, idle_cpu_percent: float = 5.0,
        instance_memory_mb: int = 2048, instance_vcpus: float = 1.0,
        currency: str = "USD", refresh_prices: bool = True,
        resource_id: str | None = None, hours_per_month: float = 730, example_rates: bool = False) -> dict:
    """Estimate a low-high monthly Flex Consumption cost for a VM's workload from
    its CPU history. A rough screening estimate, not a measured invocation count."""
    if min(vm_vcpus, instance_vcpus, instance_memory_mb, avg_duration_seconds, hours_per_month) <= 0:
        raise ValueError("Capacity, duration and hours must be positive")
    if not 0 <= idle_cpu_percent <= 100:
        raise ValueError("Invalid idle threshold")
    covered, avg, peak, samples = cpu_profile(metrics_path, resource_id)
    scale = vm_vcpus / (100 * instance_vcpus)
    # Clipping and rounding individual samples cannot be recovered from a mean.
    low_values, high_values = samples or [avg], samples or [peak]
    month = hours_per_month * 3600
    low = month * sum(max(cpu - idle_cpu_percent, 0) * scale for cpu in low_values) / len(low_values)
    high = month * sum(math.ceil(cpu * scale) for cpu in high_values
                       if cpu > idle_cpu_percent) / len(high_values)

    if refresh_prices:
        base.query_prices.cache_clear()
    if example_rates:
        if (region, currency) != ("eastus", "USD"):
            raise ValueError("Example rates only cover East US USD")
        gb_price, exec_price = 0.000026, 0.0000004
    else:
        gb_price = base.function_unit_price(region, "flex", "Execution Time", currency)
        exec_price = base.function_unit_price(region, "flex", "Total Executions", currency)
    free_execs, free_gbs = base.GRANTS["flex"]
    duration = max(avg_duration_seconds, 1.0)

    def scenario(seconds):
        executions = seconds / duration
        gbs = seconds * instance_memory_mb / 1024
        cost = (max(gbs - free_gbs, 0) * gb_price
                + max(executions - free_execs, 0) * exec_price)
        return {"equivalent_executions": round(executions), "gb_seconds": round(gbs),
                "functions_cost": round(cost, 2),
                "saving": round(vm_monthly_cost - cost, 2)}

    return {"hours_of_data": covered / 3600, "avg_cpu": avg, "peak_cpu": peak,
            "days_of_data": round(covered / 86400, 1),
            "low_usage": scenario(low), "high_usage": scenario(high),
            "note": ("Summary scenarios use average above idle and sustained peak. "
                     if samples is None else "") + "Estimated from CPU only. I/O waiting, memory needs and "
                    "request counts are not visible in this metric."}


if __name__ == "__main__":
    print(json.dumps(estimate_functions_from_metrics_tool.invoke({
        "metrics_path": "metrics.csv", "vm_vcpus": 4,
        "vm_monthly_cost": 140.16, "region": "eastus"}), indent=2))