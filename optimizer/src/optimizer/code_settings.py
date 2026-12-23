"""The names of the settings that an app reads. Never their values."""
import ast
import re
from dataclasses import dataclass, field

from optimizer.code_reader import Class, Code, Scopes, Source
from optimizer.models import Setting

NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*", re.ASCII)
THIS_COMPUTER = re.compile(r"\b(localhost|127\.0\.0\.1)\b")
READS = {"os.getenv", "os.environ.get"}
ALIASES = ("validation_alias", "env", "alias")       # the one that counts comes first
WORKED_OUT = ("reads a setting whose name is worked out while running, so it is missing "
              "from the list of settings")
LOCAL_DEFAULT = ("uses an address on its own machine (localhost) when the setting {} is not "
                 "given, so that setting must be given on Azure Functions")


@dataclass
class Settings:
    required: dict[str, bool] = field(default_factory=dict)
    warnings: list[tuple[str, int, str]] = field(default_factory=list)   # path, line, what
    defaults: set[int] = field(default_factory=set)      # ids of the nodes in a default

    def add(self, name: str, default: ast.AST | None, where: tuple[str, int],
            code: Code, scopes: Scopes) -> None:
        self.required[name] = self.required.get(name, False) or default is None
        if default:
            self.add_default(name, default, where, code, scopes)

    def add_default(self, name: str, default: ast.AST, where: tuple[str, int],
                    code: Code, scopes: Scopes) -> None:
        for node in ast.walk(default):
            self.defaults.add(id(node))
            if THIS_COMPUTER.search(code.text(node, scopes) or ""):
                self.warnings.append((*where, LOCAL_DEFAULT.format(name)))

    def list(self) -> list[Setting]:
        return [Setting(name=n, required=r) for n, r in sorted(self.required.items())]


def read_settings(code: Code) -> Settings:
    found = Settings()
    for source in code.sources:
        conditions = set()
        for node, scopes in code.visit(source):
            conditions.update(map(id, _conditions(node, id(node) in conditions)))
            _environment(found, code, source, node, scopes)
            if id(node) not in conditions:
                _after_or(found, code, source, node, scopes)
    for name in code.classes:
        family = list(code.family(name))
        if any(_is_base_settings(base) for one in family for base in one.bases):
            _fields(found, code, family)
    return found


def _environment(found: Settings, code: Code, source: Source, node: ast.AST,
                 scopes: Scopes) -> None:
    read = _read(code, node, scopes)
    if read:
        key, default = read
        _add(found, code, (source.path, node.lineno), scopes, code.text(key, scopes), default)


def _after_or(found: Settings, code: Code, source: Source, node: ast.AST,
              scopes: Scopes) -> None:
    """`os.getenv("X") or "localhost"`: what follows a setting is its default as well."""
    if not (isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or)):
        return
    for place, value in enumerate(node.values, 1):
        read = _read(code, value, scopes)
        name = code.text(read[0], scopes) if read else None
        if name and NAME.fullmatch(name):
            for default in node.values[place:]:
                found.add_default(name, default, (source.path, value.lineno), code, scopes)
            return


def _conditions(node: ast.AST, inside: bool) -> list[ast.AST]:
    """The parts of a node that are only asked whether they are true. `inside`: whether the
    node is such a part itself."""
    if isinstance(node, (ast.If, ast.While, ast.IfExp, ast.Assert)):
        return [node.test]
    if isinstance(node, ast.comprehension):
        return node.ifs
    if isinstance(node, ast.match_case):
        return [node.guard] if node.guard else []
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return [node.operand]
    return node.values if inside and isinstance(node, ast.BoolOp) else []


def _read(code: Code, node: ast.AST, scopes: Scopes
          ) -> tuple[ast.AST | None, ast.AST | None] | None:
    """The name and the default of the setting that a node reads from the environment."""
    if isinstance(node, ast.Call) and code.origin(node.func, scopes) in READS:
        return _argument(node, 0, "key"), _argument(node, 1, "default")
    if (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load)
            and code.origin(node.value, scopes) == "os.environ"):
        return node.slice, None
    return None


def _add(found: Settings, code: Code, where: tuple[str, int], scopes: Scopes,
         name: str | None, default: ast.AST | None) -> None:
    # A text that is no name could be a value in the wrong place, so it is not shown.
    if name and NAME.fullmatch(name):
        found.add(name, default, where, code, scopes)
    else:
        found.warnings.append((*where, WORKED_OUT))


def _argument(call: ast.Call, place: int, name: str) -> ast.AST | None:
    if len(call.args) > place:
        return call.args[place]
    return next((k.value for k in call.keywords if k.arg == name), None)


def _is_base_settings(name: str) -> bool:
    return name.split(".")[0] in ("pydantic", "pydantic_settings") and _last(name) == "BaseSettings"


def _last(name: str) -> str:
    return name.rpartition(".")[2]


def _fields(found: Settings, code: Code, family: list[Class]) -> None:
    prefix = ""
    prefix_node, scopes = _option(family, "env_prefix")
    if prefix_node:
        prefix = code.text(prefix_node, scopes)
    exact, _ = _option(family, "case_sensitive")
    exact = isinstance(exact, ast.Constant) and exact.value is True
    for one in family:
        scopes = one.scopes
        for statement in one.node.body:
            name, value, annotation = _declared(statement)
            if not name or name.startswith("_") or name == "model_config":
                continue
            kinds = [_last(code.origin(n, scopes)) for n in ast.walk(annotation)
                     ] if annotation else []
            if "ClassVar" in kinds:
                continue
            details = [n for part in (value, annotation) if part for n in ast.walk(part)
                       if isinstance(n, ast.Call)
                       and _last(code.origin(n.func, scopes)) == "Field"]
            alias = _alias(details)
            if alias is not None:
                name = code.text(alias, scopes)
            else:
                name = None if prefix is None else prefix + name
                name = name if exact or name is None else name.upper()
            _add(found, code, (one.source.path, statement.lineno), scopes, name,
                 _default(value, details))


def _declared(node: ast.AST) -> tuple[str, ast.AST | None, ast.AST | None]:
    """The name, value and type of a field; the name is "" for anything else."""
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return node.target.id, node.value, node.annotation
    if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
        return node.targets[0].id, node.value, None      # Pydantic 1 allows no type
    return "", None, None


def _option(family: list[Class], name: str) -> tuple[ast.AST | None, Scopes]:
    """An option of the settings class: from the nearest class that sets it."""
    for one in family:
        scopes = one.scopes
        for keyword in one.node.keywords:
            if keyword.arg == name:
                return keyword.value, scopes
        for statement in one.node.body:
            target, value, _ = _declared(statement)
            if target == "model_config" and isinstance(value, ast.Call):
                for keyword in value.keywords:
                    if keyword.arg == name:
                        return keyword.value, scopes
            if target == "model_config" and isinstance(value, ast.Dict):
                for key, option in zip(value.keys, value.values):
                    if isinstance(key, ast.Constant) and key.value == name:
                        return option, scopes
            if isinstance(statement, ast.ClassDef) and statement.name == "Config":
                for inner in statement.body:
                    target, value, _ = _declared(inner)
                    if target == name:
                        return value, scopes
    return None, ()


def _alias(details: list[ast.Call]) -> ast.AST | None:
    """The text with a field's own name; the first one of several that would do."""
    for name in ALIASES:
        for call in details:
            for keyword in call.keywords:
                if keyword.arg == name:
                    texts = [n for n in ast.walk(keyword.value) if isinstance(n, ast.Constant)
                             and isinstance(n.value, str)]
                    return texts[0] if texts else keyword.value
    return None


def _default(value: ast.AST | None, details: list[ast.Call]) -> ast.AST | None:
    if value is None or value in details:
        for call in details:
            default = (_argument(call, 0, "default")
                       or _argument(call, 1, "default_factory"))
            if default is not None and not _is_dots(default):
                return default
        return None
    return None if _is_dots(value) else value


def _is_dots(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is ...
