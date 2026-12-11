import json
import logging
import shutil
import subprocess
from pathlib import Path

from ai_service.locator.anchors import IAC_GLOBS, Anchors
from ai_service.locator.models import Evidence, FileCandidate
from ai_service.locator.safety import (
    SECRET_GLOBS,
    SENSITIVE_CONFIG_GLOBS,
    is_readable,
    is_sensitive_config,
)

log = logging.getLogger(__name__)

TERM_SCORE = 1.0
GLOB_SCORE = 0.5
IAC_NAME_BONUS = 1.0
SNIPPET_CHARS = 200
MAX_LINES_PER_TERM_FILE = 5


def _iglob_excludes(globs: tuple[str, ...]) -> list[str]:
    return [arg for glob in globs for arg in ("--iglob", f"!{glob}")]


# Single source of truth for every rg exclusion (search and the agent's grep).
# Path-only listings (--files) may name sensitive config files; content searches
# (which read files) exclude them too.
EXCLUDED_DIRS = (".git", ".repowise")
RG_PATH_ARGS = [
    "--hidden", "--max-filesize", "1M",
    *[arg for d in EXCLUDED_DIRS for arg in ("-g", f"!{d}")],
    *_iglob_excludes(SECRET_GLOBS),
]
RG_CONTENT_ARGS = [*RG_PATH_ARGS, *_iglob_excludes(SENSITIVE_CONFIG_GLOBS)]


def _rg() -> str:
    binary = shutil.which("rg")
    if binary is None:
        raise RuntimeError("ripgrep not found")
    return binary


def _run(rg: str, repo: Path, args: list[str], base: list[str] = RG_CONTENT_ARGS) -> str:
    """Run rg; exit 2 with output (e.g. one unreadable file) keeps partial results."""
    proc = subprocess.run(
        [rg, *base, *args], cwd=repo, capture_output=True, text=True, check=False
    )
    if proc.returncode > 1:
        if proc.returncode == 2 and proc.stdout:
            log.warning("ripgrep partial results (exit 2): %s", proc.stderr.strip())
        else:
            raise RuntimeError(f"ripgrep failed: {proc.stderr.strip()}")
    return proc.stdout


def _clean(path: str) -> str:
    return path[2:] if path.startswith("./") else path


def _files_matching(rg: str, repo: Path, glob: str) -> list[str]:
    out = _run(rg, repo, ["--files", "-g", glob, "."], base=RG_PATH_ARGS)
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

    candidates: list[FileCandidate] = []
    for path, score in scores.items():
        target = repo / path
        if is_readable(target):
            candidates.append(FileCandidate(path=path, score=score, evidence=evidence[path]))
        elif is_sensitive_config(target) and target.is_file() and not target.is_symlink():
            # Path-only: report the glob match, never any content evidence.
            globs = [e for e in evidence[path] if e.detail.startswith("glob '")]
            if globs:
                candidates.append(
                    FileCandidate(path=path, score=GLOB_SCORE * len(globs), evidence=globs)
                )
    candidates.sort(key=lambda c: (-c.score, c.path))
    return candidates
