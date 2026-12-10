from fnmatch import fnmatchcase
from pathlib import Path

# Matched against the lowercased basename. Patterns are lowercase.
SECRET_GLOBS = (".env*", "*.pfx", "*.key", "*secret*", "*.pem")
BINARY_SNIFF_BYTES = 8192
MAX_READABLE_BYTES = 1_048_576


def is_readable(path: Path) -> bool:
    """Return True only for regular (non-symlink), non-secret, non-binary files of at most 1 MB."""
    name = path.name.lower()
    if any(fnmatchcase(name, pattern) for pattern in SECRET_GLOBS):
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
