import os
from fastapi import FastAPI

app = FastAPI()


@app.get("/health")
def health():
    return {"status": "healthy"}


@app.get("/orders")
def orders():
    return [{"id": 1, "product": "Laptop"}]


def connection_settings():
    return dict(host=os.getenv("DATABASE_HOST"), port=int(os.environ["DATABASE_PORT"]),
                user=os.getenv("DATABASE_USER"), password=os.environ.get("DATABASE_PASSWORD"))
