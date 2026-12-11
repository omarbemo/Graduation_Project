"""Deterministic name-template matching: find IaC string templates that build a name.

Example: Terraform ``name = "${var.prefix}-func"`` builds ``orders-func`` when
``prefix = "orders"``. No LLM; files are listed with ripgrep and read only if
``safety.is_readable`` accepts them.
"""
from __future__ import annotations

import re
from pathlib import Path

from ai_service.locator.models import Evidence, FileCandidate
from ai_service.locator.safety import is_readable
from ai_service.locator.search import RG_CONTENT_ARGS, _clean, _files_matching, _rg, _run

TEMPLATE_SCORE = 1.5
TEMPLATE_VALUE_SCORE = 1.0
MIN_LITERAL_CHARS = 3
MIN_VALUE_CHARS = 3
MAX_DETAIL_CHARS = 100
MAX_VALUE_EVIDENCE = 5
MAX_INTERPOLATIONS = 6  # more groups risk regex backtracking blowup
MAX_LINE_CHARS = 2000  # bound regex work on repo-controlled lines

TEMPLATE_GLOBS = ("*.tf", "*.bicep", "azuredeploy*.json", ".github/workflows/*.yml")
VALUE_GLOBS = (
    "*.tfvars", "*.tfvars.json", "*.bicepparam", "*parameters*.json", "variables.tf", "*.tf",
)

# A template is a list of parts: (is_interpolation, text).
Template = list[tuple[bool, str]]

_TF_STRING = re.compile(r'"(?:[^"\\$]|\\.|\$\{[^}]*\}|\$(?!\{))*"')
_BICEP_STRING = re.compile(r"'(?:[^'\\$]|\\.|\$\{[^}]*\}|\$(?!\{))*'")
_TF_INTERP = re.compile(r"\$\{[^}]*\}")
_GHA_INTERP = re.compile(r"\$\{\{.*?\}\}")
_ARM_EXPR = re.compile(r'"\[\s*(concat|format)\((.*)\)\s*\]"')
_FORMAT_SLOT = re.compile(r"\{\d+\}")


def _split(text: str, interp: re.Pattern[str]) -> Template:
    parts: Template = []
    pos = 0
    for m in interp.finditer(text):
        if m.start() > pos:
            parts.append((False, text[pos : m.start()]))
        parts.append((True, m.group()))
        pos = m.end()
    if pos < len(text):
        parts.append((False, text[pos:]))
    return parts


def _split_args(text: str) -> list[str]:
    """Split on top-level commas, respecting single quotes and parentheses."""
    args: list[str] = []
    depth, quoted, start = 0, False, 0
    for i, ch in enumerate(text):
        if ch == "'":
            quoted = not quoted
        elif not quoted and ch in "([":
            depth += 1
        elif not quoted and ch in ")]":
            depth -= 1
        elif not quoted and depth == 0 and ch == ",":
            args.append(text[start:i].strip())
            start = i + 1
    args.append(text[start:].strip())
    return args


def _is_quoted(arg: str) -> bool:
    return len(arg) >= 2 and arg[0] == arg[-1] == "'"


def _arm_template(func: str, body: str) -> Template:
    args = _split_args(body)
    if func == "concat":
        return [(not _is_quoted(a), a[1:-1] if _is_quoted(a) else a) for a in args]
    if not args or not _is_quoted(args[0]):
        return []
    # format: slots {n} become interpolations; the arguments themselves are not needed.
    return _split(args[0][1:-1], _FORMAT_SLOT)


def _line_templates(line: str, path: str) -> list[Template]:
    if len(line) > MAX_LINE_CHARS:
        return []
    name = path.rsplit("/", 1)[-1]
    if name.endswith(".tf"):
        return [t for s in _TF_STRING.findall(line) if (t := _split(s[1:-1], _TF_INTERP))]
    if name.endswith(".bicep"):
        return [t for s in _BICEP_STRING.findall(line) if (t := _split(s[1:-1], _TF_INTERP))]
    if name.endswith(".json"):
        m = _ARM_EXPR.search(line)
        return [_arm_template(m.group(1), m.group(2))] if m else []
    if name.endswith(".yml"):
        value = line.split(":", 1)[1] if ":" in line else line
        value = value.strip().strip("'\"")
        return [_split(value, _GHA_INTERP)] if _GHA_INTERP.search(value) else []
    return []


def _is_interp(part: tuple[bool, str]) -> bool:
    return part[0]


def _literal(template: Template) -> str:
    return "".join(text for is_interp, text in template if not is_interp)


def _template_text(template: Template) -> str:
    return "".join(text for _, text in template)


def _match(template: Template, name: str) -> list[str] | None:
    """Return captured values if the template builds ``name``, else None."""
    if not any(_is_interp(p) for p in template):
        return None
    if len(_literal(template)) < MIN_LITERAL_CHARS:
        return None
    merged: list[tuple[bool, str]] = []
    for part in template:  # adjacent interpolations collapse into one group
        if part[0] and merged and merged[-1][0]:
            continue
        merged.append(part)
    if sum(1 for p in merged if p[0]) > MAX_INTERPOLATIONS:
        return None
    lowered = name.lower()
    if any(not i and t.lower() not in lowered for i, t in merged):
        return None
    pattern = "".join("(.+?)" if i else re.escape(t) for i, t in merged)
    m = re.fullmatch(pattern, name, re.IGNORECASE)
    return list(m.groups()) if m else None


def _readable(repo: Path, rel: str) -> bool:
    return is_readable(repo / rel)


def _template_hits(
    repo: Path, rg: str, name: str
) -> tuple[dict[str, list[Evidence]], list[tuple[str, str]]]:
    """Files whose templates build ``name``; plus (captured value, literal) pairs."""
    hits: dict[str, list[Evidence]] = {}
    captures: list[tuple[str, str]] = []
    files = sorted({f for g in TEMPLATE_GLOBS for f in _files_matching(rg, repo, g)})
    for rel in files:
        if not _readable(repo, rel):
            continue
        try:
            lines = (repo / rel).read_text(errors="replace").splitlines()
        except OSError:
            continue
        for number, line in enumerate(lines, 1):
            for template in _line_templates(line, rel):
                values = _match(template, name)
                if values is None:
                    continue
                shown = _template_text(template)[:MAX_DETAIL_CHARS]
                hits.setdefault(rel, []).append(
                    Evidence(
                        kind="name_template",
                        detail=f"template '{shown}' builds '{name}'",
                        line=number,
                    )
                )
                captures.extend((v.strip(), shown) for v in values)
    return hits, captures


def _value_hits(
    repo: Path, rg: str, captures: list[tuple[str, str]]
) -> dict[str, list[Evidence]]:
    hits: dict[str, list[Evidence]] = {}
    seen: set[str] = set()
    glob_args = [arg for g in VALUE_GLOBS for arg in ("-g", g)]
    for value, shown in captures:
        if len(value) < MIN_VALUE_CHARS or value in seen:
            continue
        seen.add(value)
        out = _run(rg, repo, ["-n", "-F", "-i", *glob_args, "--", value, "."], RG_CONTENT_ARGS)
        for raw in out.splitlines():
            parts = raw.split(":", 2)
            if len(parts) < 3 or not parts[1].isdigit():
                continue
            rel, number, text = _clean(parts[0]), int(parts[1]), parts[2]
            if not re.search(r"=|:|default|value", text) or not _readable(repo, rel):
                continue
            items = hits.setdefault(rel, [])
            if len(items) < MAX_VALUE_EVIDENCE:
                items.append(
                    Evidence(
                        kind="name_template",
                        detail=f"value '{value}' for template '{shown}'",
                        line=number,
                    )
                )
    return hits


def find_name_templates(repo: Path, name: str) -> list[FileCandidate]:
    """Files whose name templates build ``name``, plus files assigning the captured values."""
    if not name:
        return []
    repo = Path(repo)
    rg = _rg()
    template_hits, captures = _template_hits(repo, rg, name)
    if not template_hits:
        return []
    value_hits = _value_hits(repo, rg, captures) if captures else {}

    scores: dict[str, float] = {}
    evidence: dict[str, list[Evidence]] = {}
    for hits, score in ((template_hits, TEMPLATE_SCORE), (value_hits, TEMPLATE_VALUE_SCORE)):
        for path, items in hits.items():
            scores[path] = scores.get(path, 0.0) + score
            evidence.setdefault(path, []).extend(items)
    candidates = [FileCandidate(path=p, score=s, evidence=evidence[p]) for p, s in scores.items()]
    candidates.sort(key=lambda c: (-c.score, c.path))
    return candidates
