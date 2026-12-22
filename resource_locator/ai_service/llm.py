"""Model setup shared by the scripts and by other projects."""
import os
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
KINDS = ("fake", "groq", "nvidia", "ollama")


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


def make_llm(kind: str, model: str | None = None):
    if kind == "groq":
        if not os.environ.get("GROQ_API_KEY", "").strip():
            raise SystemExit(
                "GROQ_API_KEY is empty. Put GROQ_API_KEY=<your key> in "
                f"{ENV_FILE} (no spaces, no quotes needed) and save the file."
            )
        from langchain_groq import ChatGroq  # reads GROQ_API_KEY
        # max_retries: wait out Groq's per-minute token limit (429) instead of failing
        return ChatGroq(model=model or "qwen/qwen3.8-27b", temperature=0, max_retries=6)
    if kind == "nvidia":
        if not os.environ.get("NVIDIA_API_KEY", "").strip():
            raise SystemExit(
                "NVIDIA_API_KEY is empty. Put NVIDIA_API_KEY=<your key> in "
                f"{ENV_FILE} (no spaces, no quotes needed) and save the file."
            )
        from langchain_nvidia_ai_endpoints import ChatNVIDIA  # reads NVIDIA_API_KEY
        # The model's reasoning counts towards the limit: the default of 1024 left the
        # answer empty. A longer reply also needs longer than the default 60 seconds.
        return ChatNVIDIA(model=model or "nvidia/nemotron-3-ultra-550b-a55b", temperature=0,
                          max_completion_tokens=8192, timeout=240)
    if kind == "ollama":
        from langchain_ollama import ChatOllama
        return ChatOllama(model=model or "llama3.1", temperature=0)
    from langchain_core.language_models.fake_chat_models import FakeListChatModel
    # empty keep-list -> locator falls back to the ranked anchor candidates
    return FakeListChatModel(responses=['{"final": []}'] * 5)
