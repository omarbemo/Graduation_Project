"""Live Azure retail prices (no API key needed)."""
import re
import time
from functools import lru_cache

import requests

API = "https://prices.azure.com/api/retail/prices"
HOURS_PER_MONTH = 730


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
    """Cheapest pay-as-you-go price per hour. Raises LookupError if there is none."""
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
