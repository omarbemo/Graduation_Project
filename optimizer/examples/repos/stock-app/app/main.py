"""The made-up stock app that runs on stock-vm-11."""
import os

import requests
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI

from app.report import send_report

app = FastAPI()
scheduler = BackgroundScheduler()
scheduler.add_job(send_report, "interval", minutes=15)
scheduler.start()


@app.get("/health")
def health():
    return {"status": "healthy"}


@app.get("/stock/{product}")
def stock(product: int):
    reply = requests.get(f"{os.environ['WAREHOUSE_URL']}/products/{product}", timeout=10)
    reply.raise_for_status()
    return reply.json()
