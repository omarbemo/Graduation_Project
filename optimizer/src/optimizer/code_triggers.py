"""How the functions of a Function app are started. A VM only answers requests."""
import ast
import json
import posixpath
import re

from optimizer.code_reader import (DAMAGED, LINK, SECRET, UNREADABLE, WRONG_PATH, Place, Repo,
                                   called, plain_text)

NO_FUNCTIONS = "no functions were found in the code"
TRIGGER = "is started by a {} trigger, which a VM does not have"


def find_triggers(repo: Repo, app_path: str | None) -> list[Place]:
    """What a VM does not have, and what could not be checked."""
    place = repo.inside(app_path)
    if place is None:
        return [("", None, WRONG_PATH)]
    if place in repo.python:
        place = posixpath.dirname(place)     # its other functions are beside it
    found, broken = [], []
    for path in repo.under(place, repo.python | repo.others | repo.links):
        name = posixpath.basename(path)
        if path in repo.links:
            broken.append((path, None, LINK))
        elif path in repo.python and "secret" in name.lower():
            broken.append((path, None, SECRET))
        elif name == "function.json" or path in repo.python:
            text = repo.read(path)
            kinds = None if text is None else (
                _json_triggers(text) if name == "function.json"
                else _decorators(repo, path, text))
            if kinds is None:
                broken.append((path, None, DAMAGED if name == "function.json" else UNREADABLE))
            found += [(path, line, kind) for line, kind in kinds or ()]
    blockers = [(path, line, TRIGGER.format(kind)) for path, line, kind in found
                if kind != "http"]
    if not found and not broken:
        return [("", None, NO_FUNCTIONS)]
    return blockers + broken


def _decorators(repo: Repo, path: str, text: bytes) -> list[tuple[int, str]] | None:
    """The line and kind of each trigger in the Python v2 model."""
    if not any(word in text for word in (b"_trigger", b"azure.functions", b"arg_name")):
        return []
    tree = repo.tree(path)
    if tree is None:
        return None
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and called(node) in ("AsgiFunctionApp", "WsgiFunctionApp"):
            found.append((node.lineno, "http"))
        for decorator in getattr(node, "decorator_list", ()):
            name = called(decorator)
            options = {k.arg: k.value for k in getattr(decorator, "keywords", ())}
            if name == "route":
                found.append((decorator.lineno, "http"))
            elif name == "generic_trigger":
                found.append((decorator.lineno, _kind(plain_text(options.get("type")))))
            elif name.endswith("_trigger"):
                found.append((decorator.lineno,
                              name.removesuffix("_trigger").replace("_", " ")))
            elif name == "schedule" and "arg_name" in options:       # another name for timer
                found.append((decorator.lineno, "timer"))
    return found


def _json_triggers(text: bytes) -> list[tuple[int, str]] | None:
    try:
        data = json.loads(text)
        lines = text.decode("utf-8-sig").splitlines()
    except (ValueError, RecursionError):
        return None
    bindings = data.get("bindings") if isinstance(data, dict) else None
    types = [b.get("type") for b in bindings if isinstance(b, dict)
             ] if isinstance(bindings, list) else []
    return [(next((n for n, line in enumerate(lines, 1) if f'"{kind}"' in line), 1), _kind(kind))
            for kind in types if isinstance(kind, str) and kind.lower().endswith("trigger")]


def _kind(name: str | None) -> str:
    """"service bus" for "serviceBusTrigger". Text that is no such name is not repeated."""
    if not name or not re.fullmatch(r"[A-Za-z]{1,40}", name):
        return "special"
    words = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name).lower()
    return words.removesuffix("trigger").strip() or "special"
