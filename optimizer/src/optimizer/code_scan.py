"""Reads an app's code and finds what would break after a move to another Azure service.

No model is asked and nothing is run. The rules are one-sided on purpose: a wrong
blocker only hides a move, a missed one breaks somebody's app.
"""
import ast
import builtins
import hashlib
import logging
import posixpath
import re
import sys
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from keyword import iskeyword
from pathlib import Path

from packaging.utils import canonicalize_name

from optimizer.code_reader import (LINK, SECRET, UNREADABLE, WRONG_PATH, Code, Place, Places,
                                   Repo, Scopes, Source, absolute, assignments, called, is_star,
                                   join, own_nodes)
from optimizer.code_requirements import check_requirements, package_names, read_requirements
from optimizer.code_rules import FASTAPI, SQLITE_CODE, check_code
from optimizer.code_settings import read_settings
from optimizer.code_triggers import find_triggers
from optimizer.models import AppScan, Finding

log = logging.getLogger(__name__)

# What the code does and why it matters, for a reader who may not program.
FAILED = "the code could not be checked because of a fault in the scan"
NO_APP = ("no FastAPI app was found; set appPath to the file with a line such as "
          "app = FastAPI()")
OTHER_FRAMEWORK = "only FastAPI apps can be moved by this version, and this app uses {}"
NO_REQUIREMENTS = ("requirements.txt is missing: it must be in the folder of the app or in one "
                   "above it")
NOT_FOUND = ("imports {}, which is not found from the folder with requirements.txt, so the app "
             "would not start")
BAD_NAME = "cannot be imported because of the name {}, so the app would not start"
NOT_LISTED = ("imports {}, which is neither part of Python nor named in requirements.txt; check "
              "that another package brings it")
ONLY_WINDOWS = "uses {}, which works only on Windows, and this plan runs Linux"
OUTSIDE = ("adds to the app, but {} does not import it, so this part would be missing after the "
           "move")
EXISTING = "is part of an Azure Functions configuration, which the move would replace"
RESERVED = "has the name {}, which Azure Functions needs for itself"
SHOWN = 5                   # apps listed when there are several
# Packages that are imported under another name than their own. The names of some start
# with this one: opencv-python, opencv-python-headless.
IMPORTED_AS = {"jwt": "pyjwt", "yaml": "pyyaml", "jose": "python-jose", "magic": "python-magic",
               "dotenv": "python-dotenv", "multipart": "python-multipart", "git": "gitpython",
               "github": "pygithub", "telegram": "python-telegram-bot", "docx": "python-docx",
               "PIL": "pillow", "bs4": "beautifulsoup4", "cv2": "opencv", "sklearn": "scikit-learn",
               "skimage": "scikit-image", "dateutil": "python-dateutil", "attr": "attrs",
               "OpenSSL": "pyopenssl", "Crypto": "pycryptodome", "nacl": "pynacl",
               "fitz": "pymupdf", "bson": "pymongo", "gridfs": "pymongo", "zmq": "pyzmq",
               "MySQLdb": "mysqlclient", "grpc": "grpcio", "slugify": "python-slugify",
               "decouple": "python-decouple", "socketio": "python-socketio",
               "pptx": "python-pptx", "ldap": "python-ldap", "dns": "dnspython",
               "serial": "pyserial", "pkg_resources": "setuptools"}
# FastAPI brings these itself, and that it is missing is a finding of its own.
WITH_FASTAPI = {"fastapi", "starlette", "pydantic", "pydantic_core", "anyio", "typing_extensions",
                "annotated_types"}
WINDOWS = {"pythoncom", "pywintypes", "winreg", "winsound", "msvcrt", "wmi", "_winapi"}
FRAMEWORK = re.compile(rb"^[ \t]*(?:from|import)[ \t]+(fastapi|flask|django)\b", re.MULTILINE)
# Methods that add something to an app.
ADDS = {"get", "post", "put", "patch", "delete", "options", "head", "trace", "api_route", "route",
        "add_api_route", "add_route", "include_router", "mount", "middleware", "add_middleware",
        "exception_handler", "add_exception_handler", "websocket", "on_event"}
# What gets the app only to run or test it.
ONLY_RUN = ("uvicorn.", "hypercorn.", "gunicorn.", "granian.", "mangum.", "httpx.",
            "fastapi.testclient.", "starlette.testclient.")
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
        return _findings(find_triggers(Repo(repo), app_path))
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
    code.forget(settings.defaults)
    problems += _reserved_names(repo, layout, entry)
    problems += _added_outside(repo, layout, entry, app_object, code)
    checks = [(problems, settings.warnings), _unopened(repo, layout), _libraries(repo, layout),
              check_code(code, settings.defaults, f"{layout.module}.{app_object}")]
    if layout.requirements:
        checks.append(check_requirements(repo, layout.requirements))
    return AppScan(entry=entry, root=layout.root, module=layout.module, app_object=app_object,
                   files=sorted(layout.files),
                   blockers=_findings(place for blockers, _ in checks for place in blockers),
                   warnings=_findings((place for _, warnings in checks for place in warnings),
                                      once=True),
                   settings=settings.list(),
                   digests={path: hashlib.sha256(data).hexdigest()
                            for path in [*sorted(layout.files), layout.requirements]
                            if path and (data := repo.once(path)) is not None})


# Finding the app

def _find_app(repo: Repo, app_path: str | None) -> tuple[str | None, str, list[Place]]:
    """The file and the name of the app; without one, the reasons."""
    place = repo.inside(app_path)
    if place is None:
        return None, "", [("", None, WRONG_PATH)]
    apps, broken = [], []
    for path in repo.under(place, repo.python):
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
        return None, "", [("", None, _no_app(repo, place)), *broken]
    names = ", ".join(f"{path} ({name})" for path, name in apps[:SHOWN])
    more = f" and {len(apps) - SHOWN} more" if len(apps) > SHOWN else ""
    advice = ("only one can be moved, so appPath must name a file with one app"
              if len({path for path, _ in apps}) == 1 else "set appPath to the right file")
    return None, "", [("", None, f"several FastAPI apps were found: {names}{more}; {advice}")]


def _no_app(repo: Repo, place: str) -> str:
    """Why there is no app: with another framework, appPath would not help."""
    used = {found.decode().title() for path in repo.under(place, repo.python)
            for found in FRAMEWORK.findall(repo.read(path) or b"")}
    if not used or "Fastapi" in used:
        return NO_APP
    return OTHER_FRAMEWORK.format(" and ".join(sorted(used)))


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
               if isinstance(node, ast.Call) and called(node) == "mount"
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
    packages = package_names(read_requirements(repo, requirements) or "") if requirements else {}
    # Importing app.main also runs app/__init__.py.
    todo = deque([*repo.resolve(root, layout.module)[0].items(), (entry, layout.module)])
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
                files, works = repo.resolve(root, wanted.name)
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
    if top in sys.stdlib_module_names or _package(top) in packages:
        return False
    # `import weaviate` comes from weaviate-client, but not when a folder here has the name.
    return base in repo.packages or top in repo.modules and not _has_similar(top, packages)


def _package(top: str) -> str:
    return IMPORTED_AS.get(top, canonicalize_name(top))


def _has_similar(top: str, packages: Iterable[str]) -> bool:
    return any(name.startswith(f"{_package(top)}-") for name in packages)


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


def _libraries(repo: Repo, layout: _Layout) -> Places:
    """What the app imports from outside that Linux does not have, or that nothing installs."""
    text = read_requirements(repo, layout.requirements) if layout.requirements else None
    packages, blockers, missing = package_names(text or ""), [], {}
    for path, module in sorted(layout.files.items()):
        tree = repo.tree(path)
        for wanted in _imports(tree, Source(path, module, tree).package):
            if not wanted.needed or wanted.relative or _is_local(repo, layout.root, wanted.name,
                                                                 packages):
                continue
            top = wanted.name.split(".")[0]
            if top in WINDOWS or top.startswith("win32"):
                blockers.append((path, wanted.line, ONLY_WINDOWS.format(top)))
            elif (text is not None and top not in sys.stdlib_module_names | WITH_FASTAPI
                    and _package(top) not in packages and not _has_similar(top, packages)):
                missing.setdefault(top, (path, wanted.line, NOT_LISTED.format(top)))
    return blockers, list(missing.values())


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
    they are what runs today, and the scan did not follow them. They can be anywhere."""
    app = f"{layout.module}.{app_object}"
    # The files that have the app, with the name they give it.
    known = {(entry, app_object)} | {
        (source.path, name) for source in code.sources
        for name, origin in source.names.items() if code.follow(origin) == app}
    word = re.compile(rb"\b" + app_object.encode() + rb"\b")
    others, broken = {}, {}
    for path in repo.under("", repo.python):
        text = None if path in layout.files or _is_test(path) else repo.read(path)
        if text and word.search(text) and b"import" in text:
            if repo.tree(path):
                source = Source(path, ".".join(_module("", path)), repo.tree(path))
                others[path] = Code([source])
                for star in source.stars:                # from core import *
                    source.names.setdefault(app_object, f"{star}.{app_object}")
            else:
                broken[path] = text

    def is_app(path: str, origin: str) -> bool:
        module, _, name = origin.rpartition(".")
        return any(name == given and _brings(repo, path, module, file) for file, given in known)

    more = True
    while more:                              # such a file can hand the app on to the next
        more = {(path, name) for path, other in others.items()
                for name, origin in other.sources[0].names.items()
                if is_app(path, origin)} - known
        known |= more
    places = []
    for path, other in others.items():
        lines = [node.lineno for node, scopes in other.visit(other.sources[0])
                 if _adds(node, other, scopes, lambda origin: is_app(path, origin))]
        if lines:
            places.append((path, min(lines), OUTSIDE.format(entry)))
    modules = "|".join(sorted({re.escape(_module("", file)[-1]) for file, _ in known}))
    # Two searches in each line: one pattern for both takes minutes on a very long line.
    imports = [re.compile(rb"\b(from|import)\b"), re.compile(rf"\b({modules})\b".encode())]
    return places + [(path, None, UNREADABLE) for path, text in broken.items()
                     if path not in layout.unopened
                     and any(all(part.search(line) for part in imports)
                             for line in text.splitlines())]


def _is_test(path: str) -> bool:
    name = posixpath.basename(path)
    return name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"


def _brings(repo: Repo, path: str, module: str, wanted: str) -> bool:
    """Whether importing `module` in the file `path` brings the file `wanted`. Which folder
    Python starts from is not known, so the nearest one that has such a module counts."""
    folder = path
    while folder and module:
        folder = posixpath.dirname(folder)
        files, _ = repo.resolve(folder, module)
        for file, name in files.items():
            if name == module:
                return file == wanted
    return bool(module) and f".{'.'.join(_module('', wanted))}".endswith(f".{module}")


def _adds(node: ast.AST, code: Code, scopes: Scopes, is_app: Callable[[str], bool]) -> bool:
    """`app.include_router(...)`, or `setup(app)` with a function that may do the same."""
    if isinstance(node, ast.Attribute):
        return node.attr in ADDS and is_app(code.origin(node.value, scopes))
    if not isinstance(node, ast.Call):
        return False
    name = code.origin(node.func, scopes)
    if name.startswith(ONLY_RUN) or hasattr(builtins, name):
        return False
    return any(is_app(code.origin(given, scopes))
               for given in [*node.args, *(k.value for k in node.keywords)])
