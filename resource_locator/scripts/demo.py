"""Try the locator with no Azure account and no customer repo.

Uses the sample resource + sample repo from tests/locator/fixtures.

  uv run python scripts/demo.py                  # fake LLM, no key needed
  GROQ_API_KEY=... uv run --with langchain-groq python scripts/demo.py --list-models
  GROQ_API_KEY=... uv run --with langchain-groq python scripts/demo.py --llm groq --model <id>
  uv run --with langchain-ollama python scripts/demo.py --llm ollama
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from ai_service.locator.agent import locate
from ai_service.locator.graph import NullGraph, RepowiseGraph
from ai_service.locator.mini_rag_retriever import build_retriever_from_env
from ai_service.locator.models import ResourceContext

ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path) -> None:
    """Tiny .env loader: KEY=value lines, real env vars win."""
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip("'\"")
        if v and not os.environ.get(k):  # ignore empty values; real env wins
            os.environ[k] = v


load_dotenv(ROOT / ".env")

FIX = Path(__file__).resolve().parent.parent / "tests" / "locator" / "fixtures"


def make_llm(kind: str, model: str | None = None):
    if kind == "groq":
        if not os.environ.get("GROQ_API_KEY", "").strip():
            raise SystemExit(
                "GROQ_API_KEY is empty. Put GROQ_API_KEY=<your key> in "
                f"{ROOT / '.env'} (no spaces, no quotes needed) and save the file."
            )
        from langchain_groq import ChatGroq  # reads GROQ_API_KEY
        # max_retries: wait out Groq's per-minute token limit (429) instead of failing
        return ChatGroq(model=model or "qwen/qwen3.8-27b", temperature=0, max_retries=6)
    if kind == "nvidia":
        if not os.environ.get("NVIDIA_API_KEY", "").strip():
            raise SystemExit(
                "NVIDIA_API_KEY is empty. Put NVIDIA_API_KEY=<your key> in "
                f"{ROOT / '.env'} (no spaces, no quotes needed) and save the file."
            )
        from langchain_nvidia_ai_endpoints import ChatNVIDIA  # reads NVIDIA_API_KEY
        return ChatNVIDIA(model=model or "nvidia/nemotron-3-ultra-550b-a55b", temperature=0)
    if kind == "ollama":
        from langchain_ollama import ChatOllama
        return ChatOllama(model=model or "llama3.1", temperature=0)
    from langchain_core.language_models.fake_chat_models import FakeListChatModel
    # empty keep-list -> locator falls back to the ranked anchor candidates
    return FakeListChatModel(responses=['{"final": []}'] * 5)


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
    ap.add_argument("--llm", choices=["fake", "groq", "nvidia", "ollama"], default="fake")
    ap.add_argument("--model", help="model id for groq/ollama")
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
