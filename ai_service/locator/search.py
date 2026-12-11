import json
import shutil
import subprocess
from pathlib import Path

from ai_service.locator.anchors import IAC_GLOBS, Anchors
from ai_service.locator.models import Evidence, FileCandidate
from ai_service.locator.safety import is_readable

TERM_SCORE = 1.0
GLOB_SCORE = 0.5
IAC_NAME_BONUS = 1.0
SNIPPET_CHARS = 200
MAX_LINES_PER_TERM_FILE = 5

_RG_BASE = ["--hidden", "-g", "!.git", "--max-filesize", "1M"]


def _rg() -> str:
    binary = shutil.which("rg")
    if binary is None:
        raise RuntimeError("ripgrep not found")
    return binary


def _run(rg: str, repo: Path, args: list[str]) -> str:
    proc = subprocess.run(
        [rg, *_RG_BASE, *args], cwd=repo, capture_output=True, text=True, check=False
    )
    if proc.returncode > 1:
        raise RuntimeError(f"ripgrep failed: {proc.stderr.strip()}")
    return proc.stdout


def _clean(path: str) -> str:
    return path[2:] if path.startswith("./") else path


def _files_matching(rg: str, repo: Path, glob: str) -> list[str]:
    out = _run(rg, repo, ["--files", "-g", glob, "."])
    return [_clean(line) for line in out.splitlines() if line]


def _term_hits(rg: str, repo: Path, term: str) -> dict[str, list[Evidence]]:
    out = _run(rg, repo, ["--json", "-F", "--", term, "."])
    hits: dict[str, list[Evidence]] = {}
    for raw in out.splitlines():
        event = json.loads(raw)
        if event.get("type") != "match":
            continue
        data = event["data"]
        path = data["path"].get("text")
        text = data["lines"].get("text")
        if path is None or text is None:
            continue
        evidence = hits.setdefault(_clean(path), [])
        if len(evidence) < MAX_LINES_PER_TERM_FILE:
            snippet = text.strip()[:SNIPPET_CHARS]
            evidence.append(
                Evidence(
                    kind="anchor_match",
                    detail=f"term '{term}': {snippet}",
                    line=data["line_number"],
                )
            )
    return hits


def anchor_search(repo: Path, anchors: Anchors) -> list[FileCandidate]:
    """Ripgrep the repo for anchor terms and globs; return scored candidates.

    IaC files in which the resource name (``anchors.name``) hits get an extra
    bonus. Without a name there is no bonus.
    """
    rg = _rg()
    scores: dict[str, float] = {}
    evidence: dict[str, list[Evidence]] = {}

    def add(path: str, score: float, items: list[Evidence]) -> None:
        scores[path] = scores.get(path, 0.0) + score
        evidence.setdefault(path, []).extend(items)

    iac_files: set[str] = set()
    for glob in IAC_GLOBS:
        iac_files.update(_files_matching(rg, repo, glob))

    for term in anchors.terms:
        if not term:
            continue
        for path, items in _term_hits(rg, repo, term).items():
            add(path, TERM_SCORE, items)
            if anchors.name and term == anchors.name and path in iac_files:
                scores[path] += IAC_NAME_BONUS

    for glob in anchors.file_globs:
        for path in _files_matching(rg, repo, glob):
            add(path, GLOB_SCORE, [Evidence(kind="anchor_match", detail=f"glob '{glob}'")])

    candidates = [
        FileCandidate(path=path, score=score, evidence=evidence[path])
        for path, score in scores.items()
        if is_readable(repo / path)
    ]
    candidates.sort(key=lambda c: (-c.score, c.path))
    return candidates
