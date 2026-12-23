"""What in an app's code would break on Azure Functions, one node at a time."""
import ast
import re
from dataclasses import dataclass

from optimizer.code_reader import (Code, Scopes, Source, assignments, is_joined,
                                   plain_text)

# What the code does and why it matters, for a reader who may not program.
THREAD = "starts a background thread, which stops when the request ends"
TIMER = "starts a timer in the background, which stops when the request ends"
PROCESS = "works with more than one process, and these stop when the request ends"
PROGRAM = "starts another program beside the app, which stops when the request ends"
SCHEDULER = "uses {} to run work in the background, which stops when no requests come in"
WEBSOCKET = "keeps a connection open with WebSockets, which Azure Functions cannot do"
HOOK = "runs code when the app starts or stops, which is not reliable on Azure Functions"
SQLITE = "keeps data in SQLite, a file on the machine's disk, which Azure Functions does not keep"
SQLITE_CODE = ("has code for SQLite, which keeps data in a file on the machine's disk, and Azure "
               "Functions does not keep that")
WRITES = "writes files to the machine's disk, which Azure Functions does not keep"
LOCAL_DATABASE = ("connects to a database or another program on the same machine (localhost), "
                  "which does not exist on Azure Functions")
MEMORY = ("keeps data in the variable {}, which is lost when the app stops and which every copy "
          "of the app has for itself")
AFTERWARDS = "goes on working after the answer was sent, which Azure Functions may stop halfway"
LOADED = "loads code in a way that this check cannot follow, so that code could not be checked"
SETTINGS_LIBRARY = "reads settings with {}, so their names are missing from the list of settings"

USES = {
    "threading.Thread": THREAD, "_thread.start_new_thread": THREAD, "threading.Timer": TIMER,
    "concurrent.futures.ProcessPoolExecutor": PROCESS,
    "concurrent.futures.process.ProcessPoolExecutor": PROCESS,
    "subprocess.Popen": PROGRAM, "asyncio.create_subprocess_exec": PROGRAM,
    "asyncio.create_subprocess_shell": PROGRAM,
    "starlette.routing.WebSocketRoute": WEBSOCKET, "fastapi.routing.APIWebSocketRoute": WEBSOCKET,
    "socketio.AsyncServer": WEBSOCKET, "socketio.Server": WEBSOCKET,
    # It gives the app a start hook of its own.
    "tortoise.contrib.fastapi.register_tortoise": HOOK,
    "tortoise.contrib.fastapi.RegisterTortoise": HOOK,
    "os.mkdir": WRITES, "os.makedirs": WRITES, "shutil.move": WRITES,
    "shutil.copy": WRITES, "shutil.copy2": WRITES, "shutil.copyfile": WRITES,
    "shutil.copytree": WRITES, "logging.FileHandler": WRITES,
    "logging.handlers.RotatingFileHandler": WRITES,
    "logging.handlers.TimedRotatingFileHandler": WRITES,
    "logging.handlers.WatchedFileHandler": WRITES,
}
MAY_USE = {
    "fastapi.BackgroundTasks": AFTERWARDS, "fastapi.background.BackgroundTasks": AFTERWARDS,
    "starlette.background.BackgroundTasks": AFTERWARDS,
    "starlette.background.BackgroundTask": AFTERWARDS,
    "asyncio.create_task": AFTERWARDS, "asyncio.ensure_future": AFTERWARDS,
    "asyncio.get_event_loop.().create_task": AFTERWARDS,
    "asyncio.get_running_loop.().create_task": AFTERWARDS,
    "__import__": LOADED,
}
SCHEDULERS = {"apscheduler", "schedule", "celery", "rq", "dramatiq", "huey", "rocketry", "arq",
              "taskiq", "aiocron"}
REPEATED = ("fastapi_utils.tasks", "fastapi_restful.tasks")
SETTINGS_LIBRARIES = {"decouple", "environs", "dynaconf"}
# By the last part of the name, because the app or router itself has any name.
METHODS = {"on_event": HOOK, "add_event_handler": HOOK, "lifespan_context": HOOK,
           "add_api_websocket_route": WEBSOCKET, "add_websocket_route": WEBSOCKET,
           "websocket_route": WEBSOCKET, "mkdir": WRITES}
HOOK_OPTIONS = {"lifespan", "on_startup", "on_shutdown"}

HERE = r"(localhost|127\.0\.0\.1|\[::1\])(?![\w.-])"
DATABASE_URL = re.compile(
    r"\s*(postgres|postgresql|mysql|mariadb|mssql|oracle|mongodb|rediss?|amqps?|cockroachdb"
    r"|clickhouse|memcached|neo4j|bolt|cassandra|couchdb|influxdb|nats|kafka)(\+\w+)*://"
    rf"(([^/]*[@,])?{HERE}|/[\w{{])")                    # `:///` is this machine as well
DATABASE_TEXT = re.compile(rf"\b(host|server)\s*=\s*'?{HERE}", re.IGNORECASE)
OPENS = {"open", "io.open", "aiofiles.open", "codecs.open", "gzip.open", "bz2.open", "lzma.open"}
WRITE_MODE = re.compile(r"(?=.*[wax+])[rwaxbtU+]{1,4}([:|]\w*)?")

CONTAINERS = {"dict", "list", "set", "collections.defaultdict", "collections.OrderedDict",
              "collections.deque", "collections.Counter", "cachetools.TTLCache",
              "cachetools.LRUCache", "weakref.WeakValueDictionary"}
CONTAINER_NODES = (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)
CHANGES = {"append", "appendleft", "extend", "extendleft", "insert", "remove", "pop", "popleft",
           "popitem", "clear", "update", "setdefault", "add", "discard", "sort", "reverse",
           "difference_update", "intersection_update", "symmetric_difference_update",
           "move_to_end", "rotate", "subtract"}
# Functions that change the list they are given first.
LIST_CHANGES = {"heapq.heappush", "heapq.heappop", "heapq.heapify", "bisect.insort",
                "random.shuffle"}

Place = tuple[str, int | None, str]          # path, line, what
Places = tuple[list[Place], list[Place]]     # blockers and warnings


@dataclass
class _View:
    """What the names mean where one node stands."""
    code: Code
    source: Source
    scopes: Scopes

    def name(self, node: ast.AST) -> str:
        return self.code.origin(node, self.scopes)

    def library(self, node: ast.AST) -> str:
        """Like `name`, but "" for the app's own code, even under a library's name."""
        name = self.name(node)
        return "" if self.code.is_local(name) else name

    def text(self, node: ast.AST | None) -> str | None:
        return self.code.text(node, self.scopes)


def check_code(code: Code, defaults: set[int]) -> Places:
    """`defaults`: the nodes inside the default of a setting. An address there can be
    changed without changing the code, so it is a warning and not a blocker."""
    blockers, warnings, changes = [], [], {}
    kept = _kept_in_memory(code)
    for source in code.sources:
        no_text = set()                      # descriptions, and parts of a longer text
        for node, scopes in code.visit(source):
            view = _View(code, source, scopes)
            if isinstance(node, ast.Expr):
                no_text.add(id(node.value))
            elif isinstance(node, ast.JoinedStr):
                no_text.update(id(part) for part in node.values)
            elif is_joined(node):
                no_text.update((id(node.left), id(node.right)))
            text = None if id(node) in no_text else plain_text(node)
            found = [_use(node, view), _method(node), _writes(node, view), _library(node, view)]
            if text and text.startswith("sqlite"):
                # An address of a database, or only a question such as `kind == "sqlite"`.
                found.append(SQLITE if ":" in text.split("/")[0] else SQLITE_CODE)
            if id(node) not in defaults:
                found.append(_local_database(node, text, view))
            line = getattr(node, "lineno", None)
            blockers += [(source.path, line, what) for what in found if what]
            what = _doubtful(node, view)
            if what:
                warnings.append((source.path, line, what))
            changed = _changed(node, view, kept)
            if changed:
                changes.setdefault(changed, []).append((source.path, line))
    for name, places in changes.items():     # once for each variable
        name = name.rpartition(".")[2]
        found = warnings if "cache" in name.lower() else blockers
        found.append((*min(places), MEMORY.format(name)))
    return blockers, warnings


def _is_use(node: ast.AST) -> bool:
    return isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load)


def _use(node: ast.AST, view: _View) -> str | None:
    if not _is_use(node):
        return None
    name = view.library(node)
    if name.startswith("multiprocessing."):
        return PROCESS
    return USES.get(name)


def _method(node: ast.AST) -> str | None:
    """What is known by the name of a method or option, whatever object it belongs to."""
    if isinstance(node, ast.Attribute):
        return METHODS.get(node.attr)
    if isinstance(node, ast.keyword) and node.arg in HOOK_OPTIONS:
        return None if isinstance(node.value, ast.Constant) else HOOK
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "websocket"):
        return WEBSOCKET
    return None


def _library(node: ast.AST, view: _View) -> str | None:
    for name in _libraries(node, view):
        top = name.split(".")[0]
        if top in SCHEDULERS or name.startswith(REPEATED):
            return SCHEDULER.format(top)
        if top in ("sqlite3", "aiosqlite"):
            return SQLITE
    return None


def _libraries(node: ast.AST, view: _View) -> list[str]:
    """What an import statement brings from outside the app."""
    if isinstance(node, ast.Import):
        names = [a.name for a in node.names]
    elif isinstance(node, ast.ImportFrom) and not node.level:
        names = [f"{node.module}.{a.name}" for a in node.names]
    else:
        return []
    return [name for name in names if not view.code.is_local(name)]


def _writes(node: ast.AST, view: _View) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    method = node.func.attr if isinstance(node.func, ast.Attribute) else ""
    if method in ("write_text", "write_bytes"):
        return WRITES
    given = [k.value for k in node.keywords if k.arg == "mode"]
    if view.library(node.func) in OPENS:
        # A mode that is worked out while running may well be one for writing.
        modes = [view.text(mode) or "w" for mode in given or node.args[1:2]]
    elif method == "open":                   # Path.open(mode), but also zip.open(name, mode)
        modes = [view.text(mode) or "" for mode in given or node.args[:2]]
    else:
        return None
    return WRITES if any(WRITE_MODE.fullmatch(mode) for mode in modes) else None


def _local_database(node: ast.AST, text: str | None, view: _View) -> str | None:
    if text and (DATABASE_URL.match(text) or DATABASE_TEXT.search(text)):
        return LOCAL_DATABASE
    hosts = []
    # The address on which uvicorn listens is not one that the app connects to.
    if isinstance(node, ast.Call) and not view.name(node.func).startswith("uvicorn."):
        hosts = [k.value for k in node.keywords if k.arg in ("host", "hostname")]
    elif isinstance(node, ast.Dict):
        hosts = [value for key, value in zip(node.keys, node.values)
                 if plain_text(key) in ("host", "hostname")]
    here = any(re.fullmatch(HERE + r"(:\d+)?", view.text(host) or "") for host in hosts)
    return LOCAL_DATABASE if here else None


def _doubtful(node: ast.AST, view: _View) -> str | None:
    for name in _libraries(node, view):
        top = name.split(".")[0]
        if top in SETTINGS_LIBRARIES or name.startswith("starlette.config"):
            return SETTINGS_LIBRARY.format(top)
    if not _is_use(node):
        return None
    name = view.library(node)
    if name.startswith("importlib.") and name.split(".")[1] not in (
            "metadata", "resources", "abc"):
        return LOADED
    return MAY_USE.get(name)


# Data that the app keeps in memory between two requests

def _kept_in_memory(code: Code) -> set[str]:
    """The dicts, lists and sets of all modules, each with its full name."""
    kept = set()
    for source in code.sources:
        view = _View(code, source, (source.names,))
        kept |= {f"{source.module}.{target.id}" for target, value in assignments(source.tree)
                 if _is_container(value, view)}
    return kept


def _is_container(value: ast.AST, view: _View) -> bool:
    if isinstance(value, ast.BinOp):         # [0] * 10
        return isinstance(value.left, CONTAINER_NODES) or isinstance(value.right, CONTAINER_NODES)
    return isinstance(value, CONTAINER_NODES) or (
        isinstance(value, ast.Call) and view.library(value.func) in CONTAINERS)


def _changed(node: ast.AST, view: _View, kept: set[str]) -> str | None:
    """The variable of a module that this node changes while a function runs."""
    if len(view.scopes) == 1:
        return None
    if isinstance(node, ast.Call):
        if node.args and view.library(node.func) in LIST_CHANGES:
            node = node.args[0]
        elif isinstance(node.func, ast.Attribute) and node.func.attr in CHANGES:
            node = node.func.value
        else:
            return None
    elif not isinstance(node, (ast.Name, ast.Attribute, ast.Subscript)) or isinstance(
            node.ctx, ast.Load):
        return None
    elif isinstance(node, ast.Name):         # the function's own, unless declared `global`
        own = any(node.id in names for names in view.scopes[:-1])
        return None if own else f"{view.source.module}.{node.id}"
    elif isinstance(node, ast.Attribute) and view.code.is_module(view.name(node.value)):
        return view.name(node)               # store.sessions = {}
    while True:                              # users[1]["name"] = ... changes `users`
        name = view.name(node)
        if name in kept:
            return name
        if isinstance(node, (ast.Subscript, ast.Attribute)):
            node = node.value
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"):
            node = node.func.value
        else:
            return None
