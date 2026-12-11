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
import tempfile
from pathlib import Path

from ai_service.locator.agent import locate
from ai_service.locator.graph import NullGraph, RepowiseGraph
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
        return ChatGroq(model=model or "llama-3.3-70b-versatile", temperature=0)
    if kind == "ollama":
        from langchain_ollama import ChatOllama
        return ChatOllama(model=model or "llama3.1", temperature=0)
    from langchain_core.language_models.fake_chat_models import FakeListChatModel
    # empty keep-list -> locator falls back to the ranked anchor candidates
    return FakeListChatModel(responses=['{"final": []}'] * 5)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", choices=["fake", "groq", "ollama"], default="fake")
    ap.add_argument("--model", help="model id for groq/ollama")
    ap.add_argument("--list-models", action="store_true", help="groq: print model ids your key can use, then exit")
    ap.add_argument("--name", default="orders-func", help="resource name to look for")
    ap.add_argument("--repo", help="your own repo path (default: sample repo copy)")
    ap.add_argument("--intent", default="convert VM to Azure Functions")
    a = ap.parse_args()

    if a.list_models:
        from groq import Groq  # reads GROQ_API_KEY
        for m in sorted(x.id for x in Groq().models.list().data):
            print(m)
        return

    raw = json.loads((FIX / "resource_func.json").read_text())
    raw.update(category="function_app", name=a.name, type="Microsoft.Web/sites")
    resource = ResourceContext.from_backend(raw)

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

    result = locate(resource, repo, graph, make_llm(a.llm, a.model), a.intent)
    print(result.model_dump_json(indent=2))
    if tmp:
        shutil.rmtree(tmp)


if __name__ == "__main__":
    main()
