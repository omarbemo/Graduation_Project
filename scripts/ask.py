"""Ask a question about a repo (read-only).

  uv run python scripts/ask.py --repo <path> "what does this app do" [--llm fake|groq|ollama] [--model id]
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # scripts/ is not a package

from demo import ROOT, load_dotenv, make_llm  # noqa: E402

from ai_service.locator.ask import ask  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("question")
    ap.add_argument("--repo", required=True)
    ap.add_argument("--llm", choices=["fake", "groq", "ollama"], default="fake")
    ap.add_argument("--model", help="model id for groq/ollama")
    a = ap.parse_args()
    load_dotenv(ROOT / ".env")
    result = ask(Path(a.repo).resolve(), a.question, make_llm(a.llm, a.model))
    print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
