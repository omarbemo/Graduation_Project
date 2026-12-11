from fnmatch import fnmatchcase
from pathlib import Path

# Matched against the lowercased basename. Patterns are lowercase.
SECRET_GLOBS = (".env*", "*.pfx", "*.key", "*secret*", "*.pem")
# App config that commonly holds connection strings (R14). Never read or
# content-searched, but a path-only glob match may still be reported.
SENSITIVE_CONFIG_GLOBS = ("local.settings.json", "appsettings*.json")
BINARY_SNIFF_BYTES = 8192
MAX_READABLE_BYTES = 1_048_576


def _matches(path: Path, globs: tuple[str, ...]) -> bool:
    name = path.name.lower()
    return any(fnmatchcase(name, pattern) for pattern in globs)


def is_sensitive_config(path: Path) -> bool:
    return _matches(path, SENSITIVE_CONFIG_GLOBS)


def is_readable(path: Path) -> bool:
    """Return True only for regular (non-symlink), non-secret, non-sensitive-config,
    non-binary files of at most 1 MB."""
    if _matches(path, SECRET_GLOBS) or is_sensitive_config(path):
        return False
    try:
        if path.is_symlink() or not path.is_file():
            return False
        if path.stat().st_size > MAX_READABLE_BYTES:
            return False
        with path.open("rb") as handle:
            head = handle.read(BINARY_SNIFF_BYTES)
    except OSError:
        return False
    return b"\x00" not in head
