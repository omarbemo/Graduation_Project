"""What requirements.txt says: the packages, and what in it stops a move."""
import re
from collections.abc import Iterator

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from optimizer.code_reader import DAMAGED, LINK, Place, Places, Repo

NO_FASTAPI = "fastapi is missing from the list of packages, so the app would not start"
OTHER_LIST = "leads to another list of packages, which could not be checked"
PIP_OPTION = "has an option for the installation, which the move cannot carry over"
HASHES = "allows only packages with a given hash, so the one for Azure Functions would be refused"
WEB_ADDRESS = "installs a package from a web address, which may not work on Azure Functions"
BAD_LINE = "cannot be read as the name of a package"
PASSWORD = "has a comment that holds a password, which the move would copy; remove it first"
LARGE_PACKAGE = "{} is a large package, which makes the app slow to start and may not fit"

LARGE = ("torch", "tensorflow", "transformers", "sentence-transformers", "onnxruntime",
         "opencv-python")
COMMENT = re.compile(r"(^|\s)#.*$")          # as pip cuts them


def package_names(text: str) -> dict[str, int]:
    """The packages that a requirements.txt names, each with its first line. The names are
    in their usual form: "azure-functions" also for `Azure_Functions>=1  # new`."""
    packages = {}
    for line, entry in _entries(text):
        name, _ = _entry(entry)
        if name:
            packages.setdefault(name, line)
    return packages


def read_requirements(repo: Repo, path: str) -> str | None:
    """The text of the file, or None when it may not or cannot be read."""
    data = repo.once(path)
    try:
        return None if data is None else data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def check_requirements(repo: Repo, path: str) -> Places:
    """What in the file stops a move, or only deserves a warning."""
    text = read_requirements(repo, path)
    if text is None:
        return [(path, None, LINK if path in repo.links else DAMAGED)], []
    blockers: list[Place] = [(path, line, PASSWORD) for line in _passwords(text)]
    for line, entry in _entries(text):
        _, problem = _entry(entry)
        if problem and (problem != HASHES or not any(b[2] == HASHES for b in blockers)):
            blockers.append((path, line, problem))       # hashes: usually on every line
    packages = package_names(text)
    if "fastapi" not in packages and not any(b[2] == OTHER_LIST for b in blockers):
        blockers.append((path, None, NO_FASTAPI))
    warnings = [(path, line, LARGE_PACKAGE.format(package)) for package, line in packages.items()
                if any(package == large or package.startswith(f"{large}-") for large in LARGE)]
    return blockers, warnings


def _passwords(text: str) -> Iterator[int]:
    """The lines with a comment that has a web address with a password or a token in it."""
    goes_on = False                          # the comment, from the line before
    for number, line in enumerate(text.splitlines(), 1):
        comment = COMMENT.search(line)
        found = line if goes_on else comment[0] if comment else ""
        goes_on = bool(found) and _is_split(line)
        if any(_has_password(word) for word in found.split()):
            yield number


def _has_password(word: str) -> bool:
    """`https://user:password@host`, and `https://token@host`, but not `ssh://git@host`."""
    _, found, address = word.partition("://")
    if not found or "@" not in address:
        return False
    host, _, _ = address.partition("/")
    if "@" in host:
        return host.rpartition("@")[0] != "git"
    return ":" in host                       # a password with a slash in it


def _entries(text: str) -> Iterator[tuple[int, str]]:
    """The entries as pip reads them: split lines are joined first and comments are cut
    after that, so a comment can swallow the next line."""
    start, joined = 0, ""
    for number, line in enumerate([*text.splitlines(), ""], 1):
        start = start or number
        if _is_split(line):
            joined += line.strip("\\")
            continue
        space = " " if line.lstrip().startswith("#") else ""     # it stays a comment
        yield start, COMMENT.sub("", joined + space + line).strip()
        start, joined = 0, ""


def _is_split(line: str) -> bool:
    """Whether the entry goes on in the next line. A line that is only a comment ends it."""
    return line.endswith("\\") and not line.lstrip().startswith("#")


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
