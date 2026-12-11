"""Hook for an external semantic retriever. No implementation ships here."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ai_service.locator.safety import is_readable


@dataclass
class Hit:
    path: str  # repo-relative posix
    start: int | None = None
    end: int | None = None
    score: float = 0.0


class Retriever(Protocol):
    def search(self, repo: Path, query: str, k: int = 10) -> list[Hit]: ...


def filter_hits(repo: Path, hits: list[Hit]) -> list[Hit]:
    """Retriever output is untrusted: keep readable in-repo hits, deduped, with clean paths."""
    from ai_service.locator.agent import ToolError, _resolve  # agent imports this module

    seen: set[tuple[str, int | None, int | None]] = set()
    kept: list[Hit] = []
    for hit in hits:
        try:
            target, rel = _resolve(repo, hit.path)
        except ToolError:
            continue
        key = (rel, hit.start, hit.end)
        if key in seen or not is_readable(target):
            continue
        seen.add(key)
        kept.append(Hit(rel, hit.start, hit.end, hit.score))
    return kept
