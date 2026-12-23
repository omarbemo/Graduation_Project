"""A customer's repository as text: its files, and what the names in the code stand for.

Nothing is imported or run. Every path comes from one walk that follows no links,
so nothing outside the repository can be opened.
"""
import ast
import os
import posixpath
import warnings
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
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
    "asyncio": ("create_task", "ensure_future", "Queue", "LifoQueue", "PriorityQueue"),
    "chromadb": ("PersistentClient",),
    "concurrent.futures": ("ProcessPoolExecutor", "ThreadPoolExecutor"),
    "duckdb": ("connect",),
    "fastapi": ("FastAPI", "BackgroundTasks"),
    "multiprocessing": ("Process", "Pool"),
    "os": ("environ", "getenv", "popen", "system"),
    "pydantic": ("BaseSettings", "Field"),
    "pydantic_settings": ("BaseSettings",),
    "queue": ("Queue", "LifoQueue", "PriorityQueue", "SimpleQueue"),
    "shelve": ("open",),
    "subprocess": ("Popen", "call", "check_call", "check_output", "run"),
    "threading": ("Thread", "Timer"),
    "tinydb": ("TinyDB",),
}
Scopes = tuple[dict[str, str], ...]      # what each name stands for, innermost scope first
Place = tuple[str, int | None, str]      # path, line, and what was found there
Places = tuple[list[Place], list[Place]]     # blockers and warnings

# Why a file was not checked, for a reader who may not program.
UNREADABLE = ("could not be checked: it is too large, damaged, or written for a newer Python than "
              "this check knows")
DAMAGED = "could not be checked: it is too large or damaged"
LINK = "is a link to another place, so it could not be checked"
SECRET = 'was not opened because its name contains "secret", so it could not be checked'
WRONG_PATH = ("appPath must name a Python file or a folder inside the repository, and not a link, "
              "a hidden folder or installed packages")


class Repo:
    """The names of the files that matter, and the syntax tree of each file once."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.folders: set[str] = set()
        self.python: set[str] = set()
        self.others: set[str] = set()        # the OTHER_FILES
        self.links: set[str] = set()         # files and folders; never followed
        self.packages: set[str] = set()      # folders with a .py file somewhere in them
        self._once: dict[str, bytes | None] = {}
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

    def once(self, path: str) -> bytes | None:
        """The same as `read`, but later calls give the same bytes, also after an edit."""
        if path not in self._once:
            self._once[path] = self.read(path)
        return self._once[path]

    def tree(self, path: str) -> ast.Module | None:
        """None for a file that cannot be read as Python."""
        if path not in self._trees:
            code = self.once(path)
            self._trees[path] = None if code is None else _parse(code)
        return self._trees[path]

    def inside(self, app_path: str | None) -> str | None:
        """`appPath` as the walk names it, or None. It is only compared, never opened, so
        it cannot lead out of the repository."""
        path = posixpath.normpath(app_path or ".")
        path = "" if path == "." else path
        known = not path or path in self.python or path in self.folders
        return path if known and path not in self.links else None

    def under(self, place: str, paths: Iterable[str]) -> list[str]:
        """The paths that are `place` or inside it, without tests and built copies."""
        return sorted(p for p in paths if is_app_code(p)
                      and (not place or p == place or p.startswith(f"{place}/")))

    def resolve(self, root: str, name: str) -> tuple[dict[str, str], bool]:
        """The files that Python runs to import `name` from `root`, with their module
        names, and whether all of it is there."""
        files, base, parts = {}, root, name.split(".")
        for count, part in enumerate(parts, 1):
            base, module = join(base, part), ".".join(parts[:count])
            if base in self.links:
                return {**files, base: module}, True
            if f"{base}/__init__.py" in self.python:
                files[f"{base}/__init__.py"] = module
            elif f"{base}.py" in self.python:
                files[f"{base}.py"] = module
                return files, count == len(parts)
            elif base not in self.packages:
                return files, False
        return files, True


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


@dataclass
class Class:
    source: Source
    node: ast.ClassDef
    scopes: Scopes                           # the names known where it stands
    bases: list[str]                         # where they come from, in full

    @property
    def name(self) -> str:
        return f"{self.source.module}.{self.node.name}"


class Code:
    """The files of one app, and what the names in them stand for.

    A class of the app is "store.Todos"; what `Todos()` gives, and so `self`, is
    "store.Todos.()"."""

    def __init__(self, sources: list[Source]):
        self.sources = sources
        self._names = {source.module: source.names for source in sources}
        self._local = {source.module.split(".")[0] for source in sources}
        self._texts: dict[str, ast.AST] = {}     # the constants, by their full names
        self.fallbacks: set[int] = set()         # the ids of those that only fill a gap
        self.classes: dict[str, Class] = {}
        # What each variable is given and each function returns, by their full names.
        self._given: dict[str, list[tuple[ast.AST, Scopes]]] = {}
        for source in sources:
            source.names.update(_module_names(source))
        self._share_stars()
        for source in sources:
            self._add_texts(source.module, source.tree)
            given = _given(source)
            for node, scopes in self.visit(source):
                for name in given.get(id(node), ()):
                    self._given.setdefault(name, []).append((node, scopes))
                if isinstance(node, ast.ClassDef):
                    one = Class(source, node, scopes, [self.origin(base, scopes)
                                                       for base in node.bases])
                    self._add_texts(one.name, node)
                    self.classes[one.name] = one
        self.instances = self._name_instances()

    def _add_texts(self, owner: str, body: ast.AST, given: Iterable[str] = ()) -> None:
        """The texts that names stand for. When a name also gets something else, or is one
        of the arguments `given`, its text is a fallback: `if not host: host = "x"`."""
        pairs = [(target, value) for target, value in assignments(body)
                 if not _changes(target.id, value)]
        other = {target.id for target, value in pairs
                 if plain_text(value) is None and not isinstance(value, ast.Constant)}
        for target, value in pairs:
            if plain_text(value) is not None:
                self._texts[f"{owner}.{target.id}"] = value
                if target.id in other or target.id in given:
                    self.fallbacks.add(id(value))

    def forget(self, defaults: set[int]) -> None:
        """Texts that are only the default of a setting are no constants."""
        self._texts = {name: node for name, node in self._texts.items()
                       if id(node) not in defaults}

    def _name_instances(self) -> set[str]:
        """The classes of which a module makes an object when it is imported. The object's
        name then stands for the class: `todos = Todos()`."""
        made = set()
        for source in self.sources:
            given = Counter(target.id for target, _ in assignments(source.tree))
            for target, value in assignments(source.tree):
                name = (self.origin(value.func, (source.names,))
                        if isinstance(value, ast.Call) else "")
                if name in self.classes:
                    made.add(name)
                    if given[target.id] == 1:            # otherwise it can also be a dict
                        source.names[target.id] = f"{name}.()"
        return made

    def family(self, name: str) -> Iterator[Class]:
        """A class and the app's own classes it is based on, nearest first."""
        todo, seen = [name], set()
        while todo:
            name = todo.pop(0)
            if name in self.classes and name not in seen:
                seen.add(name)
                yield self.classes[name]
                todo.extend(self.classes[name].bases)

    def made(self, value: ast.AST | None, scopes: Scopes
             ) -> Iterator[tuple[ast.AST, Scopes]]:
        """A value, and what it comes from: what its variable is given, and what the app's
        own function returns that makes it."""
        todo, seen = [(value, scopes)], set()
        while todo:
            value, scopes = todo.pop(0)
            value = value.value if isinstance(value, ast.Await) else value
            if value is None or id(value) in seen:
                continue
            seen.add(id(value))
            yield value, scopes
            node = value.func if isinstance(value, ast.Call) else value
            todo += self._given.get(self.origin(node, scopes), ())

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
        methods: dict[int, str] = {}         # by the id of the function: its class
        while todo:
            node, scopes = todo.pop()
            yield node, scopes
            inner, body = scopes, []
            if isinstance(node, ast.ClassDef):
                methods.update((id(child), f"{source.module}.{node.name}") for child in node.body)
            elif isinstance(node, FUNCTIONS):
                body = node.body if isinstance(node.body, list) else [node.body]
                given = _argument_names(node, methods.get(id(node)))
                inner = (_function_names(node, body, source.package, (given, *scopes)), *scopes)
                if isinstance(node.body, list):
                    self._add_texts(f"<{id(node)}>", node, given)
            inside = {id(child) for child in body}
            # Decorators, defaults and annotations belong to the scope around it.
            todo.extend((child, inner if id(child) in inside else scopes)
                        for child in ast.iter_child_nodes(node))

    def origin(self, node: ast.AST, scopes: Scopes) -> str:
        """Where a name really comes from: "threading.Thread" for `T` after
        `from threading import Thread as T`. "" when that cannot be told."""
        return self.follow(_origin(node, scopes))

    def follow(self, name: str) -> str:
        """The same name where it is defined, when other local modules only hand it on."""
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

    def text(self, node: ast.AST | None, scopes: Scopes, sure: bool = False) -> str | None:
        """A text in the code, also through the constants in it: `f"redis://{HOST}"`. Only
        to compare it with something, never to show it. `sure`: without the fallbacks."""
        def constant(part: ast.AST) -> str | None:
            if not isinstance(part, (ast.Name, ast.Attribute)):
                return None
            # What an object has can come from its class: `Config().HOST`.
            found = self._texts.get(self.origin(part, scopes).replace(".()", ""))
            return None if sure and id(found) in self.fallbacks else plain_text(found)

        return plain_text(node, constant)


def join(folder: str, name: str) -> str:
    return name if folder in ("", ".") else f"{folder}/{name}"


def is_app_code(path: str) -> bool:
    return not NOT_THE_APP & set(path.split("/"))


def plain_text(node: ast.AST | None, constant: Callable[[ast.AST], str | None] = lambda _: None
               ) -> str | None:
    """A text as it is written, with its parts joined. `constant` may know the text of a
    name; whatever else is worked out while running becomes {}."""
    texts, todo = [], [node]
    while todo:                              # from the last part to the first
        part = todo.pop()
        if is_joined(part):
            todo += [part.left, part.right]
        elif isinstance(part, ast.JoinedStr):
            todo += part.values
        elif isinstance(part, ast.FormattedValue):
            todo.append(part.value)
        elif isinstance(part, ast.Constant) and isinstance(part.value, str):
            texts.append(part.value)
        else:
            texts.append(constant(part))
    if all(text is None for text in texts):
        return None
    return "".join("{}" if text is None else text for text in reversed(texts))


def is_joined(node: ast.AST | None) -> bool:
    return isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add)


def called(node: ast.AST) -> str:
    """The last part of what is called: "route" for `@app.route(...)`."""
    node = node.func if isinstance(node, ast.Call) else node
    return getattr(node, "attr", "") or getattr(node, "id", "")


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


def _argument_names(node: ast.AST, owner: str | None) -> dict[str, str]:
    """The arguments of a function. For a method of the class `owner`, `self` and `cls`
    stand for that; but in `__init__` nothing is shared yet."""
    given = node.args
    names = {argument.arg: f"<{id(node)}>.{argument.arg}"
             for argument in (*given.posonlyargs, *given.args, *given.kwonlyargs, given.vararg,
                              given.kwarg) if argument}
    if owner and given.args and not isinstance(node, ast.Lambda):
        kinds = {called(decorator) for decorator in node.decorator_list}
        if "staticmethod" not in kinds and node.name not in ("__init__", "__new__",
                                                             "__post_init__"):
            names[given.args[0].arg] = owner if "classmethod" in kinds else f"{owner}.()"
    return names


def _function_names(node, body: list, package: str, scopes: Scopes) -> dict[str, str]:
    """The names of a function itself, which hide the same names of the module. The first
    of the `scopes` has its arguments."""
    nodes = list(own_nodes(body, stop=FUNCTIONS))
    names = {**scopes[0], **_names(nodes, package, scopes, lambda name: f"<{id(node)}>.{name}")}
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
                       or origin.startswith("asyncio.") and origin.endswith("_loop.()")):
            names[node.targets[0].id] = origin
    return names


def _given(source: Source) -> dict[int, list[str]]:
    """The ids of the values that the variables of a module and of its functions are given
    and that the functions return, each with the full names of those."""
    given, owners = {}, {}                   # an owner: the class or function around it

    def add(name: str, value: ast.AST) -> None:
        given.setdefault(id(value), []).append(name)

    for target, value in assignments(source.tree):
        add(f"{source.module}.{target.id}", value)
    todo = [source.tree]
    while todo:
        node = todo.pop()
        todo.extend(ast.iter_child_nodes(node))
        if isinstance(node, ast.ClassDef):
            owners.update((id(child), f"{source.module}.{node.name}") for child in node.body)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for target, value in assignments(node):
                add(f"<{id(node)}>.{target.id}", value)
            for inner in own_nodes(node.body):
                if isinstance(inner, ast.Return) and inner.value:
                    add(f"{owners.get(id(node), source.module)}.{node.name}", inner.value)
                elif isinstance(inner, FUNCTIONS):
                    owners[id(inner)] = f"<{id(node)}>"
    return given


def _changes(name: str, value: ast.AST) -> bool:
    """Whether a value is only the variable itself with a change: `url = url.strip()`."""
    todo, found = [value], False
    while todo:
        node = todo.pop()
        if isinstance(node, ast.IfExp):
            todo += [node.body, node.orelse]
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            todo.append(node.func.value)
        elif isinstance(node, ast.BinOp):
            todo.append(node.left)
        elif isinstance(node, ast.Subscript):
            todo.append(node.value)
        elif isinstance(node, ast.Name) and node.id == name:
            found = True
        else:
            return False
    return found


def _imported(node: ast.Import | ast.ImportFrom, package: str) -> dict[str, str]:
    """The names an import statement makes, each with where it comes from."""
    if isinstance(node, ast.Import):
        return {a.asname or a.name.split(".")[0]: a.name if a.asname else a.name.split(".")[0]
                for a in node.names}
    module = absolute(node, package)
    if is_star(node):
        return {name: f"{module}.{name}" for name in STARS.get(module, ())}
    return {a.asname or a.name: f"{module}.{a.name}" for a in node.names} if module else {}
