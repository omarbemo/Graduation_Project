"""Code graph adapter: one-hop (or BFS) neighbors of a file via Repowise MCP."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Protocol

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

_ENV = {"REPOWISE_OFFLINE": "1", "REPOWISE_TELEMETRY_DISABLED": "1"}
_INDEX_MARKER = Path(".repowise") / "wiki.db"
_TOOLS = "core,+get_dependency_path"
_BULLET = re.compile(r"^\s*[-*]\s+`([^`]+)`")


class RepoGraph(Protocol):
    def neighbors(self, path: str, depth: int = 1) -> list[tuple[str, str]]: ...

    def available(self) -> bool: ...


class NullGraph:
    """Anchor-only fallback: no graph expansion."""

    def neighbors(self, path: str, depth: int = 1) -> list[tuple[str, str]]:
        return []

    def available(self) -> bool:
        return False


def repowise_executable() -> str | None:
    found = shutil.which("repowise")
    if found:
        return found
    candidate = Path(sys.executable).parent / "repowise"
    return str(candidate) if candidate.is_file() else None


def _norm(p: str) -> str:
    p = p.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def _target(payload: Any, path: str) -> dict:
    targets = payload.get("targets") if isinstance(payload, dict) else None
    entry = targets.get(path) if isinstance(targets, dict) else None
    if not isinstance(entry, dict) or "error" in entry:
        return {}
    return entry


def callers_from_payload(payload: Any, path: str) -> list[str]:
    """get_context(include=["callers"]) payload -> importing file paths."""
    callers = _target(payload, path).get("callers")
    if not isinstance(callers, list):
        return []
    return [_norm(c["file"]) for c in callers if isinstance(c, dict) and c.get("file")]


def dependencies_from_payload(payload: Any, path: str) -> list[str]:
    """get_context(include=["full_doc"]) payload -> paths in `## Depends on`."""
    docs = _target(payload, path).get("docs")
    md = docs.get("content_md") if isinstance(docs, dict) else None
    if not isinstance(md, str):
        return []
    out: list[str] = []
    in_section = False
    for line in md.splitlines():
        if line.startswith("#"):
            in_section = line.lstrip("#").strip().lower() == "depends on"
            continue
        if in_section and (m := _BULLET.match(line)):
            out.append(_norm(m.group(1)))
    return out


class RepowiseGraph:
    def __init__(self, repo: Path):
        self.repo = Path(repo)
        self._available: bool | None = None

    def available(self) -> bool:
        if self._available is None:
            self._available = self._probe()
        return self._available

    def _probe(self) -> bool:
        if repowise_executable() is None or not (self.repo / _INDEX_MARKER).is_file():
            return False
        try:
            state = json.loads((self.repo / ".repowise" / "state.json").read_text())
            if state.get("total_pages") == 0:
                return False
        except (OSError, ValueError):
            pass
        try:
            asyncio.run(self._with_session(self._ping))
        except Exception:
            return False
        return True

    def neighbors(self, path: str, depth: int = 1) -> list[tuple[str, str]]:
        if not self.available():
            return []
        try:
            return asyncio.run(self._with_session(lambda s: self._bfs(s, _norm(path), depth)))
        except Exception:
            return []

    async def _with_session(self, fn):
        exe = repowise_executable()
        params = StdioServerParameters(
            command=exe,
            args=["mcp", str(self.repo), "--tools", _TOOLS],
            env={**os.environ, **_ENV},
        )
        with open(os.devnull, "w") as errlog:
            async with stdio_client(params, errlog=errlog) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return await fn(session)

    @staticmethod
    async def _ping(session: ClientSession) -> None:
        await session.list_tools()

    @staticmethod
    async def _context(session: ClientSession, path: str, include: str) -> Any:
        res = await session.call_tool(
            "get_context", {"targets": [path], "include": [include]}
        )
        if res.isError or not res.content:
            return {}
        try:
            return json.loads(res.content[0].text)
        except (ValueError, AttributeError):
            return {}

    async def _direct(self, session: ClientSession, path: str) -> list[tuple[str, str]]:
        try:
            imports = dependencies_from_payload(
                await self._context(session, path, "full_doc"), path
            )
            importers = callers_from_payload(
                await self._context(session, path, "callers"), path
            )
        except Exception:
            return []
        return [(p, "imports") for p in imports] + [(p, "imported_by") for p in importers]

    async def _bfs(
        self, session: ClientSession, start: str, depth: int
    ) -> list[tuple[str, str]]:
        seen = {start}
        result: list[tuple[str, str]] = []
        frontier = [start]
        for _ in range(max(depth, 0)):
            nxt: list[str] = []
            for node in frontier:
                for neighbor, relation in await self._direct(session, node):
                    if neighbor in seen:
                        continue
                    seen.add(neighbor)
                    result.append((neighbor, relation))
                    nxt.append(neighbor)
            frontier = nxt
        return result
