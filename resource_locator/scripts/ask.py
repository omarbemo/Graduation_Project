"""Ask a question about a repo (read-only).

  uv run python scripts/ask.py --repo <path> "what does this app do" [--llm fake|groq|nvidia|ollama|openrouter] [--model id] [--rag]
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # scripts/ is not a package

from demo import KINDS, ROOT, load_dotenv, make_llm  # noqa: E402

from ai_service.locator.ask import ask  # noqa: E402
from ai_service.locator.mini_rag_retriever import build_retriever_from_env  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("question")
    ap.add_argument("--repo", required=True)
    ap.add_argument("--llm", choices=KINDS, default="fake")
    ap.add_argument("--model", help="model id (default: the provider's own)")
    ap.add_argument("--rag", action="store_true", help="use the Mini-RAG semantic retriever")
    a = ap.parse_args()
    load_dotenv(ROOT / ".env")
    retriever = None
    if a.rag:
        os.environ["LOCATOR_RAG"] = "1"
        retriever = build_retriever_from_env()
        if retriever is None:
            print("(--rag: Mini-RAG retriever unavailable, continuing without it)", file=sys.stderr)
    result = ask(Path(a.repo).resolve(), a.question, make_llm(a.llm, a.model), retriever=retriever)
    print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
