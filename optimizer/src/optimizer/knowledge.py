"""The Azure guidance the advice must quote: download it, index it, search it."""
import json
import os
from importlib.resources import files
from pathlib import Path

import requests

from mini_rag.doc_index import Doc, DocIndex, Passage
from optimizer.calculator import under_pressure
from optimizer.models import ReviewItem

TAG = "vm"
POOL = 15                   # passages found for each query
SIZING, EXCEPTIONS = 5, 3   # passages kept from each, so the exceptions are never crowded out
SITE_SUFFIX = " | Microsoft Learn"


def home() -> Path:
    """Where downloads and indexes are kept, outside the repository."""
    default = Path.home() / ".cache" / "resource_optimizer"
    return Path(os.environ.get("OPTIMIZER_HOME") or default)


def load_sources() -> list[dict]:
    text = (files("optimizer") / "data" / "sources.json").read_text(encoding="utf-8")
    return json.loads(text)


def download(sources: list[dict], pages: Path) -> None:
    """Save each page as Microsoft sends it. A bad reply leaves the earlier copy."""
    pages.mkdir(parents=True, exist_ok=True)
    for source in sources:
        content = _fetch(source)
        # Renamed into place, so a stopped download never leaves half a page.
        part = pages / f"{source['id']}.part"
        part.write_bytes(content)
        os.replace(part, pages / f"{source['id']}.md")


def load_docs(sources: list[dict], pages: Path) -> list[Doc]:
    docs = []
    for source in sources:
        try:
            text = (pages / f"{source['id']}.md").read_text(encoding="utf-8")
            title, updated = _title_and_date(text)
        except (OSError, ValueError) as error:
            raise RuntimeError(
                f"no usable copy of the page {source['id']!r}; run `python -m optimizer docs`"
            ) from error
        docs.append(Doc(source["id"], title, source["url"], updated, tuple(source["tags"]), text))
    return docs


def queries_for(item: ReviewItem) -> tuple[str, str]:
    """The sizing rules for this VM, and when not to follow them. No names or IDs."""
    system = "Windows" if item.windows else "Linux"
    users = {
        True: "a user-facing",
        False: "a not user-facing",
        None: "an unknown, maybe user-facing,",
    }
    state, goal = "underutilized", ""
    if under_pressure(item.load):
        # Without this, only Advisor's advice on shrinking is found.
        state = "overloaded"
        goal = " How to rightsize so it is not undersized and can handle the maximum load?"
    rules = (
        f"Resize recommendation for an {state} {system} virtual machine {item.vm_size} "
        f"running {users[item.user_facing]} workload: CPU P95 {item.load.cpu_p95:.0f}%, "
        f"memory {item.load.memory_p99:.0f}% used. Which utilization limits apply?{goal}"
    )
    exceptions = (
        "When should a virtual machine resize recommendation not be adopted? "
        "Scenarios where low utilization is by design."
    )
    return rules, exceptions


def search_for(index: DocIndex, item: ReviewItem) -> list[Passage]:
    first, second = (index.search(q, TAG, k=POOL, pool=POOL) for q in queries_for(item))
    chosen = first[:SIZING]
    taken = {p.id for p in chosen}
    return chosen + [p for p in second if p.id not in taken][:EXCEPTIONS]


def open_index() -> DocIndex:
    return DocIndex.default(home() / "docs")


def _fetch(source: dict) -> bytes:
    """The page as markdown, or RuntimeError for anything else."""
    page = f"the page {source['id']!r} ({source['url']})"
    try:
        reply = requests.get(source["url"], headers={"Accept": "text/markdown"}, timeout=30)
        if reply.status_code != 200:
            raise RuntimeError(f"could not download {page}: status {reply.status_code}")
        _title_and_date(reply.content.decode("utf-8"))
    except (requests.RequestException, ValueError) as error:
        raise RuntimeError(f"could not download {page}: {error}") from error
    return reply.content


def _title_and_date(text: str) -> tuple[str, str]:
    """Read the front matter. A page without it is not the markdown we asked for."""
    lines = text.splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("it has no front matter")
    fields = {}
    for line in lines[1:lines.index("---", 1)]:
        name, _, value = line.partition(":")
        fields[name] = value.strip()
    title = fields.get("title", "").removesuffix(SITE_SUFFIX)
    updated = fields.get("updated_at", "").partition("T")[0]
    if not title or not updated:
        raise ValueError("its front matter has no title or updated_at")
    return title, updated
