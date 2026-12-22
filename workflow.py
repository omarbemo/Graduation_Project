"""LangGraph orchestration for the Azure VM resize review."""
import argparse
import json
import sys
from pathlib import Path
from typing import TypedDict
from urllib.parse import quote

import requests
from langgraph.graph import StateGraph, START, END

ROOT = Path(__file__).resolve().parent
EST = ROOT / "estimate_saving_tool"
sys.path.insert(0, str(EST))
sys.path.insert(0, str(ROOT / "Mini-RAG/src"))
import migration
from run_example import proposed_inventory, explain, RESIZES
from pdf_generator_tool.generate_report import report


class State(TypedDict, total=False):
    directory: str
    output: str
    resizes: dict[str, str]
    project: str
    api: str
    knowledge: str
    proposed: dict
    details: dict
    files: dict[str, str]
    migrate: str
    repo: str
    locator: str
    locator_url: str
    target: str
    vcpus: int
    example_rates: bool
    vm: dict
    candidates: list[str]
    analysis: dict
    requirements_hash: str
    code: dict[str, str]
    plan: dict
    configuration: dict


def estimate(state):
    directory = Path(state["directory"])
    original = json.loads((directory / "resources.json").read_text())
    targets = state.get("resizes", RESIZES)
    missing = set(targets) - {r.get("id") for r in original["resources"]}
    if missing:
        raise ValueError(f"Unknown resize IDs: {sorted(missing)}")
    proposed = proposed_inventory(original, targets)
    return {"proposed": proposed, "details": explain(original, proposed, directory)}


def local_search(path, queries):
    from mini_rag.stores.sparse.providers import Bm25Provider
    from qdrant_client import QdrantClient, models

    paragraphs = [s.strip() for s in path.read_text().split("\n\n")
                  if s.strip() and not s.strip().startswith("#")]
    encoder = Bm25Provider()
    db = QdrantClient(":memory:")
    try:
        db.create_collection("knowledge", vectors_config={}, sparse_vectors_config={
            "bm25": models.SparseVectorParams(modifier=models.Modifier.IDF)})
        vectors = encoder.encode_docs(paragraphs)
        if vectors:
            db.upsert("knowledge", [models.PointStruct(id=i, vector={"bm25": v})
                                    for i, v in enumerate(vectors)])
        results = []
        for query in queries:
            hits = db.query_points("knowledge", query=encoder.encode_query(query),
                                   using="bm25", limit=1).points
            results.append([dict(source=f"{path.name}, passage {h.id+1}",
                                 text=paragraphs[h.id]) for h in hits if h.score > 0])
        return results
    finally:
        db.close()


def remote_search(state, query):
    project = state["project"]
    url = state.get("api", "http://127.0.0.1:8000").rstrip("/")
    response = requests.post(f"{url}/api/v1/nlp/index/search/{quote(project, safe='')}",
                             json={"text": query, "limit": 1, "rerank": True}, timeout=60)
    response.raise_for_status()
    return [dict(source=f"Mini-RAG {project}, chunk {hit.get('id') or 'unknown'}",
                 text=hit["text"]) for hit in response.json()["results"][:1]]


def retrieve(state):
    details = dict(state["details"])
    changes = details["changes"]
    if state.get("migrate"):
        queries = ["FastAPI HTTP Azure Functions ASGI migration authentication storage cold start"]
    else:
        queries = [f"Azure VM resize {c['before']} to {c['after']} CPU peak memory latency "
                   "disk production workload capacity" for c in changes]
    if state.get("project"):
        evidence = [remote_search(state, q) for q in queries]
    else:
        evidence = local_search(Path(state.get("knowledge") or (ROOT / ("migration_example/guide.md" if state.get("migrate") else "resize_guidance.md"))), queries)
    details["changes"] = [dict(c, references=refs) for c, refs in zip(changes, evidence, strict=True)]
    return {"details": details}


def publish(state):
    out = Path(state["output"])
    out.mkdir(parents=True, exist_ok=True)
    files = {key: out / name for key, name in
             [("modified", "modified.json"), ("changes", "changes.json"), ("report", "report.pdf")]}
    for key, value in [("modified", state["proposed"]), ("changes", state["details"])]:
        files[key].write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
    report(Path(state["directory"]) / "resources.json", files["modified"], files["changes"], files["report"])
    return {"files": {k: str(v) for k, v in files.items()}}


builder = StateGraph(State)
builder.add_node("estimate_savings", estimate)
builder.add_node("mini_rag", retrieve)
builder.add_node("generate_pdf", publish)
migration_nodes = [
    ("locate", migration.locate), ("analyze", migration.analyze),
    ("generate_code", migration.generate_code), ("estimate_migration", migration.estimate_migration),
    ("migration_guidance", retrieve), ("execution_plan", migration.plan),
    ("package", migration.publish_migration)]
for name, fn in migration_nodes:
    builder.add_node(name, fn)
for left,right in zip(migration_nodes,migration_nodes[1:]):
    builder.add_edge(left[0],right[0])
builder.add_edge("package",END)
builder.add_conditional_edges(START, lambda s: "locate" if s.get("migrate") else "estimate_savings",
                              ["locate","estimate_savings"])
builder.add_conditional_edges("estimate_savings",
    lambda s: "mini_rag" if s["details"]["changes"] else "generate_pdf",
    ["mini_rag", "generate_pdf"])
builder.add_edge("mini_rag", "generate_pdf")
builder.add_edge("generate_pdf", END)
graph = builder.compile()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", default=str(EST / "example"))
    parser.add_argument("--output", default=str(ROOT / "output"))
    parser.add_argument("--resizes", type=json.loads, default=RESIZES, help="JSON object mapping VM UUID to target size")
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--project", help="Indexed Mini-RAG project ID")
    mode.add_argument("--knowledge")
    parser.add_argument("--migrate", help="Source VM UUID")
    parser.add_argument("--repo")
    parser.add_argument("--target")
    parser.add_argument("--vcpus",type=int)
    parser.add_argument("--example-rates",action="store_true")
    locator = parser.add_mutually_exclusive_group()
    locator.add_argument("--locator",help="LocatorResult JSON path")
    locator.add_argument("--locator-url",help="Local locator base URL")
    args = parser.parse_args()
    if args.migrate and not (args.repo and args.target and (args.locator or args.locator_url)):
        parser.error("Migration needs --repo, --target and --locator or --locator-url")
    if args.migrate and args.output == str(ROOT / "output"):
        args.output = str(ROOT / "output" / "migration")
    result = graph.invoke(vars(args))
    print(json.dumps(result["files"], indent=2))
