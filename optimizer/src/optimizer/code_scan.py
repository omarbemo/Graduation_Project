"""Reads an app's code and finds what would break after a move to another Azure service.

No model is asked and nothing is run. The rules are one-sided on purpose: a wrong
blocker only hides a move, a missed one breaks somebody's app.
"""
import ast
import json
import logging
import posixpath
import re
import sys
from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from keyword import iskeyword
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from optimizer.code_reader import (Code, Repo, Source, absolute, assignments, is_app_code,
                                   is_star, join, own_nodes, plain_text)
from optimizer.code_rules import SQLITE_CODE, Place, Places, check_code
from optimizer.code_settings import read_settings
from optimizer.models import AppScan, Finding

log = logging.getLogger(__name__)

# What the code does and why it matters, for a reader who may not program.
FAILED = "the code could not be checked because of a fault in the scan"
UNREADABLE = ("could not be checked: it is too large, damaged, or written for a newer Python than "
              "this check knows")
DAMAGED = "could not be checked: it is too large or damaged"
LINK = "is a link to another place, so it could not be checked"
SECRET = 'was not opened because its name contains "secret", so it could not be checked'
WRONG_PATH = ("appPath must name a Python file or a folder inside the repository, and not a link, "
              "a hidden folder or installed packages")
NO_APP = ("no FastAPI app was found; set appPath to the file with a line such as "
          "app = FastAPI()")
NO_REQUIREMENTS = ("requirements.txt is missing: it must be in the folder of the app or in one "
                   "above it")
NOT_FOUND = ("imports {}, which is not found from the folder with requirements.txt, so the app "
             "would not start")
BAD_NAME = "cannot be imported because of the name {}, so the app would not start"
OUTSIDE = ("adds to the app, but {} does not import it, so this part would be missing after the "
           "move")
EXISTING = "is part of an Azure Functions configuration, which the move would replace"
RESERVED = "has the name {}, which Azure Functions needs for itself"
NO_FASTAPI = "fastapi is missing from the list of packages, so the app would not start"
OTHER_LIST = "leads to another list of packages, which could not be checked"
PIP_OPTION = "has an option for the installation, which the move cannot carry over"
HASHES = "allows only packages with a given hash, so the one for Azure Functions would be refused"
WEB_ADDRESS = "installs a package from a web address, which may not work on Azure Functions"
BAD_LINE = "cannot be read as the name of a package"
LARGE_PACKAGE = "{} is a large package, which makes the app slow to start and may not fit"
NO_FUNCTIONS = "no functions were found in the code"
TRIGGER = "is started by a {} trigger, which a VM does not have"

SHOWN = 5                   # apps listed when there are several
FASTAPI = {"fastapi.FastAPI", "fastapi.applications.FastAPI"}
LARGE = ("torch", "tensorflow", "transformers", "sentence-transformers", "onnxruntime",
         "opencv-python")
# Packages that are imported under another name than their own.
IMPORTED_AS = {"jwt": "pyjwt", "yaml": "pyyaml", "jose": "python-jose", "magic": "python-magic",
               "dotenv": "python-dotenv", "multipart": "python-multipart", "git": "gitpython",
               "github": "pygithub", "telegram": "python-telegram-bot", "docx": "python-docx"}
# Methods that add something to an app.
ADDS = {"get", "post", "put", "patch", "delete", "options", "head", "trace", "api_route", "route",
        "add_api_route", "add_route", "include_router", "mount", "middleware", "add_middleware",
        "exception_handler", "add_exception_handler", "websocket", "on_event"}
ADDING = re.compile(rb"\.(" + "|".join(sorted(ADDS)).encode() + rb")\s*\(")
COMMENT = re.compile(r"(^|\s+)#.*$")
ABSENT = {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}


def scan_app(repo: Path, app_path: str | None = None) -> AppScan:
    """Whether a FastAPI app can move to Azure Functions, and the settings it reads.
    Never raises: what cannot be checked is a blocker."""
    try:
        return _scan_app(Repo(repo), app_path)
    except Exception as error:
        return AppScan(blockers=[_fault(error)])


def scan_triggers(repo: Path, app_path: str | None = None) -> list[Finding]:
    """What keeps a Function app from moving to a VM. Never raises."""
    try:
        return _findings(_triggers(Repo(repo), app_path))
    except Exception as error:
        return [_fault(error)]


def _fault(error: Exception) -> Finding:
    log.error("could not scan the code: %s", type(error).__name__)
    log.debug("where it failed", exc_info=True)
    return Finding(path="", what=FAILED)


def _findings(places: Iterable[Place], once: bool = False) -> list[Finding]:
    """Sorted and without doubles. `once`: of each kind only the first one in a file."""
    found = {}
    for path, line, what in sorted(set(places), key=lambda p: (p[0], p[1] or 0, p[2])):
        kind = (path, what) if once or what == SQLITE_CODE else (path, line, what)
        found.setdefault(kind, Finding(path=path, line=line, what=what))
    return list(found.values())


def _scan_app(repo: Repo, app_path: str | None) -> AppScan:
    entry, app_object, problems = _find_app(repo, app_path)
    if entry is None:
        return AppScan(blockers=_findings(problems))
    layout, problems = _choose_root(repo, entry)
    code = Code([Source(path, module, repo.tree(path))
                 for path, module in sorted(layout.files.items())])
    settings = read_settings(code)
    problems += _reserved_names(repo, layout, entry)
    problems += _added_outside(repo, layout, entry, app_object, code)
    checks = [(problems, settings.warnings),
              _unopened(repo, layout), _requirements(repo, layout.requirements)[1],
              check_code(code, settings.defaults)]
    return AppScan(entry=entry, root=layout.root, module=layout.module, app_object=app_object,
                   files=sorted(layout.files),
                   blockers=_findings(place for blockers, _ in checks for place in blockers),
                   warnings=_findings((place for _, warnings in checks for place in warnings),
                                      once=True),
                   settings=settings.list())


# Finding the app

def _inside(repo: Repo, app_path: str | None) -> str | None:
    """`appPath` as the walk names it, or None. It is only compared, never opened, so it
    cannot lead out of the repository."""
    path = posixpath.normpath(app_path or ".")
    path = "" if path == "." else path
    known = not path or path in repo.python or path in repo.folders
    return path if known and path not in repo.links else None


def _under(place: str, paths: Iterable[str]) -> list[str]:
    """The paths that are `place` or inside it, without tests and built copies."""
    return sorted(p for p in paths if is_app_code(p)
                  and (not place or p == place or p.startswith(f"{place}/")))


def _find_app(repo: Repo, app_path: str | None) -> tuple[str | None, str, list[Place]]:
    """The file and the name of the app; without one, the reasons."""
    place = _inside(repo, app_path)
    if place is None:
        return None, "", [("", None, WRONG_PATH)]
    apps, broken = [], []
    for path in _under(place, repo.python):
        text = repo.read(path)
        if text is not None and b"FastAPI" not in text:
            continue
        tree = repo.tree(path)
        if tree:
            apps += [(path, name) for name in _apps_in(path, tree)]
        elif text is not None or path == place:
            broken.append((path, None, UNREADABLE))
    if len(apps) == 1:
        return *apps[0], []
    if not apps:
        return None, "", [("", None, NO_APP), *broken]
    names = ", ".join(f"{path} ({name})" for path, name in apps[:SHOWN])
    more = f" and {len(apps) - SHOWN} more" if len(apps) > SHOWN else ""
    advice = ("only one can be moved, so appPath must name a file with one app"
              if len({path for path, _ in apps}) == 1 else "set appPath to the right file")
    return None, "", [("", None, f"several FastAPI apps were found: {names}{more}; {advice}")]


def _apps_in(path: str, tree: ast.Module) -> list[str]:
    source = Source(path, "", tree)
    code = Code([source])

    def makes_app(node: ast.AST | None) -> bool:
        return isinstance(node, ast.Call) and (
            code.origin(node.func, (source.names,)) in {*FASTAPI, *factories})

    factories = set()                        # app = create_app(), from a function above it
    for function in tree.body:
        if isinstance(function, ast.FunctionDef):
            made = {target.id for target, value in assignments(function) if makes_app(value)}
            if any(isinstance(node, ast.Return) and (
                    makes_app(node.value) or getattr(node.value, "id", None) in made)
                   for node in own_nodes(function.body)):
                factories.add(f".{function.name}")
    names = {}
    for target, value in sorted(assignments(tree), key=lambda a: (a[0].lineno, a[0].col_offset)):
        if makes_app(value):
            names.setdefault(id(value), target.id)           # a = b = FastAPI() is one app
    mounted = {getattr(given, "id", None) for node in ast.walk(tree)     # part of another app
               if isinstance(node, ast.Call) and _called(node) == "mount"
               for given in [*node.args, *(k.value for k in node.keywords)]}
    return [name for name in dict.fromkeys(names.values()) if name not in mounted]


# The folder that becomes the Function app

@dataclass
class _Layout:
    """The app as Python imports it when `root` is its main folder."""
    root: str
    module: str
    requirements: str | None                 # the path of requirements.txt
    files: dict[str, str] = field(default_factory=dict)      # path and module name
    unopened: list[str] = field(default_factory=list)
    problem: Place | None = None             # why it does not start from there


def _choose_root(repo: Repo, entry: str) -> tuple[_Layout, list[Place]]:
    """The nearest folder with a requirements.txt from which the app starts. Without
    one, the code is still followed as far as possible, so that all blockers show."""
    folder = posixpath.dirname(entry)
    if posixpath.basename(entry) == "__init__.py":
        folder = posixpath.dirname(folder)       # a package is imported from above it
    folders = [folder]
    while folders[-1]:
        folders.append(posixpath.dirname(folders[-1]))
    lists = {f: join(f, "requirements.txt") for f in folders
             if join(f, "requirements.txt") in repo.others}
    nearest = next(iter(lists.values()), None)
    layouts = [_layout(repo, entry, f, lists.get(f, nearest)) for f in folders]
    working = [layout for layout in layouts if not layout.problem]
    for layout in working:
        if layout.root in lists:
            return layout, []
    best = working[0] if working else max(layouts, key=lambda layout: len(layout.files))
    if not lists:
        return best, [("", None, NO_REQUIREMENTS)]
    best.requirements = nearest
    return best, [next(layout.problem for layout in layouts if layout.root in lists)]


def _module(root: str, path: str) -> list[str]:
    """The parts of the name under which Python imports a file from `root`."""
    parts = path[len(join(root, "")):].removesuffix(".py").split("/")
    return parts[:-1] if len(parts) > 1 and parts[-1] == "__init__" else parts


def _layout(repo: Repo, entry: str, root: str, requirements: str | None) -> _Layout:
    parts = _module(root, entry)
    layout = _Layout(root, ".".join(parts), requirements)
    bad = next((p for p in parts if not p.isidentifier() or iskeyword(p)), None)
    if bad:
        layout.problem = (entry, None, BAD_NAME.format(bad))
    packages = _requirements(repo, requirements)[0]
    # Importing app.main also runs app/__init__.py.
    todo = deque([*_resolve(repo, root, layout.module)[0].items(), (entry, layout.module)])
    seen = set()
    while todo:
        path, module = todo.popleft()
        if path in seen:
            continue
        seen.add(path)
        tree = repo.tree(path)
        if tree is None:
            layout.unopened.append(path)
            continue
        layout.files[path] = module
        for wanted in _imports(tree, Source(path, module, tree).package):
            files, works = {}, wanted.name is not None
            if works and (wanted.relative or _is_local(repo, root, wanted.name, packages)):
                files, works = _resolve(repo, root, wanted.name)
            todo.extend(files.items())
            if wanted.needed and not works and not layout.problem:
                layout.problem = (path, wanted.line, NOT_FOUND.format(wanted.shown))
    return layout


@dataclass
class _Import:
    line: int
    shown: str                   # as it is written
    name: str | None             # in full; None when a relative import climbs too high
    relative: bool
    needed: bool                 # the app does not start without it


def _imports(tree: ast.Module, package: str) -> list[_Import]:
    """All imports of a file, also those inside functions, in order."""
    found, todo = [], [(tree, True)]
    while todo:
        node, needed = todo.pop()
        needed = needed and not _may_be_absent(node)
        todo.extend((child, needed) for child in ast.iter_child_nodes(node))
        if isinstance(node, ast.Import):
            found += [_Import(node.lineno, a.name, a.name, False, needed) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            shown, name = "." * node.level + (node.module or ""), absolute(node, package)
            found.append(_Import(node.lineno, shown, name, node.level > 0, needed))
            if name and not is_star(node):       # each can be a module, or only a name in one
                found += [_Import(node.lineno, shown, f"{name}.{a.name}", node.level > 0, False)
                          for a in node.names]
    return sorted(found, key=lambda one: one.line)


def _may_be_absent(node: ast.AST) -> bool:
    """Imports that the code itself expects to fail, or that only a type checker reads."""
    if isinstance(node, ast.If):
        return "TYPE_CHECKING" in (getattr(node.test, "id", ""), getattr(node.test, "attr", ""))
    if isinstance(node, (ast.Try, ast.TryStar)):
        return any(handler.type is None or ABSENT & {getattr(n, "id", "")
                                                     for n in ast.walk(handler.type)}
                   for handler in node.handlers)
    return False


def _is_local(repo: Repo, root: str, name: str, packages: Iterable[str]) -> bool:
    """Whether an import means the app's own code, wherever in the repository it is."""
    top = name.split(".")[0]
    base = join(root, top)
    if base in repo.links or {f"{base}.py", f"{base}/__init__.py"} & repo.python:
        return True
    # A folder without __init__.py, or code in another place, does not hide a library.
    package = IMPORTED_AS.get(top, canonicalize_name(top))
    if top in sys.stdlib_module_names or package in packages or any(
            name.startswith(f"{package}-") for name in packages):    # weaviate-client
        return False
    return base in repo.packages or top in repo.modules


def _resolve(repo: Repo, root: str, name: str) -> tuple[dict[str, str], bool]:
    """The files that Python runs for an import, with their module names, and whether
    all of it is there."""
    files, base, parts = {}, root, name.split(".")
    for count, part in enumerate(parts, 1):
        base, module = join(base, part), ".".join(parts[:count])
        if base in repo.links:
            return {**files, base: module}, True
        if f"{base}/__init__.py" in repo.python:
            files[f"{base}/__init__.py"] = module
        elif f"{base}.py" in repo.python:
            files[f"{base}.py"] = module
            return files, count == len(parts)
        elif base not in repo.packages:
            return files, False
    return files, True


# What would break: around the code

def _unopened(repo: Repo, layout: _Layout) -> Places:
    blockers, warnings = [], []
    for path in layout.unopened:
        if path in repo.links:
            blockers.append((path, None, LINK))
        elif "secret" in posixpath.basename(path).lower():
            warnings.append((path, None, SECRET))
        else:
            blockers.append((path, None, UNREADABLE))
    return blockers, warnings


def _reserved_names(repo: Repo, layout: _Layout, entry: str) -> list[Place]:
    def there(*names: str) -> list[str]:
        paths = [join(layout.root, name) for name in names]
        return [p for p in paths if p in repo.python or p in repo.others]

    places = [(path, None, EXISTING) for path in there("function_app.py", "host.json")]
    places += [(path, None, RESERVED.format(name)) for path, name in
               [(p, "azure") for p in there("azure.py", "azure/__init__.py")]
               + [(p, "function_app") for p in there("function_app/__init__.py")]]
    first = layout.module.split(".")[0]
    if first in ("function_app", "azure"):
        places.append((entry, None, RESERVED.format(first)))
    return places


def _added_outside(repo: Repo, layout: _Layout, entry: str, app_object: str,
                   code: Code) -> list[Place]:
    """Files that import the app and add to it, although the app does not import them:
    they are what runs today, and the scan did not follow them."""
    word = re.compile(rb"\b" + app_object.encode() + rb"\b")
    others = []
    for path in _under(layout.root, repo.python):
        text = None if path in layout.files else repo.read(path)
        if text and word.search(text) and ADDING.search(text) and repo.tree(path):
            others.append(Source(path, ".".join(_module(layout.root, path)), repo.tree(path)))
    if not others:
        return []
    code, app = Code([*code.sources, *others]), f"{layout.module}.{app_object}"
    places = {}
    for source in others:
        lines = [node.lineno for node, scopes in code.visit(source)
                 if isinstance(node, ast.Attribute) and node.attr in ADDS
                 and code.origin(node.value, scopes) == app]
        if lines:
            places[source.path] = min(lines)
    return [(path, line, OUTSIDE.format(entry)) for path, line in places.items()]


def _requirements(repo: Repo, path: str | None) -> tuple[dict[str, int], Places]:
    """The packages in requirements.txt with their lines, and what is wrong with it."""
    packages, blockers = {}, []
    if path is None:
        return packages, ([], [])
    raw = repo.read(path)
    try:
        text = raw.decode("utf-8-sig") if raw is not None else None
    except UnicodeDecodeError:
        text = None
    if text is None:
        return packages, ([(path, None, LINK if path in repo.links else DAMAGED)], [])
    for line, entry in _entries(text):
        name, problem = _entry(entry)
        if name:
            packages.setdefault(name, line)
        if problem and (problem != HASHES or not any(b[2] == HASHES for b in blockers)):
            blockers.append((path, line, problem))       # hashes: usually on every line
    if "fastapi" not in packages and not any(b[2] == OTHER_LIST for b in blockers):
        blockers.append((path, None, NO_FASTAPI))
    warnings = [(path, line, LARGE_PACKAGE.format(package)) for package, line in packages.items()
                if any(package == large or package.startswith(f"{large}-") for large in LARGE)]
    return packages, (blockers, warnings)


def _entries(text: str) -> Iterator[tuple[int, str]]:
    """The entries as pip reads them: without comments, and with split lines joined."""
    start, joined = 0, ""
    for number, line in enumerate(text.splitlines(), 1):
        start = start or number
        if line.endswith("\\") and not line.lstrip().startswith("#"):
            joined += line[:-1]
            continue
        yield start, COMMENT.sub("", joined + line).strip()
        start, joined = 0, ""
    yield start, joined.strip()


def _entry(entry: str) -> tuple[str | None, str | None]:
    """The package that an entry names, and why it blocks a move. An entry can hold a
    password or a private address, so its text is never repeated."""
    if not entry:
        return None, None
    if entry.startswith("-"):
        other = entry.startswith(("-r", "-c", "--requirement", "--constraint"))
        return None, OTHER_LIST if other else PIP_OPTION
    if "://" in entry:
        return None, WEB_ADDRESS
    entry, _, option = entry.partition(" --")
    try:
        name = canonicalize_name(Requirement(entry).name)
    except (ValueError, RecursionError):
        return None, BAD_LINE
    return name, (HASHES if option.startswith("hash") else PIP_OPTION) if option else None


# Function apps

def _triggers(repo: Repo, app_path: str | None) -> list[Place]:
    place = _inside(repo, app_path)
    if place is None:
        return [("", None, WRONG_PATH)]
    if place in repo.python:
        place = posixpath.dirname(place)     # its other functions are beside it
    found, broken = [], []
    for path in _under(place, repo.python | repo.others | repo.links):
        name = posixpath.basename(path)
        if path in repo.links:
            broken.append((path, None, LINK))
        elif name == "function.json" or path in repo.python and "secret" not in name.lower():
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
        if isinstance(node, ast.Call) and _called(node) in ("AsgiFunctionApp", "WsgiFunctionApp"):
            found.append((node.lineno, "http"))
        for decorator in getattr(node, "decorator_list", ()):
            name = _called(decorator)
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


def _called(node: ast.AST) -> str:
    """The last part of what is called: "route" for `@app.route(...)`."""
    node = node.func if isinstance(node, ast.Call) else node
    return getattr(node, "attr", "") or getattr(node, "id", "")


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
