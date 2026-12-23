"""Live Azure retail prices (no API key needed)."""
import re
import time
from dataclasses import dataclass
from functools import lru_cache

import requests

API = "https://prices.azure.com/api/retail/prices"
HOURS_PER_MONTH = 730


@dataclass(frozen=True)
class FunctionPrices:
    """Flex Consumption, on demand."""
    gb_second: float
    execution: float                       # one execution


class NoPrice(LookupError):
    """The price list has no price for what was asked.

    Its own class, so that a KeyError from a bug is not reported as a missing price.
    """


@lru_cache(maxsize=256)
def query_prices(odata_filter: str, currency: str) -> tuple:
    """Fetch all pages. Cached for the life of the process."""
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
    """Cheapest pay-as-you-go price per hour. Raises NoPrice if there is none."""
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
        raise NoPrice(f"No pay-as-you-go price for {size} in {region}")
    return min(matches)


# From `function_unit_price` of the estimator on the Migration branch, Flex only.
def function_prices(region: str, currency: str) -> FunctionPrices:
    """What running a function costs. Raises NoPrice when a price is missing."""
    items = query_prices(
        f"serviceName eq 'Functions' and armRegionName eq '{region}'", currency)

    def unit_price(meter: str) -> float:
        found = []
        for i in items:
            # A price of 0 is the free monthly amount, which the caller subtracts.
            if (i["productName"] != "Flex Consumption" or i["skuName"] != "On Demand"
                    or meter not in i["meterName"] or i["retailPrice"] <= 0):
                continue
            # The price is for "10" or "1 GB Second" at a time.
            amount = re.match(r"\s*(\d+(?:\.\d+)?)\s*([KM]?)", i["unitOfMeasure"])
            if not amount:
                continue
            number, scale = amount.groups()
            units = float(number) * {"": 1, "K": 1e3, "M": 1e6}[scale]
            found.append(round(i["retailPrice"] / units, 12))     # no float dust
        if not found:
            raise NoPrice(f"No '{meter}' price for Flex Consumption in {region}")
        return max(found)

    return FunctionPrices(gb_second=unit_price("Execution Time"),
                          execution=unit_price("Total Executions"))
