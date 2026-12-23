"""A customer's repository as text: its files, and what the names in the code stand for.

Nothing is imported or run. Every path comes from one walk that follows no links,
so nothing outside the repository can be opened.
"""
import ast
import os
import posixpath
import warnings
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from ai_service.locator.safety import is_readable

NEVER_READ = {"venv", "node_modules", "site-packages", "__pycache__"}
# Code here is no app of its own. It is read only when the app imports it.
NOT_THE_APP = {"tests", "test", "dist", "build"}
OTHER_FILES = {"requirements.txt", "host.json", "function.json"}
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)

# The names that `from x import *` brings along, for the libraries that a rule knows.
STARS = {
    "asyncio": ("create_task", "ensure_future"),
    "concurrent.futures": ("ProcessPoolExecutor",),
    "fastapi": ("FastAPI", "BackgroundTasks"),
    "multiprocessing": ("Process", "Pool"),
    "os": ("environ", "getenv"),
    "pydantic": ("BaseSettings", "Field"),
    "pydantic_settings": ("BaseSettings",),
    "subprocess": ("Popen",),
    "threading": ("Thread", "Timer"),
}
Scopes = tuple[dict[str, str], ...]      # what each name stands for, innermost scope first


class Repo:
    """The names of the files that matter, and the syntax tree of each file once."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.folders: set[str] = set()
        self.python: set[str] = set()
        self.others: set[str] = set()        # the OTHER_FILES
        self.links: set[str] = set()         # files and folders; never followed
        self.packages: set[str] = set()      # folders with a .py file somewhere in them
        self._trees: dict[str, ast.Module | None] = {}
        for here, folders, names in os.walk(folder):
            place = Path(here).relative_to(folder).as_posix()
            self.folders.add(place)
            folders[:] = [n for n in folders if _is_text(n) and n not in NEVER_READ
                          and not n.startswith(".")]
            self.links.update(join(place, n) for n in folders
                              if os.path.islink(os.path.join(here, n)))
            for name in names:
                self._add(join(place, name), name)
        # Every name that an import could mean, wherever in the repository it is.
        self.modules = {PurePosixPath(p).stem for p in self.python | self.packages | self.links
                        if is_app_code(p)}

    def _add(self, path: str, name: str) -> None:
        if name in OTHER_FILES:
            self.others.add(path)
        elif name.endswith(".py") and not name.startswith(".") and _is_text(name):
            self.python.add(path)
            folder = posixpath.dirname(path)
            while folder and folder not in self.packages:
                self.packages.add(folder)
                folder = posixpath.dirname(folder)
        else:
            return
        if (self.folder / path).is_symlink():
            self.links.add(path)

    def read(self, path: str) -> bytes | None:
        """None for a file that may not or cannot be read."""
        file = self.folder / path
        try:
            return file.read_bytes() if is_readable(file) else None
        except OSError:
            return None

    def tree(self, path: str) -> ast.Module | None:
        """None for a file that cannot be read as Python."""
        if path not in self._trees:
            code = self.read(path)
            self._trees[path] = None if code is None else _parse(code)
        return self._trees[path]


@dataclass
class Source:
    path: str
    module: str                              # as the app imports it, "app.main"
    tree: ast.Module
    names: dict[str, str] = field(default_factory=dict)      # of the module itself
    stars: list[str] = field(default_factory=list)           # modules in `from x import *`

    @property
    def package(self) -> str:
        """What a relative import starts from."""
        if posixpath.basename(self.path) == "__init__.py":
            return self.module
        return self.module.rpartition(".")[0]


class Code:
    """The files of one app, and what the names in them stand for."""

    def __init__(self, sources: list[Source]):
        self.sources = sources
        self._names = {source.module: source.names for source in sources}
        self._local = {source.module.split(".")[0] for source in sources}
        self._texts: dict[str, str] = {}
        for source in sources:
            source.names.update(_module_names(source))
        self._share_stars()
        for source in sources:
            for target, value in assignments(source.tree):
                text = plain_text(value)
                if text is not None:
                    self._texts[f"{source.module}.{target.id}"] = text

    def _share_stars(self) -> None:
        """Local modules hand their names on through `from x import *`, also in a row."""
        todo = True
        while todo:
            todo = [(source.names, name, origin)
                    for source in self.sources for star in source.stars
                    for name, origin in self._names.get(star, {}).items()
                    if name not in source.names]
            for names, name, origin in todo:
                names[name] = origin

    def visit(self, source: Source) -> Iterator[tuple[ast.AST, Scopes]]:
        """Every node with the names known where it stands. Inside a function there is
        more than one scope. No recursion: a customer's code can be nested very deep."""
        todo: list[tuple[ast.AST, Scopes]] = [(source.tree, (source.names,))]
        while todo:
            node, scopes = todo.pop()
            yield node, scopes
            inner, body = scopes, []
            if isinstance(node, FUNCTIONS):
                body = node.body if isinstance(node.body, list) else [node.body]
                inner = (_function_names(node, body, source.package, scopes), *scopes)
            inside = {id(child) for child in body}
            # Decorators, defaults and annotations belong to the scope around it.
            todo.extend((child, inner if id(child) in inside else scopes)
                        for child in ast.iter_child_nodes(node))

    def origin(self, node: ast.AST, scopes: Scopes) -> str:
        """Where a name really comes from: "threading.Thread" for `T` after
        `from threading import Thread as T`. "" when that cannot be told."""
        name = _origin(node, scopes)
        for _ in range(20):                  # modules can hand a name on in a circle
            further = self._handed_on(name)
            if further == name:
                break
            name = further
        return name

    def _handed_on(self, name: str) -> str:
        parts = name.split(".")
        if parts[0] not in self._local:
            return name
        for cut in range(len(parts) - 1, 0, -1):
            names = self._names.get(".".join(parts[:cut]), {})
            if parts[cut] in names:
                return ".".join([names[parts[cut]], *parts[cut + 1:]])
        return name

    def is_local(self, name: str) -> bool:
        """Whether a name is the app's own, also when a library has the same one."""
        return name.split(".")[0] in self._local

    def is_module(self, name: str) -> bool:
        return name in self._names

    def text(self, node: ast.AST | None, scopes: Scopes) -> str | None:
        """A text in the code, also through a constant of a module."""
        text = plain_text(node)
        if text is None and isinstance(node, (ast.Name, ast.Attribute)):
            return self._texts.get(self.origin(node, scopes))
        return text


def join(folder: str, name: str) -> str:
    return name if folder in ("", ".") else f"{folder}/{name}"


def is_app_code(path: str) -> bool:
    return not NOT_THE_APP & set(path.split("/"))


def plain_text(node: ast.AST | None) -> str | None:
    """A text as it is written. What is worked out while running becomes {}."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = node.values
    elif is_joined(node):
        parts, todo = [], [node]
        while todo:                          # from the last part to the first
            part = todo.pop()
            if is_joined(part):
                todo += [part.left, part.right]
            else:
                parts.insert(0, part)
    else:
        return None
    texts = [part.value for part in parts if _is_plain(part)]
    return "".join(part.value if _is_plain(part) else "{}" for part in parts) if texts else None


def is_joined(node: ast.AST | None) -> bool:
    return isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add)


def _is_plain(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def own_nodes(body: list, stop: tuple = (*FUNCTIONS, ast.ClassDef)) -> Iterator[ast.AST]:
    """The nodes of one scope, in no order. What is inside a `stop` node is left out."""
    todo = list(body)
    while todo:
        node = todo.pop()
        yield node
        if not isinstance(node, stop):
            todo.extend(ast.iter_child_nodes(node))


def assignments(tree: ast.Module) -> Iterator[tuple[ast.Name, ast.AST]]:
    """Each name a module gives a value to, with that value, outside functions."""
    for node in own_nodes(tree.body):
        if isinstance(node, ast.Assign):
            pairs = [(target, node.value) for target in node.targets]
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value:
            pairs = [(node.target, node.value)]
        else:
            continue
        for target, value in pairs:
            if isinstance(target, ast.Tuple) and isinstance(value, ast.Tuple):
                pairs.extend(zip(target.elts, value.elts))       # a, b = {}, []
            elif isinstance(target, ast.Name):
                yield target, value


def absolute(node: ast.ImportFrom, package: str) -> str | None:
    """The full name of the module; None for a relative import that climbs too high."""
    if not node.level:
        return node.module
    parts = package.split(".") if package else []
    if node.level > len(parts):
        return None
    return ".".join(parts[:len(parts) - node.level + 1] + [node.module] * bool(node.module))


def is_star(node: ast.AST) -> bool:
    return isinstance(node, ast.ImportFrom) and node.names[0].name == "*"


def _is_text(name: str) -> bool:
    """Linux allows file names that are no valid text, and no report could print them."""
    try:
        name.encode()
        return True
    except UnicodeEncodeError:
        return False


def _parse(code: bytes) -> ast.Module | None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")      # they are about the customer's code
            tree = ast.parse(code)
    except Exception:       # wrong syntax, an unknown encoding, or nested too deep
        return None
    todo = [tree]
    while todo:             # not ast.walk, which looks at the children too early
        node = todo.pop()
        for name, value in ast.iter_fields(node):
            if isinstance(value, list):
                value[:] = [_without_getattr(v) for v in value]
            else:
                setattr(node, name, _without_getattr(value))
        todo.extend(ast.iter_child_nodes(node))
    return tree


def _without_getattr(node):
    """`getattr(x, "name")` as `x.name`, so that no rule has to know both."""
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "getattr" and len(node.args) > 1
            and plain_text(node.args[1]) is not None):
        plain = ast.Attribute(node.args[0], plain_text(node.args[1]), ast.Load())
        return ast.copy_location(plain, node)
    return node


def _origin(node: ast.AST, scopes: Scopes) -> str:
    rest = []
    while not isinstance(node, ast.Name):
        if isinstance(node, ast.Attribute):
            rest.append(node.attr)
            node = node.value
        elif isinstance(node, ast.Call):
            rest.append("()")
            node = node.func
        else:
            return ""
    # A name that no scope knows is one of Python's own, such as `open`.
    first = next((names[node.id] for names in scopes if node.id in names), node.id)
    return ".".join([first, *reversed(rest)]) if first else ""


def _module_names(source: Source) -> dict[str, str]:
    nodes = list(own_nodes(source.tree.body))
    nodes += [n for n in own_nodes(source.tree.body, stop=FUNCTIONS)     # also in a class
              if isinstance(n, (ast.Import, ast.ImportFrom))]
    source.stars = [absolute(n, source.package) or "" for n in nodes if is_star(n)]
    return _names(nodes, source.package, (), lambda name: f"{source.module}.{name}")


def _function_names(node, body: list, package: str, scopes: Scopes) -> dict[str, str]:
    """The names of a function itself, which hide the same names of the module."""
    nodes = list(own_nodes(body, stop=FUNCTIONS))
    names = _names(nodes, package, scopes, lambda name: "")
    arguments = node.args
    for argument in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs,
                     arguments.vararg, arguments.kwarg):
        if argument:
            names[argument.arg] = ""
    for declared in nodes:
        if isinstance(declared, (ast.Global, ast.Nonlocal)):
            for name in declared.names:
                names.pop(name, None)
    return names


def _names(nodes: list, package: str, scopes: Scopes,
           own: Callable[[str], str]) -> dict[str, str]:
    names = {}
    for node in nodes:
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            names[node.id] = own(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                               ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
            names[node.name] = own(node.name)
    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(_imported(node, package))
    given = Counter(n.id for n in nodes if isinstance(n, ast.Name)
                    and isinstance(n.ctx, ast.Store))
    # A name that is given twice can stand for either, so it stands for itself.
    renamed = [n for n in nodes if isinstance(n, ast.Assign) and len(n.targets) == 1
               and isinstance(n.targets[0], ast.Name) and given[n.targets[0].id] == 1]
    for node in sorted(renamed, key=lambda n: n.lineno):
        origin = _origin(node.value, (names, *scopes))
        # Another name for the same thing: `T = Thread`, or `loop = asyncio.get_event_loop()`.
        if origin and (isinstance(node.value, (ast.Name, ast.Attribute))
                       or origin.startswith("asyncio.")):
            names[node.targets[0].id] = origin
    return names


def _imported(node: ast.Import | ast.ImportFrom, package: str) -> dict[str, str]:
    """The names an import statement makes, each with where it comes from."""
    if isinstance(node, ast.Import):
        return {a.asname or a.name.split(".")[0]: a.name if a.asname else a.name.split(".")[0]
                for a in node.names}
    module = absolute(node, package)
    if is_star(node):
        return {name: f"{module}.{name}" for name in STARS.get(module, ())}
    return {a.asname or a.name: f"{module}.{a.name}" for a in node.names} if module else {}
