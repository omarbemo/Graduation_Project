import os
import subprocess
import sys

from conftest import SETTINGS as SETTINGS_ENV
from mini_rag.repo_index.chunking import (
    CodeChunk,
    chunk_file,
    embedding_text,
    looks_binary,
)

SETTINGS_KEYS = list(SETTINGS_ENV)


def test_chunks_cover_file_with_overlap():
    lines = [f"line {i}" for i in range(1, 101)]
    chunks = chunk_file("a.py", "\n".join(lines))
    assert [(c.start, c.end) for c in chunks] == [(1, 40), (33, 72), (65, 100)]
    for c in chunks:
        assert c.text == "\n".join(lines[c.start - 1 : c.end])


def test_small_file_single_chunk():
    chunks = chunk_file("a.py", "a\nb\nc\n")
    assert [(c.start, c.end) for c in chunks] == [(1, 3)]


def test_empty_file_no_chunks():
    assert chunk_file("a.py", "") == []
    assert chunk_file("a.py", "\n\n") == []


def test_long_lines_split_under_max_chars():
    text = "\n".join("x" * 100 for _ in range(40))
    chunks = chunk_file("a.py", text)
    assert all(len(c.text) <= 1500 for c in chunks)
    assert chunks[0].start == 1 and chunks[-1].end == 40
    for prev, nxt in zip(chunks, chunks[1:]):
        assert nxt.start <= prev.end + 1
        assert nxt.start > prev.start


def test_single_line_longer_than_max_is_truncated_not_dropped():
    chunks = chunk_file("a.py", "y" * 5000)
    assert [(c.start, c.end) for c in chunks] == [(1, 1)]
    assert len(chunks[0].text) == 1500


def test_looks_binary():
    assert looks_binary(b"abc\x00def") is True
    assert looks_binary(b"plain") is False
    assert looks_binary(b"a" * 8192 + b"\x00") is False


def test_embedding_text_has_path_prefix():
    assert embedding_text(CodeChunk("infra/main.tf", 1, 1, "x")) == "path: infra/main.tf\nx"


def test_import_needs_no_env():
    env = {k: v for k, v in os.environ.items() if k not in SETTINGS_KEYS}
    r = subprocess.run(
        [sys.executable, "-c", "import mini_rag.repo_index"], env=env
    )
    assert r.returncode == 0
