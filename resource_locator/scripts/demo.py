"""Try the locator with no Azure account and no customer repo.

Uses the sample resource + sample repo from tests/locator/fixtures.

  uv run python scripts/demo.py                  # fake LLM, no key needed
  GROQ_API_KEY=... uv run --with langchain-groq python scripts/demo.py --list-models
  GROQ_API_KEY=... uv run --with langchain-groq python scripts/demo.py --llm groq --model <id>
  uv run --with langchain-ollama python scripts/demo.py --llm ollama
  OPENROUTER_API_KEY=... uv run --with langchain-openai python scripts/demo.py --llm openrouter
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from ai_service.llm import KINDS, load_dotenv, make_llm
from ai_service.locator.agent import locate
from ai_service.locator.graph import NullGraph, RepowiseGraph
from ai_service.locator.mini_rag_retriever import build_retriever_from_env
from ai_service.locator.models import ResourceContext

ROOT = Path(__file__).resolve().parent.parent


load_dotenv(ROOT / ".env")

FIX = Path(__file__).resolve().parent.parent / "tests" / "locator" / "fixtures"


def category_for(rtype: str, kind: str) -> str:
    """Map an Azure resource type (+ kind) to the locator's category names."""
    t, k = rtype.lower(), (kind or "").lower()
    if t == "microsoft.web/sites":
        return "function_app" if "functionapp" in k else "app_service"
    if t == "microsoft.compute/virtualmachines":
        return "virtual_machine"
    return t.rsplit("/", 1)[-1]  # no category globs: IaC globs + name search only


def load_resource(path: Path) -> dict:
    """Accept our backend JSON or raw `az resource show` output."""
    raw = json.loads(path.read_text())
    if "azureResourceId" in raw:  # already backend shape
        return raw
    return {  # az CLI shape: id, name, type, kind, location, resourceGroup, tags
        "id": raw["id"],
        "azureResourceId": raw["id"],
        "name": raw["name"],
        "type": raw["type"],
        "category": category_for(raw["type"], raw.get("kind")),
        "resourceGroup": raw.get("resourceGroup") or raw["id"].split("/")[4],
        "region": raw.get("location", ""),
        "tags": raw.get("tags") or {},
        "properties": raw.get("properties") or {},
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", choices=KINDS, default="fake")
    ap.add_argument("--model", help="model id (default: the provider's own)")
    ap.add_argument("--list-models", action="store_true", help="groq: print model ids your key can use, then exit")
    ap.add_argument("--resource", help="resource JSON file: backend shape or `az resource show` output")
    ap.add_argument("--name", help="override the resource name (default sample: orders-func)")
    ap.add_argument("--repo", help="your own repo path (default: sample repo copy)")
    ap.add_argument("--intent", default="convert VM to Azure Functions")
    ap.add_argument("--no-inferred", action="store_true",
                    help="turn off the inferred search (name templates + LLM search) when the name is not found")
    ap.add_argument("--rag", action="store_true", help="use the Mini-RAG semantic retriever")
    a = ap.parse_args()

    if a.list_models:
        from groq import Groq  # reads GROQ_API_KEY
        for m in sorted(x.id for x in Groq().models.list().data):
            print(m)
        return

    if a.resource:
        raw = load_resource(Path(a.resource))
    else:  # sample: pretend the fixture VM is the Function App in the sample repo
        raw = json.loads((FIX / "resource_func.json").read_text())
        raw.update(category="function_app", name="orders-func", type="Microsoft.Web/sites")
    if a.name:
        raw["name"] = a.name
    resource = ResourceContext.from_backend(raw)
    print(f"(resource: {resource.name}  type={resource.type}  category={resource.category})")

    tmp = None
    if a.repo:
        repo = Path(a.repo).resolve()
    else:
        tmp = Path(tempfile.mkdtemp())
        repo = tmp / "sample_repo"
        shutil.copytree(FIX / "functions_app", repo)

    graph = RepowiseGraph(repo)
    if not graph.available():
        print("(no Repowise index -> anchor-only mode, graph_used=false)\n")
        graph = NullGraph()

    retriever = None
    if a.rag:
        os.environ["LOCATOR_RAG"] = "1"
        retriever = build_retriever_from_env()
        if retriever is None:
            print("(--rag: Mini-RAG retriever unavailable, continuing without it)", file=sys.stderr)

    result = locate(
        resource, repo, graph, make_llm(a.llm, a.model), a.intent,
        allow_inferred=not a.no_inferred, retriever=retriever,
    )
    print(f"(reason: {result.reason})")
    print(result.model_dump_json(indent=2))
    if tmp:
        shutil.rmtree(tmp)


if __name__ == "__main__":
    main()
