import pytest

from optimizer import prices
from optimizer.prices import query_prices, vm_hourly


@pytest.fixture(autouse=True)
def fresh_cache():
    query_prices.cache_clear()
    yield
    query_prices.cache_clear()


class Response:
    def __init__(self, items=(), next_link=None, status_code=200, headers=None):
        self.status_code = status_code
        self.headers = headers or {}
        self.body = {"Items": list(items), "NextPageLink": next_link}

    def raise_for_status(self):
        assert self.status_code == 200, f"HTTP {self.status_code}"

    def json(self):
        return self.body


@pytest.fixture
def fake_api(monkeypatch):
    """Serve the given responses in order (a list of items means one page).

    Returns the list of requested URLs."""
    def install(*responses):
        queue = [r if isinstance(r, Response) else Response(r) for r in responses]
        calls = []

        def get(url, params=None, timeout=None):
            calls.append(url)
            return queue.pop(0)

        monkeypatch.setattr("optimizer.prices.requests.get", get)
        return calls

    return install


def item(price, product="Virtual Machines Dsv5 Series", sku="D4s v5"):
    return {"retailPrice": price, "productName": product, "skuName": sku, "type": "Consumption"}


def test_vm_hourly_ignores_windows_spot_and_low_priority(fake_api):
    fake_api([item(0.192), item(0.40, product="Virtual Machines Dsv5 Series Windows"),
              item(0.02, sku="D4s v5 Spot"), item(0.03, sku="D4s v5 Low Priority")])
    assert vm_hourly("Standard_D4s_v5", "eastus", False, "USD") == 0.192


def test_follows_next_page(fake_api):
    next_link = prices.API + "?$skip=1"
    calls = fake_api(Response([item(0.1)], next_link=next_link), [item(0.2)])
    assert len(query_prices("armRegionName eq 'eastus'", "USD")) == 2
    assert calls == [prices.API, next_link]


def test_waits_and_retries_on_429(fake_api, monkeypatch):
    waits = []
    monkeypatch.setattr("optimizer.prices.time.sleep", waits.append)
    calls = fake_api(Response(status_code=429, headers={"Retry-After": "0"}), [item(0.192)])
    assert query_prices("armRegionName eq 'eastus'", "USD") == (item(0.192),)
    assert len(calls) == 2
    assert waits == [0]


def test_no_price_raises_lookup_error(fake_api):
    fake_api([])
    with pytest.raises(LookupError, match="Standard_X"):
        vm_hourly("Standard_X", "eastus", False, "USD")


@pytest.mark.parametrize("windows, price", [(False, 0.19), (True, 0.38)])
def test_only_valid_prices_of_the_asked_system_count(fake_api, windows, price):
    linux, win = "Virtual Machines Dsv5 Series", "Virtual Machines Dsv5 Series Windows"
    ignored = [
        other
        for product in (linux, win)
        for other in (item(0.01, product=product.replace("Virtual Machines", "Cloud Services")),
                      item(0.02, product=product, sku="D4s v5 Spot"),
                      item(0.03, product=product, sku="D4s v5 Low Priority"),
                      {**item(0.04, product=product), "type": "DevTestConsumption"})]
    fake_api([item(0.20), item(0.40, product=win), *ignored,
              item(0.19), item(0.38, product=win)])
    assert vm_hourly("Standard_D4s_v5", "eastus", windows, "USD") == price
