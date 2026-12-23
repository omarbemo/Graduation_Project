"""The made-up product search that runs as search-fn-14."""
import json
import os

import azure.functions as func
import requests

app = func.FunctionApp(http_auth_level=func.AuthLevel.FUNCTION)


def products():
    reply = requests.get(f"{os.environ['CATALOGUE_URL']}/products", timeout=10)
    reply.raise_for_status()
    return reply.json()


@app.route(route="search", methods=["GET"])
def search(request: func.HttpRequest) -> func.HttpResponse:
    words = request.params.get("q", "").lower().split()
    found = [p for p in products() if all(word in p["name"].lower() for word in words)]
    return func.HttpResponse(json.dumps(found[:20]), mimetype="application/json")


@app.route(route="suggest", methods=["GET"])
def suggest(request: func.HttpRequest) -> func.HttpResponse:
    start = request.params.get("q", "").lower()
    names = sorted(p["name"] for p in products() if p["name"].lower().startswith(start))
    return func.HttpResponse(json.dumps(names[:5]), mimetype="application/json")
