"""Write the complete proposed inventory in the input format."""
import json
from copy import deepcopy
from pathlib import Path

EXAMPLE = Path(__file__).resolve().parent / "example"
RESIZES = {"b7560491-2fc8-4ff6-9a43-f991178026c5": "Standard_D2s_v5"}


def proposed_inventory(inventory, resizes):
    proposed = {"resources": deepcopy(inventory["resources"])}
    for resource in proposed["resources"]:
        resource.pop("availableMetrics", None)
        resource.pop("metricsCollectedAt", None)
        size = resizes.get(resource.get("id"))
        if size is None:
            continue
        if resource["type"].lower() != "microsoft.compute/virtualmachines":
            raise ValueError("Only virtual machines can be resized")
        resource["vmSize"] = size
        resource.setdefault("properties", {}).setdefault("hardwareProfile", {})["vmSize"] = size
    return proposed


# East US Linux PAYG retail snapshot for the offline example.
RATES = {"Standard_D4s_v5": (4, 0.192), "Standard_D2s_v5": (2, 0.096)}


def explain(original, proposed, directory):
    from estimate_saving_tool import load_costs, resize_projection, vm_info
    from estimate_from_metrics_tool import cpu_profile

    costs, total = load_costs(str(directory / "model_bill.csv"), "USD")
    changes = []
    for before, after in zip(original["resources"], proposed["resources"], strict=True):
        if before.get("vmSize") == after.get("vmSize"):
            continue
        rid = before["azureResourceId"]
        size, region, windows = vm_info(before)
        target = after["vmSize"]
        if region != "eastus" or windows or size not in RATES or target not in RATES:
            raise ValueError("Update the example rates for this region, OS or size")
        cores, rate = RATES[size]
        new_cores, new_rate = RATES[target]
        current = costs[rid.lower()]
        projected = round(resize_projection(current, rate, new_rate), 2)
        seconds, avg, peak, _ = cpu_profile(str(directory / "metrics.json"), rid)
        expected = peak * cores / new_cores
        reason = (f"CPU averaged {avg:g}% and peaked at {peak:g}% over {seconds/3600:g} hours. "
                  f"With the same workload and linear scaling, the observed peak would use "
                  f"about {expected:g}% of {new_cores} vCPUs instead of {peak:g}% of {cores}.")
        if expected >= 100:
            reason += " The projected peak leaves no spare capacity. Reconsider this proposal."
        saving = round(current - projected, 2)
        changes.append(dict(azureResourceId=rid, name=before["name"], field="vmSize",
                            before=size, after=target, reason=reason,
                            currentHourlyRate=rate, proposedHourlyRate=new_rate,
                            currentMonthlyCost=round(current, 2), proposedMonthlyCost=projected,
                            monthlySaving=saving, annualSaving=round(12 * saving, 2)))
    saved = round(sum(c["monthlySaving"] for c in changes), 2)
    return dict(currency="USD", currentMonthlyCost=round(total, 2),
                proposedMonthlyCost=round(total-saved, 2), monthlySaving=saved,
                annualSaving=round(saved * 12, 2), changes=changes,
                basis="Illustrative East US Linux compute bill for 730 hours. The estimate multiplies "
                      "the current cost by the proposed hourly rate divided by the current rate. "
                      "Runtime and discounts are assumed unchanged.",
                caution="The short CPU sample cannot establish production capacity. Check memory, "
                        "disk throughput and latency over a representative traffic cycle before resizing.")


def generate(directory=EXAMPLE):
    original = json.loads((directory / "resources.json").read_text(encoding="utf-8"))
    proposed = proposed_inventory(original, RESIZES)
    details = explain(original, proposed, directory)
    for name, data in [("modified", proposed), ("changes", details)]:
        (directory / f"{name}.json").write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    generate()
