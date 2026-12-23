"""Takes the passwords out of an app's code before a model reads it.

A password has no shape of its own, so the name decides: a text that the code keeps under
a name such as `db_password` is hidden, and the same text wherever else it stands. One
that is only in a comment, or that a function gets without a name, cannot be found.
The code is read as a syntax tree and never run.
"""
import ast
import re
import warnings
from collections.abc import Callable, Iterable, Iterator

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

Pair = tuple[ast.AST | str | None, ast.AST | None]           # a name and what it stands for


class Unreadable(Exception):
    """The code cannot be searched for passwords, so it must not be sent."""


def hide_secrets(files: dict[str, str]) -> tuple[dict[str, str], Callable[[str], str]]:
    """The same files without their passwords, and what hides those in any other text."""
    values, names, shown = set(), set(), {}
    for path, text in files.items():
        tree = _parse(text)
        names |= _names(tree)
        shown[path], found = _hide_in_place(text, tree)
        values |= found

    def hide(text: str) -> str:
        return _hide_values(text, values, names)

    return {path: hide(text) for path, text in shown.items()}, hide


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


def _hide_in_place(text: str, tree: ast.Module) -> tuple[str, set[str]]:
    lines = [0, *(end.end() for end in NEW_LINE.finditer(text))]

    def place(line: int, column: int) -> int:
        """Python counts the columns in bytes."""
        start = lines[line - 1]
        return start + len(text[start:start + column].encode()[:column].decode(errors="ignore"))

    places, values = {}, set()
    for node, secret in _secrets(tree):
        start = place(node.lineno, node.col_offset)
        end = place(node.end_lineno, node.end_col_offset)
        places[start] = max(end, places.get(start, 0))
        # Also as it is written, here and between other quotes.
        values |= {secret, QUOTES.sub("", text[start:end]), secret.replace("\\", "\\\\")}
    parts, last = [], 0
    for start, end in sorted(places.items()):
        if start >= last:                    # otherwise it is inside the one before
            parts += [text[last:start], f'"{HIDDEN}"', _new_lines(text[start:end])]
            last = end
    return "".join([*parts, text[last:]]), {v for v in values if len(v.strip()) >= SHORTEST}


def _new_lines(text: str) -> str:
    """So that every line of the code keeps its number."""
    return "".join(NEW_LINE.findall(text))


def _hide_values(text: str, values: Iterable[str], names: set[str]) -> str:
    for value in sorted(values, key=len, reverse=True):      # one can be a part of another
        if re.fullmatch(r"\w+", value):
            text = re.sub(r"\w+", lambda word: word[0] if word[0] in names
                          else word[0].replace(value, HIDDEN), text)
        else:
            text = text.replace(value, HIDDEN + _new_lines(value))
    return text


# --- what is a password ---

def _secrets(tree: ast.Module) -> Iterator[tuple[ast.AST, str]]:
    """The texts under a telling name: what to hide, and its value."""
    todo: list[tuple[ast.AST, ast.AST | None]] = [(tree, None)]
    while todo:
        # Inside an f-string Python 3.11 gives wrong places, so all of it goes.
        node, outer = todo.pop()
        for name, value in _pairs(node):
            if value and TELLING.search(_name(name)):
                for text in _texts(value):
                    yield from ((outer or text, part) for part in _values(text))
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


def _pairs(node: ast.AST) -> list[Pair]:
    """The names in a node, each with what is assigned to it, passed as it, stored under it
    or compared with it."""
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
    if isinstance(node, ast.BoolOp):         # os.getenv("X_PASSWORD") or "..."
        asked = [value.args[0] for value in node.values if isinstance(value, ast.Call)
                 and value.args]
        return [(name, value) for name in [*node.values, *asked] for value in node.values
                if name is not value]
    if isinstance(node, ast.Compare):
        return _each_with_each([node.left, *node.comparators])
    return _passed(node) if isinstance(node, ast.Call) else []


def _assigned(target: ast.AST, value: ast.AST) -> list[Pair]:
    if (isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List))
            and len(target.elts) == len(value.elts)):
        return [pair for one, given in zip(target.elts, value.elts)
                for pair in _assigned(one, given)]
    return [(target, value)]


def _each_with_each(nodes: list[ast.AST]) -> list[Pair]:
    return [(one, other) for one in nodes for other in nodes if one is not other]


def _passed(call: ast.Call) -> list[Pair]:
    """What follows a name in a call: `os.getenv("X_PASSWORD", "...")`."""
    if called(call) == "compare_digest":
        return _each_with_each(call.args)
    pairs = [(name, value) for place, name in enumerate(call.args, 1)
             if isinstance(name, ast.Constant) for value in call.args[place:]]
    names = [*(a for a in call.args if isinstance(a, ast.Constant)),
             *(k.value for k in call.keywords if k.arg in NAMES_IT)]
    return pairs + [(name, k.value) for name in names for k in call.keywords
                    if k.arg in ("default", "value")]


def _texts(value: ast.AST) -> Iterator[ast.AST]:
    """The texts that a value is made of. In a call an address is left out: it says where
    a token comes from."""
    todo = [(value, False)]
    while todo:
        node, in_call = todo.pop()
        if isinstance(node, ast.JoinedStr):
            yield node
        elif isinstance(node, ast.Constant):
            text = node.value if isinstance(node.value, (str, bytes)) else ""
            address = "://" if isinstance(text, str) else b"://"
            if text.strip() and not (in_call and address in text):
                yield node
        elif isinstance(node, ast.Call):
            inner = [node.func.value] if isinstance(node.func, ast.Attribute) else []
            looks_up = called(node) in LOOKUPS or _name(*inner or [""]) == "env"
            inner += node.args[1:] if looks_up else node.args
            inner += [k.value for k in node.keywords if k.arg not in NAMES_IT]
            todo.extend((one, True) for one in inner)
        else:
            todo.extend((one, in_call) for one in _parts(node))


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
