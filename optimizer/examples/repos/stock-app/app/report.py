import os

import requests


def send_report():
    """Tells the buyers which products run low."""
    warehouse = requests.get(f"{os.environ['WAREHOUSE_URL']}/low", timeout=10)
    warehouse.raise_for_status()
    requests.post(os.environ["BUYERS_URL"], json=warehouse.json(), timeout=10)
