"""Line-based code chunker. Pure functions, no settings or service imports."""
from dataclasses import dataclass

CHUNK_LINES = 40
OVERLAP_LINES = 8
MAX_CHUNK_CHARS = 1500
CHUNKER_VERSION = 1
BINARY_SNIFF_BYTES = 8192


@dataclass(frozen=True)
class CodeChunk:
    path: str
    start: int  # 1-based, inclusive
    end: int  # 1-based, inclusive
    text: str


def looks_binary(data: bytes) -> bool:
    return b"\x00" in data[:BINARY_SNIFF_BYTES]


def chunk_file(path: str, text: str) -> list[CodeChunk]:
    lines = text.splitlines()
    n = len(lines)
    chunks: list[CodeChunk] = []
    start = 0  # 0-based index of the first line of the window
    while start < n:
        end = min(start + CHUNK_LINES, n)  # exclusive
        body = "\n".join(lines[start:end])
        while end > start + 1 and len(body) > MAX_CHUNK_CHARS:
            end -= 1
            body = "\n".join(lines[start:end])
        body = body[:MAX_CHUNK_CHARS]
        if body.strip():
            chunks.append(CodeChunk(path, start + 1, end, body))
        if end >= n:
            break
        start = max(end - OVERLAP_LINES, start + 1)
    return chunks


def embedding_text(chunk: CodeChunk) -> str:
    return f"path: {chunk.path}\n{chunk.text}"
