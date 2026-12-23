"""The Azure guidance the advice must quote: download it, index it, search it."""
import json
import os
from importlib.resources import files
from pathlib import Path

import requests

from mini_rag.doc_index import Doc, DocIndex, Passage
from optimizer.calculator import under_pressure
from optimizer.models import Option, ReviewItem

POOL = 15                   # passages found for each query
# Passages kept from each query, so that what argues against a change is never crowded out.
SIZING, EXCEPTIONS = 5, 3
FOR, AGAINST = 3, 3         # for a move, like the two for a resize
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


def searches_for(item: ReviewItem, options: list[Option]) -> list[tuple[str, str, int]]:
    """Each search as (query, collection, passages to keep). Only for what is offered."""
    movable = any(o.action == "migrate" and o.fits for o in options)
    if item.kind == "function_app":
        return _function_searches(item, movable)

    rules, exceptions = queries_for(item)
    searches = [(rules, "vm", SIZING), (exceptions, "vm", EXCEPTIONS)]
    if any(o.id == "shutdown" for o in options):
        searches.append((
            "When to shut down or deallocate an unused virtual machine, and when not to: "
            "standby, disaster recovery or occasional use.", "vm", EXCEPTIONS))
    if movable:
        searches += [
            ("Which work suits Azure Functions? Build a scalable web API; unpredictable "
             "workloads with infrequent operations, no charge when idle.", "move", FOR),
            ("Long running functions, background tasks that must complete, stateless "
             "functions with no state in memory. Steady load, need for control.",
             "move", AGAINST),
        ]
    return searches


def _function_searches(item: ReviewItem, movable: bool) -> list[tuple[str, str, int]]:
    load = item.function_load
    memory = "" if load.memory_mb is None else f", {load.memory_mb:.0f} MB of memory in use"
    searches = [
        (f"Which instance memory size should a Flex Consumption function app use, and what "
         f"does it cost? {item.instance_memory_mb} MB instances{memory}, "
         f"{load.executions_month:.0f} executions and {load.gb_seconds_month:.0f} "
         f"GB-seconds a month.", "functions", SIZING),
        # Asked as what a smaller size takes away, or only billing tables are found.
        ("A smaller instance memory size gets less CPU and handles fewer concurrent "
         "executions. CPU-bound and IO-bound work, memory use, concurrency.",
         "functions", EXCEPTIONS),
    ]
    if movable:
        searches += [
            ("A virtual machine for a steady, predictable load that needs more control "
             "over the computing environment.", "move", FOR),
            ("Why stay on Azure Functions instead of maintaining a virtual machine: no "
             "patching of servers, automatic scaling, and you aren't charged when the app "
             "is idle.", "move", AGAINST),
        ]
    return searches


def search_for(index: DocIndex, item: ReviewItem, options: list[Option]) -> list[Passage]:
    """The passages of every search, in that order and none twice."""
    chosen: list[Passage] = []
    taken: set[str] = set()
    for query, tag, keep in searches_for(item, options):
        found = index.search(query, tag, k=POOL, pool=POOL)
        new = [p for p in found if p.id not in taken][:keep]
        chosen += new
        taken.update(p.id for p in new)
    return chosen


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
