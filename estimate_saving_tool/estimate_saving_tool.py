"""LangChain tool: estimate monthly Azure savings between two resource snapshots.

pip install langchain-core requests pydantic
"""
import csv
import json
import re
import time
from functools import lru_cache
from typing import Optional

import requests
from langchain_core.tools import tool
from pydantic import BaseModel, Field

API = "https://prices.azure.com/api/retail/prices"
VM = "microsoft.compute/virtualmachines"
# (free executions, free GB-s) per subscription per month. The API does not
# apply these for you; check the Functions pricing page if they change.
GRANTS = {"consumption": (1_000_000, 400_000), "flex": (250_000, 100_000)}


# ---------- live prices ----------
@lru_cache(maxsize=256)
def query_prices(odata_filter: str, currency: str) -> tuple:
    """Fetch all pages. Cached for the life of one tool call (cleared at start)."""
    items, url = [], API
    params = {"api-version": "2023-01-01-preview", "meterRegion": "'primary'",
              "currencyCode": f"'{currency}'", "$filter": odata_filter}
    while url:
        # 429 means "too many requests": wait, then try the same page again.
        for attempt in range(6):
            r = requests.get(url, params=params, timeout=30)
            if r.status_code != 429 or attempt == 5:
                break
            wait = r.headers.get("Retry-After", "")
            time.sleep(int(wait) if wait.isdigit() else min(5 * 2 ** attempt, 60))
        r.raise_for_status()
        data = r.json()
        items += data["Items"]
        url, params = data.get("NextPageLink"), None
    return tuple(items)


def vm_hourly(size: str, region: str, windows: bool, currency: str) -> float:
    items = query_prices(
        f"serviceName eq 'Virtual Machines' and armRegionName eq '{region}' "
        f"and armSkuName eq '{size}' and priceType eq 'Consumption'", currency)
    matches = [
        i["retailPrice"] for i in items
        if i.get("type") == "Consumption"
        and ("Windows" in i["productName"]) == windows
        and "Cloud Services" not in i["productName"]
        and not re.search("Spot|Low Priority", i["skuName"])
    ]
    if not matches:
        raise LookupError(f"No pay-as-you-go price for {size} in {region}")
    return min(matches)


def function_unit_price(region: str, plan: str, meter: str, currency: str) -> float:
    """Price per ONE GB-s or ONE execution."""
    items = query_prices(
        f"serviceName eq 'Functions' and armRegionName eq '{region}'", currency)
    found = []
    for i in items:
        label = f"{i['productName']} {i['skuName']} {i['meterName']}".lower()
        if meter.lower() not in label or "always ready" in label:
            continue
        is_flex = "flex" in label or "on demand" in label
        if is_flex != (plan == "flex") or "premium" in label or i["retailPrice"] <= 0:
            continue
        m = re.match(r"\s*([\d.]+)\s*([KM]?)", i["unitOfMeasure"])
        units = float(m[1]) * {"": 1, "K": 1e3, "M": 1e6}[m[2]] if m else 1
        found.append(i["retailPrice"] / units)
    if not found:
        raise LookupError(f"No '{meter}' meter for {plan} Functions in {region}")
    return max(found)


# ---------- input parsing ----------
def load_resources(path: str) -> dict:
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    if isinstance(data, dict):
        key = next((k for k in ("resources", "data", "value") if k in data), None)
        if key is None:
            raise ValueError(f"{path}: expected a list or a resources/data/value key")
        data = data[key]
    resources = {}
    for r in data:
        rid = (r.get("azureResourceId") or r.get("id") or f"{r['type']}/{r['name']}").lower()
        if rid in resources:
            raise ValueError(f"Duplicate resource {rid}")
        resources[rid] = r
        if not r.get("location") and r.get("region"):
            r["location"] = r["region"]
    return resources


def load_costs(path: str, currency: str) -> tuple:
    """Return ({resource id: cost}, total). Accepts Cost Analysis CSV or JSON rows."""
    with open(path, encoding="utf-8-sig") as f:
        if path.lower().endswith(".csv"):
            rows = list(csv.DictReader(f))
        else:
            rows = json.load(f)
            if isinstance(rows, dict):
                rows = rows.get("data") or rows.get("value") or []
    costs, total = {}, 0.0
    wanted = ["costusd", "cost", "pretaxcost"] if currency == "USD" else ["cost", "pretaxcost"]
    for row in rows:
        row = {k.lower().replace(" ", ""): v for k, v in row.items()}
        key = next((k for k in wanted if k in row), None)
        rid = row.get("resourceid") or row.get("resource") or row.get("id")
        if key is None or not rid:
            raise ValueError(f"Cost rows need a resource id and one of {wanted}")
        value = float(str(row[key]).replace(",", ""))
        costs[rid.lower()] = costs.get(rid.lower(), 0.0) + value
        total += value
    if not rows:
        raise ValueError("Cost breakdown is empty")
    return costs, total


def vm_info(r: dict) -> tuple:
    p = r.get("properties") or r
    size = (p.get("hardwareProfile") or {}).get("vmSize") or r.get("vmSize")
    if r.get("vmSize") and size != r["vmSize"]:
        raise ValueError("Conflicting vmSize fields")
    if not size:
        raise LookupError("VM size missing (export with `az vm list`, not `az resource list`)")
    os_type = ((p.get("storageProfile") or {}).get("osDisk") or {}).get("osType", "Linux")
    license_type = p.get("licenseType") or r.get("licenseType") or ""
    windows = os_type.lower() == "windows" and not license_type.startswith("Windows_")
    return size, (r.get("location") or r["region"]).lower().replace(" ", ""), windows


# ---------- the tool ----------
def resize_projection(current, old_rate, new_rate):
    if old_rate <= 0 or new_rate <= 0:
        raise ValueError("Expected positive hourly rates")
    return current * new_rate / old_rate


class VmMetrics(BaseModel):
    metrics_path: str = Field(description="CPU history of the VM (CSV, Azure Monitor or resource summary JSON)")
    vm_vcpus: int = Field(gt=0)


class FunctionReplacement(BaseModel):
    executions_per_month: int = Field(ge=0)
    avg_duration_seconds: float = Field(gt=0)
    memory_mb: int = Field(gt=0, description="Memory used (consumption) or instance size (flex)")
    plan: str = Field(default="flex", pattern="^(flex|consumption)$")


class SavingInput(BaseModel):
    original_path: str = Field(description="JSON file of resources as fetched from Azure")
    modified_path: str = Field(description="JSON file of resources after the changes")
    cost_breakdown_path: str = Field(description="Last month's cost per resource (CSV or JSON)")
    function_replacements: Optional[dict[str, FunctionReplacement]] = Field(
        default=None, description="Removed VM name -> expected Azure Functions workload")
    vm_metrics: Optional[dict[str, VmMetrics]] = Field(
        default=None, description="VM name moving to Functions -> its CPU metrics")
    currency: str = "USD"
    hours_per_month: float = Field(default=730, gt=0)


@tool("estimate_saving_tool", args_schema=SavingInput)
def estimate_saving_tool(original_path: str, modified_path: str, cost_breakdown_path: str,
                         function_replacements: Optional[dict] = None,
                         currency: str = "USD", hours_per_month: float = 730,
                         vm_metrics: Optional[dict] = None) -> dict:
    """Estimate monthly Azure savings from resizing, removing, or replacing VMs with
    Functions, using live Azure retail prices and last month's actual costs."""
    query_prices.cache_clear()
    old, new = load_resources(original_path), load_resources(modified_path)
    costs, total_bill = load_costs(cost_breakdown_path, currency)
    replacements = {k.lower(): v for k, v in (function_replacements or {}).items()}
    changes, warnings, used = [], [], set()
    # VMs moving to Functions that we only have CPU history for.
    metrics = {k.lower(): v for k, v in (vm_metrics or {}).items()}
    for key in replacements.keys() | metrics.keys():
        matches = [rid for rid, r in old.items() if r["type"].lower() == VM and r["name"].lower() == key]
        if len(matches) != 1 or matches[0] in new:
            raise ValueError(f"Replacement {key} must identify exactly one removed VM")
    low_diff = [0, 0.0]  # high minus low case: executions, GB-s
    usage = {p: [0, 0.0, None] for p in GRANTS}  # executions, GB-s, region

    def record(name, change, current, projected, basis):
        changes.append({"resource": name, "change": change, "current_cost": round(current, 2),
                        "projected_cost": round(projected, 2),
                        "saving": round(current - projected, 2), "basis": basis})

    for rid, r in old.items():
        name, rtype, after = r["name"], r["type"].lower(), new.get(rid)
        actual = costs.get(rid)
        try:
            if after is None:
                rep = replacements.get(name.lower()) if rtype == VM else None
                current, basis = actual, "input bill"
                if current is None:
                    if rtype != VM:
                        warnings.append(f"{name}: removed but has no cost row; not counted")
                        continue
                    raise ValueError(f"{name}: missing bill row for removed VM")
                m = metrics.get(name.lower()) if rtype == VM else None
                if rep is None and m is not None:
                    # No measured workload: call the metrics tool automatically.
                    from estimate_from_metrics_tool import estimate_functions_from_metrics_tool
                    m = VmMetrics.model_validate(m)
                    region = r["location"].lower().replace(" ", "")
                    est = estimate_functions_from_metrics_tool.invoke({
                        "metrics_path": m.metrics_path, "vm_vcpus": m.vm_vcpus,
                        "vm_monthly_cost": current, "region": region, "currency": currency,
                        "resource_id": rid, "hours_per_month": hours_per_month, "refresh_prices": False})  # keep prices already fetched
                    warnings.append(f"{name}: {est['hours_of_data']} hours. {est['note']}")
                    high, low = est["high_usage"], est["low_usage"]
                    # Totals use the HIGH case, so savings are not the optimistic ones.
                    u = usage["flex"]
                    for i, key in enumerate(("equivalent_executions", "gb_seconds")):
                        u[i] += high[key]
                        low_diff[i] += high[key] - low[key]
                    if u[2] and u[2] != region:
                        raise ValueError("Separate regions require separate Functions pricing")
                    u[2] = region
                    used.add(name.lower())
                    record(name, "replaced by Functions (estimated from CPU)", current, 0, basis)
                    continue
                if rep is None:
                    record(name, "removed", current, 0, basis)
                    continue
                rep = FunctionReplacement.model_validate(rep)
                region = r["location"].lower().replace(" ", "")
                # Billing floors: consumption 128 MB / 100 ms; flex 1000 ms minimum.
                seconds = max(rep.avg_duration_seconds, 1.0 if rep.plan == "flex" else 0.1)
                gbs = rep.executions_per_month * seconds * max(rep.memory_mb, 128) / 1024
                u = usage[rep.plan]
                u[0] += rep.executions_per_month
                u[1] += gbs
                if u[2] and u[2] != region:
                    raise ValueError("Separate regions require separate Functions pricing")
                u[2] = region
                used.add(name.lower())
                record(name, f"replaced by Functions ({rep.plan})", current, 0,
                       f"{basis}; Functions cost listed separately")
            elif rtype == VM:
                size, region, win = vm_info(r)
                new_size, new_region, new_win = vm_info(after)
                if (size, region, win) == (new_size, new_region, new_win):
                    continue
                if actual is None:
                    raise ValueError(f"{name}: missing bill row for resized VM")
                p_old = vm_hourly(size, region, win, currency)
                p_new = vm_hourly(new_size, new_region, new_win, currency)
                current, projected, basis = actual, resize_projection(actual, p_old, p_new), "input bill x price ratio"
                record(name, f"{size} -> {new_size}", current, projected, basis)
            elif any(r.get(k) != after.get(k) for k in ("sku", "kind", "location", "properties")):
                warnings.append(f"{name}: {r['type']} changed; this type is not priced yet")
        except (LookupError, requests.RequestException) as e:
            raise ValueError(f"{name}: cannot estimate ({e})") from e

    extra_saving = 0.0  # additional saving if the low-usage case happens
    for plan, (execs, gbs, region) in usage.items():
        if region is None:
            continue
        free_execs, free_gbs = GRANTS[plan]
        try:
            cost = (max(execs - free_execs, 0)
                    * function_unit_price(region, plan, "Total Executions", currency)
                    + max(gbs - free_gbs, 0)
                    * function_unit_price(region, plan, "Execution Time", currency))
            record(f"Azure Functions ({plan})", "added", 0, cost, f"live price, {region}")
            if plan == "flex" and low_diff[1]:
                low_cost = (max(execs - low_diff[0] - free_execs, 0)
                            * function_unit_price(region, plan, "Total Executions", currency)
                            + max(gbs - low_diff[1] - free_gbs, 0)
                            * function_unit_price(region, plan, "Execution Time", currency))
                extra_saving = cost - low_cost
        except (LookupError, requests.RequestException) as e:
            raise ValueError(f"Cannot estimate savings without {plan} pricing") from e

    for name in (replacements.keys() | metrics.keys()) - used:
        warnings.append(f"Replacement '{name}' did not match any removed VM")
    for rid in new.keys() - old.keys():
        warnings.append(f"{new[rid]['name']}: new {new[rid]['type']}; its cost is not included")

    saving = sum(c["saving"] for c in changes)
    return {"currency": currency, "last_month_total": round(total_bill, 2),
            "projected_monthly_total": round(total_bill - saving, 2),
            "estimated_monthly_saving": round(saving, 2),
            "estimated_annual_saving": round(saving * 12, 2),
            "saving_percent": round(100 * saving / total_bill, 1) if total_bill else None,
            "saving_range": [round(saving, 2), round(saving + extra_saving, 2)],
            "changes": changes, "warnings": warnings}


if __name__ == "__main__":
    print(json.dumps(estimate_saving_tool.invoke({
        "original_path": "original.json",
        "modified_path": "modified.json",
        "cost_breakdown_path": "costs.csv",
        "vm_metrics": {"vm-report": {"metrics_path": "metrics.csv", "vm_vcpus": 2}},
    }), indent=2))
