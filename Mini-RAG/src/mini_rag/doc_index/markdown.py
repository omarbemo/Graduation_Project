"""Cut a Markdown page into passages that can be quoted word for word.

Every chunk is a slice of the page itself (a split table gets its header rows
put in front again), so a quote checked against a chunk is a quote of the page.
"""

import re
from dataclasses import dataclass
from typing import Iterator, NamedTuple

# Raise this when the same page would be cut differently: saved indexes then rebuild.
SPLITTER_VERSION = 1

_YAML_KEY = re.compile(r"[\w.-]+:(?: |$)")
_HEADING = re.compile(r" {0,3}(#{1,6})(?:\s+|$)(.*)")
_CLOSING_HASHES = re.compile(r"(?:^|\s+)#+\s*$")
# A block may open on a list item's line ("1. ```bash"). Backticks later in the line
# make it inline code, not the start of a code block.
_FENCE = re.compile(r"\s*(?:(?:[-*+]|\d{1,9}[.)])\s+)?(`{3,}(?=[^`]*$)|~{3,})")
_LIST_ITEM = re.compile(r"(\s*)(?:[-*+]|\d{1,9}[.)])\s")
_TABLE_RULE = re.compile(r"\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
# Where a long block may be cut: after a sentence (not after a list number such as
# "1."), or before a line that starts a new list item, table row or paragraph.
_SENTENCE_END = re.compile(
    r"(?:(?<=[.!?])(?<!\b\d\.)|(?<=[.!?][\"')\]*_])|(?<=[.!?]\*\*))\s+"
    r"|\n(?=[ \t]*\n|\s*(?:[-*+|]|\d+[.)])\s)\s*"
)
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class MdChunk:
    heading: str  # "Cost Optimization > Configuration recommendations"
    text: str


class _Line(NamedTuple):
    start: int  # offset in the page
    text: str


class _Unit(NamedTuple):
    """A span of the page that goes into one chunk whole."""

    start: int
    end: int
    header: str = ""  # table header to repeat when a chunk starts here


def chunk_markdown(text: str, max_chars: int = 1500) -> list[MdChunk]:
    text = text.removeprefix("\ufeff").replace("\r\n", "\n")
    chunks = []
    for heading, lines in _sections(text):
        units = [u for block in _blocks(lines) for u in _units(text, block, max_chars)]
        chunks += [MdChunk(heading, t) for t in _pack(text, units, max_chars)]
    return chunks


def _body_start(text: str) -> int:
    """Where the page begins, after any front matter.

    A page may also open with a `---` divider, so the block up to the next `---`
    is dropped only when all of it reads as YAML. Lines such as `Note: text` after
    a leading divider are valid YAML too, and are taken for front matter.
    """
    lines = text.split("\n")
    if lines[0].rstrip() != "---":
        return 0
    end = len(lines[0]) + 1
    has_key = False
    for line in lines[1:]:
        end += len(line) + 1
        if line.rstrip() == "---":
            return end if has_key else 0
        if _YAML_KEY.match(line):
            has_key = True
        elif not (
            not line.strip()
            or line.startswith((" ", "\t", "- "))
            or (has_key and line.startswith("#"))
        ):
            return 0
    return 0


def _lines(text: str) -> Iterator[_Line]:
    start = _body_start(text)
    for line in text[start:].split("\n"):
        yield _Line(start, line)
        start += len(line) + 1


def _sections(text: str) -> Iterator[tuple[str, list[_Line]]]:
    """(heading path, lines under it). The `#` title is not part of the path."""
    path: list = []  # (level, name)
    lines: list = []
    fence = ""
    for line in _lines(text):
        heading = None if fence else _HEADING.match(line.text)
        if heading:
            yield " > ".join(name for _, name in path), lines
            level = len(heading[1])
            path = [(lv, name) for lv, name in path if lv < level]
            if level > 1:
                path.append((level, _CLOSING_HASHES.sub("", heading[2]).strip()))
            lines = []
        else:
            fence = _fence_after(line.text, fence)
            lines.append(line)
    yield " > ".join(name for _, name in path), lines


def _fence_after(line: str, fence: str) -> str:
    """The code fence still open after `line`, or "" when outside code."""
    mark = _FENCE.match(line)
    if not mark:
        return fence
    if not fence:
        return mark[1]
    closes = mark[1].startswith(fence) and line.strip() == mark[1]
    return "" if closes else fence


# -- blocks ------------------------------------------------------------------


def _blocks(lines: list) -> Iterator[list]:
    """Paragraphs, whole list items, code blocks and whole tables."""
    i = 0
    while i < len(lines):
        if not lines[i].text.strip():
            i += 1
            continue
        if _starts_table(lines, i):
            end = _table_end(lines, i)
        elif _LIST_ITEM.match(lines[i].text):
            end = _list_item_end(lines, i)
        else:
            end = _paragraph_end(lines, i)
        yield lines[i:end]
        i = end


def _starts_table(lines: list, i: int) -> bool:
    if i + 1 >= len(lines):
        return False
    header, rule = lines[i].text, lines[i + 1].text
    return "|" in header and "|" in rule and bool(_TABLE_RULE.match(rule))


def _table_end(lines: list, i: int) -> int:
    end = i + 2
    while end < len(lines) and "|" in lines[end].text:
        end += 1
    return end


def _paragraph_end(lines: list, i: int) -> int:
    """A fenced code block counts as one paragraph, blank lines and all."""
    fence = _fence_after(lines[i].text, "")
    in_code = bool(fence)
    end = i + 1
    while end < len(lines):
        line = lines[end].text
        if fence:
            fence = _fence_after(line, fence)
        elif (
            in_code
            or not line.strip()
            or _FENCE.match(line)
            or _LIST_ITEM.match(line)
            or _starts_table(lines, end)
        ):
            break
        end += 1
    return end


def _list_item_end(lines: list, i: int) -> int:
    """An item takes its nested items and indented paragraphs with it."""
    indent = len(_LIST_ITEM.match(lines[i].text)[1])
    fence = _fence_after(lines[i].text, "")
    end = i + 1
    after_blank = False
    for j in range(i + 1, len(lines)):
        line = lines[j].text
        if not fence:
            if not line.strip():
                after_blank = True
                continue
            outside = len(line) - len(line.lstrip()) <= indent
            if outside and (after_blank or _LIST_ITEM.match(line) or _FENCE.match(line)):
                break
            if _starts_table(lines, j):  # kept apart so its header can be repeated
                break
        fence = _fence_after(line, fence)
        after_blank = False
        end = j + 1
    return end


# -- fitting blocks into chunks ----------------------------------------------


def _units(text: str, block: list, max_chars: int) -> Iterator[_Unit]:
    if not _starts_table(block, 0):
        for start, end in _fit(text, *_span(block), max_chars):
            yield _Unit(start, end)
        return
    head_start, head_end = _span(block[:2])
    rows = block[2:]
    header = text[head_start : rows[0].start] if rows else ""
    indent = len(rows[0].text) - len(rows[0].text.lstrip()) if rows else 0
    # A huge header is not repeated: it would leave no room for the rows.
    fits = len(header) <= max_chars // 2 and len(header) + indent < max_chars
    repeat = header if fits else ""
    units = []
    for n, row in enumerate(rows):
        start, end = _span([row])
        room = max_chars - len(repeat)
        if n == 0 and repeat:  # units[0] puts the indent back, so it takes room too
            start, room = start + indent, room - indent
        units += [_Unit(s, e, repeat) for s, e in _fit(text, start, end, room)]
    if repeat and units:
        units[0] = _Unit(head_start, units[0].end)  # never a header without a row under it
    else:
        units = [_Unit(*s) for s in _fit(text, head_start, head_end, max_chars)] + units
    yield from units


def _span(lines: list) -> tuple[int, int]:
    return lines[0].start, lines[-1].start + len(lines[-1].text.rstrip())


def _fit(text: str, start: int, end: int, limit: int, cuts=(_SENTENCE_END, _SPACE)) -> list:
    """Spans of at most `limit`: cut at sentence ends, then words, then anywhere."""
    if end - start <= limit:
        return [(start, end)] if end > start else []
    if not cuts:
        return [(i, min(i + limit, end)) for i in range(start, end, limit)]
    spans = []
    for gap in cuts[0].finditer(text, start, end):
        spans += _fit(text, start, gap.start(), limit, cuts[1:])
        start = gap.end()
    return spans + _fit(text, start, end, limit, cuts[1:])


def _pack(text: str, units: list, max_chars: int) -> Iterator[str]:
    """Join neighbouring units while the slice of the page from first to last fits."""
    first = last = None
    for unit in units:
        if first and len(first.header) + unit.end - first.start > max_chars:
            yield first.header + text[first.start : last.end]
            first = None
        first = first or unit
        last = unit
    if first:
        yield first.header + text[first.start : last.end]
