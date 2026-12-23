"""Takes the passwords out of an app's code before a model reads it.

A password has no shape of its own, so the name decides: a text that the code keeps under
a name such as `db_password` is hidden, and the same text wherever else it stands. One
that is only in a comment, or that a function gets without a name, cannot be found.
The code is read as a syntax tree and never run.
"""
import ast
import re
import warnings
from collections.abc import Callable, Iterator

from optimizer.code_reader import called

HIDDEN = "[hidden]"
TELLING = re.compile(r"password|passwd|pwd|secret|token|credential|api[_-]?key|access[_-]?key"
                     r"|private[_-]?key", re.IGNORECASE)
SHORTEST = 8                # characters: a shorter one is also an ordinary word elsewhere
A_NAME = re.compile(r"[\w.-]+")              # "X_PASSWORD" or "--password", but no sentence
# They get the name of a setting first, and that is no password.
LOOKUPS = {"getenv", "get", "pop", "setdefault", "getattr", "config", "env"}
NAMES_IT = {"key", "name", "alias", "validation_alias", "env"}      # options with such a name
QUOTES = re.compile(r"""^[A-Za-z]*('''|\"""|'|")|('''|\"""|'|")$""")
NEW_LINE = re.compile(r"\r\n?|\n")
WORD = re.compile(r"\w+")

Pair = tuple[ast.AST | str | None, ast.AST | None]           # a name and what it stands for
Step = tuple[ast.AST, bool, bool]            # part of a value, in a call?, in the key of a dict?


class Unreadable(Exception):
    """The code cannot be searched for passwords, so it must not be sent."""


def hide_secrets(files: dict[str, str]) -> tuple[dict[str, str], Callable[[str], str]]:
    """The same files without their passwords, and what hides those in any other text."""
    values, keys, names, shown = set(), set(), set(), {}
    for path, text in files.items():
        tree = _parse(text)
        names |= _names(tree)
        shown[path], found, found_keys = _hide_in_place(text, tree)
        values |= found
        keys |= found_keys

    def hide(text: str) -> str:
        return _hide_values(text, values | keys, names)

    # A key such as "database" is an ordinary word in the rest of the code.
    return {path: _hide_values(text, values, names) for path, text in shown.items()}, hide


def _parse(text: str) -> ast.Module:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")          # they are about the customer's code
            return ast.parse(text)
    except Exception as error:       # wrong syntax, or nested too deep
        raise Unreadable from error


def _names(tree: ast.Module) -> set[str]:
    """Every word that the code uses as a name. As a text it gives nothing away."""
    fields = ("id", "attr", "arg", "name", "asname", "module")
    return {word for node in ast.walk(tree) for field in fields
            if isinstance(name := getattr(node, field, None), str) for word in name.split(".")}


def _hide_in_place(text: str, tree: ast.Module) -> tuple[str, set[str], set[str]]:
    """The text without them, the values to hide wherever they stand, and the keys."""
    data = text.encode()                     # Python counts the columns in bytes
    lines = [0, *(end.end() for end in re.finditer(NEW_LINE.pattern.encode(), data))]

    def written(start: int, end: int | None) -> str:
        return data[start:end].decode(errors="ignore")

    places, values, keys = {}, set(), set()
    for node, secret, is_key in _secrets(tree):
        start = lines[node.lineno - 1] + node.col_offset
        end = lines[node.end_lineno - 1] + node.end_col_offset
        places[start] = max(end, places.get(start, 0))
        # Also as it is written, here and between other quotes.
        (keys if is_key else values).update(
            [secret, QUOTES.sub("", written(start, end)), secret.replace("\\", "\\\\")])
    parts, last = [], 0
    for start, end in sorted(places.items()):
        if start >= last:                    # otherwise it is inside the one before
            parts += [written(last, start), f'"{HIDDEN}"', _new_lines(written(start, end))]
            last = end
    return "".join([*parts, written(last, None)]), _long(values), _long(keys)


def _long(values: set[str]) -> set[str]:
    return {value for value in values if len(value.strip()) >= SHORTEST}


def _new_lines(text: str) -> str:
    """So that every line of the code keeps its number."""
    return "".join(NEW_LINE.findall(text))


def _hide_values(text: str, values: set[str], names: set[str]) -> str:
    """In one pass over the text, since the code can have thousands of values."""
    lengths: dict[str, set[int]] = {}        # of the values, by how they start
    for value in values:
        lengths.setdefault(value[:SHORTEST], set()).add(len(value))
    named = {place for word in WORD.finditer(text) if word[0] in names
             for place in range(*word.span())}
    spans: list[tuple[int, int]] = []
    for start in range(len(text) if values else 0):
        for length in sorted(lengths.get(text[start:start + SHORTEST], ()), reverse=True):
            value = text[start:start + length]
            if value in values and not (start in named and WORD.fullmatch(value)):
                end = start + length
                if spans and start < spans[-1][1]:       # they overlap, so all of it goes
                    start, last = spans.pop()
                    end = max(end, last)
                spans.append((start, end))
                break                        # a shorter one is inside this one
    parts, last = [], 0
    for start, end in spans:
        parts += [text[last:start], HIDDEN, _new_lines(text[start:end])]
        last = end
    return "".join([*parts, text[last:]])


# --- what is a password ---

def _secrets(tree: ast.Module) -> Iterator[tuple[ast.AST, str, bool]]:
    """The texts under a telling name: what to hide, its value and whether it is a key."""
    todo: list[tuple[ast.AST, ast.AST | None]] = [(tree, None)]
    seen: set[Step] = set()
    while todo:
        # Inside an f-string Python 3.11 gives wrong places, so all of it goes.
        node, outer = todo.pop()
        for value in _under_a_telling_name(node):
            for text, is_key in _texts(value, seen):
                yield from ((outer or text, part, is_key) for part in _values(text))
        outer = outer or (node if isinstance(node, ast.JoinedStr) else None)
        todo.extend((child, outer) for child in ast.iter_child_nodes(node))


def _values(text: ast.AST) -> list[str]:
    """What a text says; of an f-string its fixed parts."""
    parts = text.values if isinstance(text, ast.JoinedStr) else [text]
    values = [part.value for part in parts if isinstance(part, ast.Constant)]
    return [v.decode(errors="replace") if isinstance(v, bytes) else v for v in values] or [""]


def _name(node: ast.AST | str | None) -> str:
    """The last part of a name: "password" for `self.password` and `config["password"]`."""
    if isinstance(node, str):
        return node
    if isinstance(node, ast.Constant):
        text = node.value if isinstance(node.value, str) else ""
        return text if A_NAME.fullmatch(text) else ""
    if isinstance(node, ast.Subscript):
        return _name(node.slice)
    if isinstance(node, ast.Call):           # password.encode()
        return _name(node.func.value) if isinstance(node.func, ast.Attribute) else ""
    if isinstance(node, (ast.Tuple, ast.List)):
        return " ".join(map(_name, node.elts))
    return getattr(node, "attr", "") or getattr(node, "id", "") or getattr(node, "arg", "")


def _tells(name: ast.AST | str | None) -> bool:
    return bool(TELLING.search(_name(name)))


def _under_a_telling_name(node: ast.AST) -> list[ast.AST]:
    """What a node assigns to such a name, passes as it, stores under it or compares with
    it. Each value is there once, however many names there are."""
    if isinstance(node, ast.BoolOp):         # os.getenv("X_PASSWORD") or "..."
        asked = [value.args[0] for value in node.values if isinstance(value, ast.Call)
                 and value.args]
        return _beside([*node.values, *asked], node.values)
    if isinstance(node, ast.Compare):
        return _beside([node.left, *node.comparators], [node.left, *node.comparators])
    if isinstance(node, ast.Call):
        return _passed(node)
    return [value for name, value in _pairs(node) if value and _tells(name)]


def _beside(names: list[ast.AST], values: list[ast.AST]) -> list[ast.AST]:
    """The values with a telling name beside them. A value can be such a name itself, so a
    second name is needed for the first, and no third one."""
    telling = [name for name in names if _tells(name)][:2]
    return [value for value in values if any(name is not value for name in telling)]


def _passed(call: ast.Call) -> list[ast.AST]:
    """What follows a name in a call: `os.getenv("X_PASSWORD", "...")`. A name that is an
    option also names the first value: `Field("...", alias="DB_PASSWORD")`."""
    if called(call) == "compare_digest":
        return _beside(call.args, call.args)
    after = next((place for place, name in enumerate(call.args, 1)
                  if isinstance(name, ast.Constant) and _tells(name)), None)
    option = any(k.arg in NAMES_IT and _tells(k.value) for k in call.keywords)
    if after is None and not option:
        return []
    first = call.args[:1] if option and called(call) not in LOOKUPS else []
    return [*first, *(call.args[after:] if after else []),
            *(k.value for k in call.keywords if k.arg in ("default", "value"))]


def _pairs(node: ast.AST) -> list[Pair]:
    """The names in a node, each with its value."""
    if isinstance(node, ast.Assign):
        return [pair for target in node.targets for pair in _assigned(target, node.value)]
    if isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
        return [(node.target, node.value)]
    if isinstance(node, ast.keyword):
        return [(node.arg, node.value)]
    if isinstance(node, ast.Dict):
        return list(zip(node.keys, node.values))
    if isinstance(node, ast.arguments):
        given = [*node.posonlyargs, *node.args]
        return [*zip(given[len(given) - len(node.defaults):], node.defaults),
                *zip(node.kwonlyargs, node.kw_defaults)]
    if isinstance(node, ast.Tuple) and len(node.elts) == 2:      # ("password", "...")
        return [tuple(node.elts)] if isinstance(node.elts[0], ast.Constant) else []
    return []


def _assigned(target: ast.AST, value: ast.AST) -> list[Pair]:
    if (isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List))
            and len(target.elts) == len(value.elts)):
        return [pair for one, given in zip(target.elts, value.elts)
                for pair in _assigned(one, given)]
    return [(target, value)]


def _texts(value: ast.AST, seen: set[Step]) -> Iterator[tuple[ast.AST, bool]]:
    """The texts that a value is made of, and whether each is the key of a dict. In a call
    an address is left out: it says where a token comes from. `seen`: what was looked at
    before, as a value can stand under many names."""
    todo: list[Step] = [(value, False, False)]
    while todo:
        step = todo.pop()
        if step in seen:
            continue
        seen.add(step)
        node, in_call, is_key = step
        if isinstance(node, ast.JoinedStr):
            yield node, is_key
        elif isinstance(node, ast.Constant):
            text = node.value if isinstance(node.value, (str, bytes)) else ""
            address = "://" if isinstance(text, str) else b"://"
            if text.strip() and not (in_call and address in text):
                yield node, is_key
        elif isinstance(node, ast.Call):
            inner = [node.func.value] if isinstance(node.func, ast.Attribute) else []
            looks_up = called(node) in LOOKUPS or _name(*inner or [""]) == "env"
            inner += node.args[1:] if looks_up else node.args
            inner += [k.value for k in node.keywords if k.arg not in NAMES_IT]
            todo.extend((one, True, is_key) for one in inner)
        else:
            if isinstance(node, ast.Dict):   # {"sk-live-...": "alice"}
                todo.extend((key, in_call, True) for key in node.keys if key)
            todo.extend((one, in_call, is_key) for one in _parts(node))


def _parts(node: ast.AST) -> list[ast.AST]:
    """The parts of a value that can become the value itself."""
    if isinstance(node, ast.BinOp):
        return [node.left, node.right]
    if isinstance(node, ast.IfExp):
        return [node.body, node.orelse]
    if isinstance(node, ast.Lambda):
        return [node.body]
    if isinstance(node, (ast.BoolOp, ast.Dict)):
        return node.values
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return node.elts
    if isinstance(node, (ast.Await, ast.Starred, ast.NamedExpr, ast.Attribute, ast.Subscript)):
        return [node.value]
    return []
