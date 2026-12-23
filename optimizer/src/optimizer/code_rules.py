"""What in an app's code would break on Azure Functions, one node at a time."""
import ast
import builtins
import re
from collections.abc import Callable
from dataclasses import dataclass, replace

from optimizer.code_reader import (FUNCTIONS, Class, Code, Places, Scopes, Source, assignments,
                                   called, is_joined, own_nodes, plain_text)

# What the code does and why it matters, for a reader who may not program.
THREAD = "starts a background thread, which may be stopped at any time after the request"
TIMER = "starts a timer in the background, which may be stopped at any time after the request"
PROCESS = "works with more than one process, which may be stopped at any time after the request"
PROGRAM = ("starts another program beside the app, which may be stopped at any time after the "
           "request")
POOL = ("keeps threads or processes ready for work in the background, which may be stopped at any "
        "time after the request")
USES_POOL = ("hands work to other threads or processes, which only goes well when the answer waits "
             "for that work")
OTHER_PROGRAM = "runs another program, which must also be there on Azure Functions"
SCHEDULER = "uses {} to run work in the background, which stops when no requests come in"
WEBSOCKET = "keeps a connection open with WebSockets, which Azure Functions cannot do"
HOOK = "runs code when the app starts or stops, which is not reliable on Azure Functions"
SQLITE = "keeps data in SQLite, a file on the machine's disk, which Azure Functions does not keep"
SQLITE_CODE = ("has code for SQLite, which keeps data in a file on the machine's disk, and Azure "
               "Functions does not keep that")
FILE_DATABASE = ("keeps data with {}, in a file on the machine's disk, which Azure Functions does "
                 "not keep")
WRITES = "writes files to the machine's disk, which Azure Functions does not keep"
LOCAL_DATABASE = ("connects to a database or another program on the same machine (localhost), "
                  "which does not exist on Azure Functions")
LOCAL_FALLBACK = ("may connect to a database or another program on the same machine (localhost) "
                  "when no other address is given, which does not exist on Azure Functions")
LOCAL_SERVICE = ("uses an address on its own machine (localhost), where Azure Functions has no "
                 "other program")
MEMORY = ("keeps data in the variable {}, which is lost when the app stops and which every copy "
          "of the app has for itself")
AFTERWARDS = "goes on working after the answer was sent, which Azure Functions may stop halfway"
LOADED = "loads code in a way that this check cannot follow, so that code could not be checked"
SETTINGS_LIBRARY = "reads settings with {}, so their names are missing from the list of settings"

FASTAPI = {"fastapi.FastAPI", "fastapi.applications.FastAPI"}
USES = {
    "threading.Thread": THREAD, "_thread.start_new_thread": THREAD, "threading.Timer": TIMER,
    "subprocess.Popen": PROGRAM, "asyncio.create_subprocess_exec": PROGRAM,
    "asyncio.create_subprocess_shell": PROGRAM,
    "starlette.routing.WebSocketRoute": WEBSOCKET, "fastapi.routing.APIWebSocketRoute": WEBSOCKET,
    "socketio.AsyncServer": WEBSOCKET, "socketio.Server": WEBSOCKET,
    # It gives the app a start hook of its own.
    "tortoise.contrib.fastapi.register_tortoise": HOOK,
    "tortoise.contrib.fastapi.RegisterTortoise": HOOK,
    "tinydb.TinyDB": FILE_DATABASE.format("TinyDB"),
    "shelve.open": FILE_DATABASE.format("shelve"),
    "chromadb.PersistentClient": FILE_DATABASE.format("Chroma"),
    "os.mkdir": WRITES, "os.makedirs": WRITES, "shutil.move": WRITES,
    "shutil.copy": WRITES, "shutil.copy2": WRITES, "shutil.copyfile": WRITES,
    "shutil.copytree": WRITES, "logging.FileHandler": WRITES,
    "logging.handlers.RotatingFileHandler": WRITES,
    "logging.handlers.TimedRotatingFileHandler": WRITES,
    "logging.handlers.WatchedFileHandler": WRITES,
}
POOLS = {"concurrent.futures.ThreadPoolExecutor", "concurrent.futures.ProcessPoolExecutor",
         "concurrent.futures.thread.ThreadPoolExecutor",
         "concurrent.futures.process.ProcessPoolExecutor"}
KEEPS_RESULT = {"functools.lru_cache", "functools.cache"}
MAY_USE = {
    "fastapi.BackgroundTasks": AFTERWARDS, "fastapi.background.BackgroundTasks": AFTERWARDS,
    "starlette.background.BackgroundTasks": AFTERWARDS,
    "starlette.background.BackgroundTask": AFTERWARDS,
    "asyncio.create_task": AFTERWARDS, "asyncio.ensure_future": AFTERWARDS,
    "asyncio.get_event_loop.().create_task": AFTERWARDS,
    "asyncio.get_running_loop.().create_task": AFTERWARDS,
    "__import__": LOADED,
    "subprocess.run": OTHER_PROGRAM, "subprocess.call": OTHER_PROGRAM,
    "subprocess.check_call": OTHER_PROGRAM, "subprocess.check_output": OTHER_PROGRAM,
    "subprocess.getoutput": OTHER_PROGRAM, "os.system": OTHER_PROGRAM, "os.popen": OTHER_PROGRAM,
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
# DuckDB keeps nothing on this machine's disk with these: in memory, or in a service.
NO_DUCKDB_FILE = (":memory:", ":default:", "md:", "motherduck:")

HERE = r"(localhost|127\.0\.0\.1|\[::1\])(?![\w.-])"
DATABASE_URL = re.compile(
    r"\s*(postgres|postgresql|mysql|mariadb|mssql|oracle|mongodb|rediss?|amqps?|cockroachdb"
    r"|clickhouse|memcached|neo4j|bolt|cassandra|couchdb|influxdb|nats|kafka)(\+\w+)*://"
    rf"(([^/]*[@,])?{HERE}|/[\w{{])")                    # `:///` is this machine as well
LOCAL_ADDRESS = re.compile(rf"[a-z][\w+.-]*://([^/]*[@,])?{HERE}")
# These get a text with localhost for another reason than to connect to it.
NOT_CONNECTED = ("uvicorn.", "hypercorn.", "fastapi.", "starlette.", "pydantic.", "typer.",
                 "click.", "ipaddress.", "decouple.", "environs.", "dynaconf.")
NO_CONNECTION = {"append", "add", "insert", "extend", "remove", "discard", "index", "count",
                 "startswith", "endswith", "replace", "removeprefix", "removesuffix", "split",
                 "join", "find", "get", "setdefault", "pop", "debug", "info", "warning", "error"}
DATABASE_TEXT = re.compile(rf"\b(host|server)\s*=\s*'?{HERE}", re.IGNORECASE)
OPENS = {"open", "io.open", "aiofiles.open", "codecs.open", "gzip.open", "bz2.open", "lzma.open"}
WRITE_MODE = re.compile(r"(?=.*[wax+])[rwaxbtU+]{1,4}([:|]\w*)?")
# They write a file when they get a path, and not when they get something in memory.
SAVES = {"to_csv", "to_excel", "to_json", "to_parquet", "save", "savefig", "imwrite",
         "ExcelWriter"}
# For `save`, which also keeps other things than files under a name.
FILE_NAME = re.compile(r"[/\\]|\.(\d*[A-Za-z]\w*|\{\})$")
PATH_OPTIONS = {"path", "path_or_buf", "excel_writer", "fname", "fp", "filename"}
PATHS = {"pathlib.Path", "pathlib.PurePath", "os.path.join"}

CONTAINERS = {"dict", "list", "set", "collections.defaultdict", "collections.OrderedDict",
              "collections.deque", "collections.Counter", "cachetools.TTLCache",
              "cachetools.LRUCache", "weakref.WeakValueDictionary",
              "asyncio.Queue", "asyncio.LifoQueue", "asyncio.PriorityQueue", "queue.Queue",
              "queue.LifoQueue", "queue.PriorityQueue", "queue.SimpleQueue"}
CONTAINER_NODES = (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)
CHANGES = {"append", "appendleft", "extend", "extendleft", "insert", "remove", "pop", "popleft",
           "popitem", "clear", "update", "setdefault", "add", "discard", "sort", "reverse",
           "difference_update", "intersection_update", "symmetric_difference_update",
           "move_to_end", "rotate", "subtract", "put", "put_nowait"}
# Functions that change the list they are given first.
LIST_CHANGES = {"heapq.heappush", "heapq.heappop", "heapq.heapify", "bisect.insort",
                "random.shuffle"}


@dataclass
class _View:
    """What the names mean where one node stands."""
    code: Code
    source: Source
    scopes: Scopes
    app: str                                 # the full name of the FastAPI app
    sure: bool = False                       # whether `text` leaves out what is a fallback

    def name(self, node: ast.AST) -> str:
        return self.code.origin(node, self.scopes)

    def library(self, node: ast.AST) -> str:
        """Like `name`, but "" for the app's own code, even under a library's name."""
        name = self.name(node)
        return "" if name.startswith("<") or self.code.is_local(name) else name

    def text(self, node: ast.AST | None) -> str | None:
        return self.code.text(node, self.scopes, self.sure)


def check_code(code: Code, defaults: set[int], app: str) -> Places:
    """`defaults`: the nodes inside the default of a setting. An address there can be
    changed without changing the code, so it is a warning and not a blocker."""
    blockers, warnings, changes = [], [], {}
    kept, for_logging = _kept_in_memory(code, app), _for_logging(code)
    pools = _kept_pools(code, app)
    for source in code.sources:
        has_fastapi = {*FASTAPI, "fastapi"} & set(source.names.values())
        no_text = set()                      # descriptions, and parts of a longer text
        at_start = set()                     # what runs once, while the app is made
        no_warning = set()                   # what is a blocker already
        for node, scopes in code.visit(source):
            view = _View(code, source, scopes, app)
            if isinstance(node, ast.Expr):
                no_text.add(id(node.value))
            elif isinstance(node, ast.JoinedStr):
                no_text.update(id(part) for part in node.values)
            elif is_joined(node):
                no_text.update((id(node.left), id(node.right)))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                own = list(own_nodes(node.body, stop=FUNCTIONS))
                if has_fastapi and _makes_app(own, view):
                    at_start.update(map(id, own))
                at_start.update(_set_up(node.args, own))
            is_text = id(node) not in no_text and (
                isinstance(node, (ast.Constant, ast.JoinedStr)) or is_joined(node))
            text = view.text(node) if is_text else None
            found = [_use(node, view), _method(node), _writes(node, view, for_logging),
                     _library(node, view), _duckdb_file(node, view)]
            if id(node) in pools:
                found.append(POOL)
                no_warning.add(id(node.func))
            if text and text.startswith("sqlite"):
                # An address of a database, or only a question such as `kind == "sqlite"`.
                found.append(SQLITE if ":" in text.split("/")[0] else SQLITE_CODE)
            doubtful = [] if id(node) in no_warning else [_doubtful(node, view)]
            if id(node) not in defaults:
                if id(node) not in code.fallbacks and _local_database(
                        node, is_text, replace(view, sure=True), defaults):
                    found.append(LOCAL_DATABASE)
                elif _local_database(node, is_text, view, defaults):
                    doubtful.append(LOCAL_FALLBACK)
                doubtful.append(_local_service(node, view, defaults))
            line = getattr(node, "lineno", None)
            blockers += [(source.path, line, what) for what in found if what]
            warnings += [(source.path, line, what) for what in doubtful if what]
            changed = None if id(node) in at_start else _changed(node, view, kept)
            if changed:
                changes.setdefault(changed, []).append((source.path, line))
    for name, places in changes.items():     # once for each variable
        name = name.rpartition(".")[2]
        found = warnings if "cache" in name.lower() else blockers
        found.append((*min(places), MEMORY.format(name)))
    return blockers, warnings


def _start_hooks(code: Code) -> set[str]:
    """The full names of the functions that the app is given to run when it starts or stops."""
    return {code.origin(part, scopes) for source in code.sources
            if any(_hooks_in(node) for node in ast.walk(source.tree))    # `visit` takes longer
            for node, scopes in code.visit(source) for given in _hooks_in(node)
            for part in ast.walk(given) if isinstance(part, (ast.Name, ast.Attribute))} - {""}


def _hooks_in(node: ast.AST) -> list[ast.AST]:
    if isinstance(node, ast.keyword) and node.arg in HOOK_OPTIONS:
        return [node.value]
    if isinstance(node, ast.Call) and called(node) == "add_event_handler":
        return [*node.args[1:], *(k.value for k in node.keywords)]
    return []


def _makes_app(nodes: list[ast.AST], view: _View) -> bool:
    return any(isinstance(n, ast.Call) and view.name(n.func) in FASTAPI for n in nodes)


def _kept_pools(code: Code, app: str) -> set[int]:
    """The ids of the calls that make a pool which lives as long as the app: in a module,
    while the app starts, for `app.state` or in a function whose result is kept; also in
    the app's own functions that these call."""
    if not any(_imports_pools(node) for source in code.sources for node in ast.walk(source.tree)):
        return set()                         # `visit` takes longer
    hooks, methods = _start_hooks(code), _methods(code)
    pools, kept, names, bodies = set(), set(), {}, {}
    todo: list[ast.AST] = []                 # what runs while the app starts
    for source in code.sources:
        for node, scopes in code.visit(source):
            view = _View(code, source, scopes, app)
            if isinstance(node, ast.Call):
                names[id(node)] = view.name(node.func)
                if view.library(node.func) in POOLS:
                    pools.add(id(node))
                if len(scopes) == 1:
                    todo.append(node)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                own, name = list(own_nodes(node.body, stop=FUNCTIONS)), ast.Name(node.name)
                bodies[methods.get(id(node)) or view.name(name)] = _without_closed(own)
                if (view.name(name) in hooks or _makes_app(own, view)
                        or any(called(one) == "on_event" for one in node.decorator_list)):
                    todo += own
                if any(view.library(getattr(one, "func", one)) in KEEPS_RESULT
                       for one in node.decorator_list):
                    kept.update(id(value) for value, _ in code.made(name, scopes))
            elif any(_in_app_state(target, view) for target in _targets(node)):
                todo += own_nodes([node.value], stop=FUNCTIONS)
    while todo:
        node = todo.pop()
        kept.add(id(node))
        name = names.get(id(node), "")
        for one in (name, *(base.name for base in code.family(name))):
            todo += bodies.pop(one, ())
    return pools & kept


def _imports_pools(node: ast.AST) -> bool:
    name = node.module if isinstance(node, ast.ImportFrom) else getattr(node, "name", None)
    return isinstance(node, (ast.ImportFrom, ast.alias)) and (name or "").startswith("concurrent")


def _methods(code: Code) -> dict[int, str]:
    """By the id of each: the name under which it is called. `Jobs()` calls `__init__`."""
    return {id(part): one.name + ("" if part.name == "__init__" else f".().{part.name}")
            for one in code.classes.values() for part in one.node.body
            if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _without_closed(own: list[ast.AST]) -> list[ast.AST]:
    """The nodes of a function, but not what a `with` closes before the function ends. One
    with a `yield` waits in between, for as long as the app runs."""
    if any(isinstance(node, (ast.Yield, ast.YieldFrom)) for node in own):
        return own
    closed = {id(item.context_expr) for node in own if isinstance(node, (ast.With, ast.AsyncWith))
              for item in node.items}
    return [node for node in own if id(node) not in closed]


def _is_use(node: ast.AST) -> bool:
    return isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load)


def _use(node: ast.AST, view: _View) -> str | None:
    if not _is_use(node):
        return None
    name = view.library(node)
    if name.startswith("multiprocessing.") and name != "multiprocessing.cpu_count":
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


def _duckdb_file(node: ast.AST, view: _View) -> str | None:
    if not isinstance(node, ast.Call) or view.library(node.func) != "duckdb.connect":
        return None
    given = node.args[:1] or [k.value for k in node.keywords if k.arg in ("database", None)]
    path = replace(view, sure=True).text(given[0]) if given else ":memory:"
    return None if (path or "").startswith(NO_DUCKDB_FILE) else FILE_DATABASE.format("DuckDB")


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


def _for_logging(code: Code) -> set[int]:
    """The ids of the nodes in what dictConfig gets, also through a name."""
    nodes = [node for source in code.sources for node in ast.walk(source.tree)]
    given = [value for node in nodes if isinstance(node, ast.Call) and called(node) == "dictConfig"
             for value in [*node.args, *(k.value for k in node.keywords)]]
    names = {called(value) for value in given if isinstance(value, (ast.Name, ast.Attribute))}
    given += [node.value for node in nodes for target in _targets(node)
              if called(target) in names]
    return {id(node) for value in given for node in ast.walk(value)}


def _targets(node: ast.AST) -> list[ast.AST]:
    """What an assignment gives a value to; nothing for any other node."""
    if isinstance(node, ast.AnnAssign):
        return [node.target] if node.value else []
    return node.targets if isinstance(node, ast.Assign) else []


def _writes(node: ast.AST, view: _View, for_logging: set[int]) -> str | None:
    if isinstance(node, ast.Dict):           # a log file, in a configuration for dictConfig
        values = {plain_text(key): value for key, value in zip(node.keys, node.values)}
        kind = view.text(values.get("class")) or ""
        handler = ("()" in values or kind.startswith("logging.") or kind.endswith("Handler")
                   or "class" in values and id(node) in for_logging)
        return WRITES if "filename" in values and handler else None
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
    elif view.library(node.func) == "logging.basicConfig":
        return WRITES if any(k.arg == "filename" and not _is_none(k.value)
                             for k in node.keywords) else None
    elif called(node) in SAVES and (method or view.library(node.func)):
        return WRITES if _gets_path(node, view) else None
    else:
        return None
    return WRITES if any(WRITE_MODE.fullmatch(mode) for mode in modes) else None


def _is_none(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _gets_path(call: ast.Call, view: _View) -> bool:
    def is_path(node: ast.AST) -> bool:
        text = view.text(node)
        if text is None and not isinstance(node, ast.JoinedStr):
            return (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)
                    or isinstance(node, ast.Call) and view.library(node.func) in PATHS)
        text = text or ""                    # s3://... is no disk
        return "://" not in text and bool(called(call) != "save" or FILE_NAME.search(text))

    given = call.args[:1] + [k.value for k in call.keywords if k.arg in PATH_OPTIONS]
    # torch.save(model, "model.pt"), but not image.save(buffer, "PNG")
    given += [a for a in call.args[1:2] if FILE_NAME.search(view.text(a) or "")]
    return any(is_path(node) for node in given)


def _local_database(node: ast.AST, is_text: bool, view: _View, defaults: set[int]) -> bool:
    text = view.text(node) if is_text else None
    if text and (DATABASE_URL.match(text) or DATABASE_TEXT.search(text)):
        return True
    hosts = []
    # The address on which uvicorn listens is not one that the app connects to.
    if isinstance(node, ast.Call) and not view.name(node.func).startswith("uvicorn."):
        hosts = [k.value for k in node.keywords if k.arg in ("host", "hostname")]
        hosts += node.args if _may_connect(node, view) else []
    elif isinstance(node, ast.Dict):
        hosts = [value for key, value in zip(node.keys, node.values)
                 if plain_text(key) in ("host", "hostname")]
    return any(re.fullmatch(HERE + r"(:\d+)?", view.text(host) or "") for host in hosts
               if id(host) not in defaults)


def _local_service(node: ast.AST, view: _View, defaults: set[int]) -> str | None:
    """A web address on this machine that a call gets or a name stands for. In a list it is
    usually one of the pages that may call the app."""
    given = []
    if isinstance(node, (ast.Assign, ast.AnnAssign)):
        given = [node.value]
    elif isinstance(node, ast.Call) and _may_connect(node, view):
        given = [*node.args, *(k.value for k in node.keywords if "origin" not in (k.arg or ""))]
    texts = [view.text(value) or "" for value in given if value and id(value) not in defaults]
    return LOCAL_SERVICE if any(LOCAL_ADDRESS.match(text) and not DATABASE_URL.match(text)
                                for text in texts) else None


def _may_connect(call: ast.Call, view: _View) -> bool:
    name = view.name(call.func)
    # env("DB_HOST", "localhost") reads a setting that has a default.
    setting = len(call.args) > 1 and (view.text(call.args[0]) or "").isupper()
    return not (setting or name.startswith(NOT_CONNECTED) or called(call) in NO_CONNECTION
                or hasattr(builtins, name))


def _doubtful(node: ast.AST, view: _View) -> str | None:
    for name in _libraries(node, view):
        top = name.split(".")[0]
        if top in SETTINGS_LIBRARIES or name.startswith("starlette.config"):
            return SETTINGS_LIBRARY.format(top)
    if not _is_use(node):
        return None
    name = view.library(node)
    if name in POOLS or getattr(node, "attr", "") == "run_in_executor":
        return USES_POOL
    if name.startswith("importlib.") and name.split(".")[1] not in (
            "metadata", "resources", "abc"):
        return LOADED
    return MAY_USE.get(name)


# Data that the app keeps in memory between two requests

def _kept_in_memory(code: Code, app: str) -> set[str]:
    """What outlives a request, each with its full name: the dicts, lists and sets of the
    modules, those and the numbers of the classes, the same in an object that a module
    makes or that is put into `app.state`, and what `app.state` starts with."""
    kept = set()
    for source in code.sources:
        view = _View(code, source, (source.names,), "")
        kept |= {f"{source.module}.{target.id}" for target, value in assignments(source.tree)
                 if _is_container(value, view)}
    for one in code.classes.values():
        kept |= {f"{one.name}.{name}" for name in _class_data(one, code)}
    for name in code.instances:
        kept |= _instance_data(name, code)
    for source in code.sources:
        for node, scopes in code.visit(source):
            view = _View(code, source, scopes, app)
            state = {f"{app}.state.{target.attr}" for target in _targets(node)
                     if isinstance(target, ast.Attribute)
                     and view.name(target.value).endswith(".state")}
            for value, where in code.made(node.value, scopes) if state else ():
                view = _View(code, source, where, app)
                if (_is_container(value, view) or view.name(value) in kept
                        or _holds_container(value, view)):
                    kept |= state
                if isinstance(value, ast.Call):
                    kept |= _instance_data(view.name(value.func), code)
    return kept


def _instance_data(name: str, code: Code) -> set[str]:
    """The full names of what an object of the class `name` keeps for all requests."""
    family = list(code.family(name))
    data = {attribute for one in family
            for attribute in _class_data(one, code) | _object_data(one, code)}
    return {f"{one.name}.().{attribute}" for one in family for attribute in data}


def _holds_container(value: ast.AST, view: _View) -> bool:
    """Whether it makes an object of the app's own class with a dict, list or set in it."""
    name = view.name(value.func) if isinstance(value, ast.Call) else ""
    return any(_class_data(one, view.code, _is_container)
               or _object_data(one, view.code, _is_container) for one in view.code.family(name))


def _is_data(value: ast.AST | None, view: _View) -> bool:
    number = isinstance(value, ast.Constant) and type(value.value) in (int, float)
    return number or _is_container(value, view)


def _class_data(one: Class, code: Code, is_data: Callable = _is_data) -> set[str]:
    view = _View(code, one.source, one.scopes, "")
    return {target.id for target, value in assignments(one.node) if is_data(value, view)}


def _object_data(one: Class, code: Code, is_data: Callable = _is_data) -> set[str]:
    """What `__init__` starts as a container or a number: `self.items = {}`."""
    view, data = _View(code, one.source, one.scopes, ""), set()
    for function in one.node.body:
        if isinstance(function, ast.FunctionDef) and function.name == "__init__":
            this = [a.arg for a in function.args.args[:1]]
            data |= {t.attr for node in own_nodes(function.body) for t in _targets(node)
                     if isinstance(t, ast.Attribute) and getattr(t.value, "id", None) in this
                     and is_data(node.value, view)}
    return data


def _set_up(arguments: ast.arguments, own: list[ast.AST]) -> set[int]:
    """The ids of `app.state.x` where a function sets it that is given the app itself:
    `def setup(app)`. With `Depends` it is given the app for every request."""
    parts = list(ast.walk(arguments))
    if any(called(part) == "Depends" for part in parts):
        return set()
    names = {part.arg for part in parts if isinstance(part, ast.arg)}
    return {id(part) for node in own for target in _targets(node) for part in ast.walk(target)
            if isinstance(part, ast.Attribute) and isinstance(part.value, ast.Attribute)
            and part.value.attr == "state" and getattr(part.value.value, "id", None) in names}


def _in_app_state(node: ast.AST, view: _View) -> str | None:
    """The full name of `app.state.x`, also when it is reached through `request.app`. What
    is in `request.state` lives as long as one request."""
    if not isinstance(node, ast.Attribute):
        return None
    owner = view.name(node.value)
    is_state = owner == f"{view.app}.state" or owner.endswith(".app.state")
    return f"{view.app}.state.{node.attr}" if is_state else None


def _is_container(value: ast.AST | None, view: _View) -> bool:
    if isinstance(value, ast.BinOp):         # [0] * 10
        return isinstance(value.left, CONTAINER_NODES) or isinstance(value.right, CONTAINER_NODES)
    return isinstance(value, CONTAINER_NODES) or (
        isinstance(value, ast.Call) and view.library(value.func) in CONTAINERS)


def _changed(node: ast.AST, view: _View, kept: set[str]) -> str | None:
    """The variable of a module that this node changes while a function runs."""
    if len(view.scopes) == 1:
        return None
    method = False
    if isinstance(node, ast.Call):
        if node.args and view.library(node.func) in LIST_CHANGES:
            node = node.args[0]
        elif isinstance(node.func, ast.Attribute) and node.func.attr in CHANGES:
            node, method = node.func.value, True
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
        state = _in_app_state(node, view)
        if state and (state in kept or not method):      # a client can have an `update` too
            return state
        if isinstance(node, (ast.Subscript, ast.Attribute)):
            node = node.value
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"):
            node = node.func.value
        else:
            return None
